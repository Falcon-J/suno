"""Live call screening: Suno asks the owner on Telegram, mid-call, what to do with a caller.

Flow:
1. Suno (Bolna) learns who is calling and why, then calls the `ask_owner` tool.
2. The first call for a call sends a Telegram card with buttons and a countdown.
3. Each tool call waits up to `wait_s` for a tap (Bolna tools must answer within ~10 s),
   updating the countdown on the card. No tap yet: we answer "waiting", Suno says
   "still checking" and calls the tool again.
4. After `timeout_s` with no tap, the answer is "timeout" and Suno takes a message.
5. Take back: after "message" or "timeout" the card keeps a "Take it myself" button. Suno
   calls ask_owner once more before hanging up, and gets "put_through" if it was tapped.
"""

import html
import time
from collections.abc import Callable
from datetime import UTC, datetime

from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import sessionmaker

from app.db import Screen, utcnow

DECISIONS = {"p": "put_through", "m": "message", "d": "decline"}

INSTRUCTIONS = {
    "put_through": "The owner will take this call. Say 'Putting you through now.' and use transfer_to_owner.",
    "message": (
        "The owner can't talk right now. Take a message: name, reason, best callback number. "
        "Before your closing line, call ask_owner once more with the same details."
    ),
    "decline": "The owner isn't taking this call. Say they can't take it right now, thank them, and end the call.",
    "timeout": (
        "The owner didn't answer in time. Take a message: name, reason, best callback number. "
        "Before your closing line, call ask_owner once more with the same details."
    ),
    "waiting": (
        "No answer yet. Tell the caller 'Still checking, one moment.' and call ask_owner again with the same details."
    ),
}

BUTTON_TOAST = {
    "put_through": "📞 Putting them through to you",
    "message": "📩 Suno will take a message",
    "decline": "🚫 Suno will end the call politely",
}

STATUS_LINE = {
    "put_through": "📞 <b>Putting them through to you</b>",
    "message": "📩 <b>Suno is taking a message</b>",
    "decline": "🚫 <b>Suno is ending the call politely</b>",
    "timeout": "⌛ <b>No answer, so Suno is taking a message</b>",
}

Send = Callable[[str, list[list[dict]]], int | None]  # returns the Telegram message id
Edit = Callable[[int, str, list[list[dict]]], None]


def _aware(dt: datetime) -> datetime:
    return dt if dt.tzinfo else dt.replace(tzinfo=UTC)  # SQLite drops the timezone


def card_header(row: Screen) -> list[str]:
    e = html.escape
    name = row.known_as or row.who or "Unknown caller"
    lines = ["🔔 <b>Call for you right now</b>", f"<b>{e(name)}</b>{' ⭐' if row.vip else ''}"]
    if row.known_as and row.who and row.who.lower() != row.known_as.lower():
        lines.append(f"says: {e(row.who)}")
    if row.about:
        lines.append(f"About: {e(row.about)}")
    if row.caller_number:
        lines.append(e(row.caller_number))
    return lines


def countdown_line(seconds_left: int) -> str:
    if seconds_left <= 5:
        return f"⚠️ <b>{max(seconds_left, 0)}s</b> left, then Suno takes a message"
    return f"⏳ Suno takes a message in <b>{seconds_left}s</b>"


def ask_buttons(screen_id: int) -> list[list[dict]]:
    return [
        [{"text": "📞 Take it myself", "callback_data": f"scr:p:{screen_id}"}],
        [
            {"text": "📩 Message", "callback_data": f"scr:m:{screen_id}"},
            {"text": "🚫 Decline", "callback_data": f"scr:d:{screen_id}"},
        ],
    ]


def after_buttons(screen_id: int, decision: str) -> list[list[dict]]:
    """While Suno is taking a message the owner can still take the call back."""
    if decision in ("message", "timeout"):
        return [[{"text": "🙋 Take it myself instead", "callback_data": f"scr:p:{screen_id}"}]]
    return []


def render_card(row: Screen, seconds_left: int | None = None) -> str:
    lines = card_header(row)
    if row.decision:
        lines += ["", STATUS_LINE.get(row.decision, "")]
        if row.decision in ("message", "timeout"):
            lines.append("<i>Changed your mind? Tap below before Suno hangs up.</i>")
    elif seconds_left is not None:
        lines += ["", countdown_line(seconds_left)]
    return "\n".join(lines)


def screen_key(call_sid: str, execution_id: str, number: str, who: str, now: float | None = None) -> str:
    """Bolna fills call_sid; fall back so a missing id never skips the owner. The fallback
    includes a 10-minute bucket so a later call from the same person gets a fresh question."""
    for value in (call_sid, execution_id):
        if value:
            return value[:128]
    bucket = int((time.time() if now is None else now) // 600)
    return f"nokey:{number}:{who}:{bucket}".lower()[:128]


def _tick(seconds_left: int, step: int) -> int:
    """Countdown shown in steps of `step` seconds, then every second for the last 5."""
    return seconds_left if seconds_left <= 5 else -(-seconds_left // step) * step


class Screener:
    def __init__(
        self,
        sessions: sessionmaker,
        send: Send,
        edit: Edit | None = None,
        wait_s: float = 7.0,
        timeout_s: float = 25.0,
        poll_s: float = 0.5,
        tick_s: int = 5,
        sleep: Callable[[float], None] = time.sleep,
        on_new: Callable[[Screen], int] | None = None,
    ):
        self.sessions = sessions
        self.send = send
        self.edit = edit or (lambda *_: None)
        self.wait_s = wait_s
        self.timeout_s = timeout_s
        self.poll_s = poll_s
        self.tick_s = tick_s
        self.sleep = sleep
        self.on_new = on_new or (lambda _row: 0)  # other alerts (web push); returns devices reached

    # ---------- the tool call ----------

    def ask(self, key: str, who: str, about: str, number: str, known_as: str = "", vip: bool = False) -> dict:
        screen_id = self._get_or_create(key, who, about, number, known_as, vip)
        waited = 0.0
        last_shown: int | None = None
        while True:
            with self.sessions() as s:
                row = s.get(Screen, screen_id)
                if row.decision:
                    return self._answer(row.decision)
                elapsed = (utcnow() - _aware(row.asked_at)).total_seconds()
                if elapsed >= self.timeout_s:
                    # Conditional so a tap that lands at the same moment still wins.
                    s.execute(
                        update(Screen)
                        .where(Screen.id == row.id, Screen.decision == "")
                        .values(decision="timeout", decided_at=utcnow())
                    )
                    s.commit()
                    s.refresh(row)
                    self._show(row)
                    return self._answer(row.decision)
                shown = _tick(int(self.timeout_s - elapsed + 0.999), self.tick_s)
                if row.message_id and shown != last_shown:
                    last_shown = shown
                    self.edit(row.message_id, render_card(row, shown), ask_buttons(row.id))
            if waited >= self.wait_s:
                return self._answer("waiting")
            self.sleep(self.poll_s)
            waited += self.poll_s

    # ---------- a button tap ----------

    def decide(self, screen_id: int, code: str) -> str:
        """First decision wins, except "take it myself" can still override a message or timeout."""
        decision = DECISIONS.get(code)
        if not decision:
            return "Unknown button"
        allowed_from = ["", "message", "timeout"] if decision == "put_through" else [""]
        with self.sessions() as s:
            done = s.execute(
                update(Screen)
                .where(Screen.id == screen_id, Screen.decision.in_(allowed_from))
                .values(decision=decision, decided_at=utcnow())
            ).rowcount
            s.commit()
            row = s.get(Screen, screen_id)
        if row is None:
            return "I can't find that call any more."
        if done:
            self._show(row)
            return BUTTON_TOAST[decision]
        if row.decision == "timeout":
            return "Suno is already taking a message. Tap 'Take it myself instead' to take the call."
        return "Already decided."

    # ---------- helpers ----------

    def _show(self, row: Screen) -> None:
        if row.message_id:
            self.edit(row.message_id, render_card(row), after_buttons(row.id, row.decision))

    def _get_or_create(self, key: str, who: str, about: str, number: str, known_as: str, vip: bool) -> int:
        with self.sessions() as s:
            existing = s.scalars(select(Screen).where(Screen.call_key == key)).first()
            if existing:
                return existing.id
            row = Screen(
                call_key=key,
                who=who[:256],
                about=about[:1000],
                caller_number=number[:32],
                known_as=known_as[:128],
                vip=vip,
                decision="",
            )
            s.add(row)
            try:
                s.commit()
            except IntegrityError:  # two tool calls raced; use the one that won
                s.rollback()
                return s.scalars(select(Screen).where(Screen.call_key == key)).one().id
            message_id = self.send(render_card(row, int(self.timeout_s)), ask_buttons(row.id))
            try:
                pushed = self.on_new(row)
            except Exception:  # an alert channel failing must never break the call
                pushed = 0
            if message_id is None and not pushed:  # no way to reach the owner: don't keep the caller waiting
                row.decision, row.decided_at = "timeout", utcnow()
            else:
                row.message_id = message_id or None
            s.commit()
            return row.id

    @staticmethod
    def _answer(decision: str) -> dict[str, str]:
        return {"owner_decision": decision, "instruction": INSTRUCTIONS[decision]}
