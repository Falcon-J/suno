"""Live call screening: Suno asks the owner on Telegram, mid-call, what to do with a caller.

Flow:
1. Suno (Bolna) learns who is calling and why, then calls the `ask_owner` tool.
2. The first call for a call_sid sends a Telegram message with three buttons.
3. Each tool call waits up to `screen_wait_s` for a tap (Bolna tools must answer within ~10 s).
   No tap yet: we answer "waiting", Suno says "still checking" and calls the tool again.
4. After `screen_timeout_s` with no tap, the answer is "timeout" and Suno takes a message.
"""

import html
import time
from collections.abc import Callable
from datetime import UTC, datetime

from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import sessionmaker

from app.db import Screen, utcnow

DECISIONS = {
    "p": "put_through",
    "m": "message",
    "d": "decline",
}

INSTRUCTIONS = {
    "put_through": "The owner will take this call. Say 'Putting you through now.' and use transfer_to_owner.",
    "message": "The owner can't talk right now. Take a message: name, reason, best callback number.",
    "decline": "The owner isn't taking this call. Say they can't take it right now, thank them, and end the call.",
    "timeout": "The owner didn't answer in time. Take a message: name, reason, best callback number.",
    "waiting": (
        "No answer yet. Tell the caller 'Still checking, one moment.' and call ask_owner again with the same details."
    ),
}

BUTTON_TOAST = {
    "put_through": "📞 Putting them through to you",
    "message": "📩 Suno will take a message",
    "decline": "🚫 Suno will end the call politely",
}


def _aware(dt: datetime) -> datetime:
    return dt if dt.tzinfo else dt.replace(tzinfo=UTC)  # SQLite drops the timezone


def screen_text(who: str, about: str, number: str, known_as: str = "", vip: bool = False) -> str:
    e = html.escape
    name = known_as or who or "Unknown caller"
    lines = ["🔔 <b>Call for you right now</b>", f"<b>{e(name)}</b>{' ⭐' if vip else ''}"]
    if known_as and who and who.lower() != known_as.lower():
        lines.append(f"says: {e(who)}")
    if about:
        lines.append(f"About: {e(about)}")
    if number and number != "unknown":
        lines.append(e(number))
    lines.append("<i>Tap within 20 seconds, or Suno takes a message.</i>")
    return "\n".join(lines)


def screen_buttons(screen_id: int) -> list[list[dict]]:
    return [
        [
            {"text": "📞 Put me through", "callback_data": f"scr:p:{screen_id}"},
            {"text": "📩 Message", "callback_data": f"scr:m:{screen_id}"},
            {"text": "🚫 Decline", "callback_data": f"scr:d:{screen_id}"},
        ]
    ]


class Screener:
    def __init__(
        self,
        sessions: sessionmaker,
        send: Callable[[str, list[list[dict]]], bool],
        wait_s: float = 7.0,
        timeout_s: float = 25.0,
        poll_s: float = 0.5,
        sleep: Callable[[float], None] = time.sleep,
    ):
        self.sessions = sessions
        self.send = send
        self.wait_s = wait_s
        self.timeout_s = timeout_s
        self.poll_s = poll_s
        self.sleep = sleep

    def ask(
        self, call_sid: str, who: str, about: str, number: str, known_as: str = "", vip: bool = False
    ) -> dict[str, str]:
        if not call_sid:
            return self._answer("timeout")
        screen = self._get_or_create(call_sid, who, about, number, known_as, vip)
        waited = 0.0
        while True:
            with self.sessions() as s:
                row = s.get(Screen, screen.id)
                if row.decision:
                    return self._answer(row.decision)
                if (utcnow() - _aware(row.asked_at)).total_seconds() >= self.timeout_s:
                    # Conditional so a tap that lands at the same moment still wins.
                    s.execute(
                        update(Screen)
                        .where(Screen.id == row.id, Screen.decision == "")
                        .values(decision="timeout", decided_at=utcnow())
                    )
                    s.commit()
                    s.refresh(row)
                    return self._answer(row.decision)
            if waited >= self.wait_s:
                return self._answer("waiting")
            self.sleep(self.poll_s)
            waited += self.poll_s

    def decide(self, screen_id: int, code: str) -> str:
        """A Telegram button tap. The first decision wins; later taps are ignored."""
        decision = DECISIONS.get(code)
        if not decision:
            return "Unknown button"
        with self.sessions() as s:
            done = s.execute(
                update(Screen)
                .where(Screen.id == screen_id, Screen.decision == "")
                .values(decision=decision, decided_at=utcnow())
            ).rowcount
            s.commit()
            if done:
                return BUTTON_TOAST[decision]
            row = s.get(Screen, screen_id)
        if row is None:
            return "I can't find that call any more."
        if row.decision == "timeout":
            return "Too late: Suno already took a message."
        return "Already decided."

    def _get_or_create(self, call_sid: str, who: str, about: str, number: str, known_as: str, vip: bool) -> Screen:
        with self.sessions() as s:
            existing = s.scalars(select(Screen).where(Screen.call_sid == call_sid)).first()
            if existing:
                return existing
            row = Screen(call_sid=call_sid[:128], who=who[:256], about=about[:1000], caller_number=number[:32])
            s.add(row)
            try:
                s.commit()
            except IntegrityError:  # two tool calls raced; use the one that won
                s.rollback()
                return s.scalars(select(Screen).where(Screen.call_sid == call_sid)).one()
        if not self.send(screen_text(who, about, number, known_as, vip), screen_buttons(row.id)):
            with self.sessions() as s:  # Telegram is down: don't keep the caller waiting
                s.execute(update(Screen).where(Screen.id == row.id).values(decision="timeout", decided_at=utcnow()))
                s.commit()
        return row

    @staticmethod
    def _answer(decision: str) -> dict[str, str]:
        return {"owner_decision": decision, "instruction": INSTRUCTIONS[decision]}
