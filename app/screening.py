"""Live call screening: Suno asks the owner, mid-call, what to do with a caller.

Flow:
1. Suno (Bolna) learns who is calling and why, then calls the `ask_owner` tool.
2. The first tool call for a call rings the owner's phones and shows a card with a countdown in the app.
3. Each tool call waits up to `wait_s` for a tap (Bolna tools must answer within ~10 s). No tap yet: we
   answer "waiting", Suno says "still checking" and calls the tool again.
4. After `timeout_s` with no tap, the answer is "timeout" and Suno takes a message.
5. Take back: after "message" or "timeout" the card keeps a "Take it after all" button. Suno
   calls ask_owner once more before hanging up, and gets "put_through" if it was tapped.
"""

import time
from collections.abc import Callable
from datetime import timedelta

from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import sessionmaker

from app.db import Screen, aware, utcnow

DECISIONS = ("put_through", "message", "decline")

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
    "returned": (
        "The owner was just tried and didn't pick up. Take a message: name, reason, best callback number. Don't transfer."
    ),
    "waiting": (
        "No answer yet. Tell the caller 'Still checking, one moment.' and call ask_owner again with the same details."
    ),
}

# A forwarded transfer comes back within the time a phone rings, plus the transfer itself.
CAME_BACK = timedelta(seconds=90)

TOAST = {
    "put_through": "Putting them through to you",
    "message": "Suno will take a message",
    "decline": "Suno will end the call politely",
}


def screen_key(
    account_id: int, call_sid: str, execution_id: str, number: str, who: str, now: float | None = None
) -> str:
    """Bolna fills call_sid; fall back so a missing id never skips the owner. The fallback
    includes a 10-minute bucket so a later call from the same person gets a fresh question."""
    bucket = int((time.time() if now is None else now) // 600)
    call = call_sid or execution_id or f"nokey:{number}:{who}:{bucket}".lower()
    return f"{account_id}:{call}"[:128]


class Screener:
    def __init__(
        self,
        sessions: sessionmaker,
        ring: Callable[[Screen], bool],
        wait_s: float = 7.0,
        timeout_s: float = 25.0,
        poll_s: float = 0.5,
        sleep: Callable[[float], None] = time.sleep,
    ):
        self.sessions = sessions
        self.ring = ring  # alerts the owner; False means there was no way to reach them
        self.wait_s = wait_s
        self.timeout_s = timeout_s
        self.poll_s = poll_s
        self.sleep = sleep

    def ask(
        self, account_id: int, key: str, who: str, about: str, number: str, known_as: str = "", vip: bool = False
    ) -> dict[str, str]:
        """One tool call from Bolna."""
        screen_id = self._get_or_create(account_id, key, who, about, number, known_as, vip)
        waited = 0.0
        while True:
            with self.sessions() as s:
                row = s.get(Screen, screen_id)
                if not row.decision and (utcnow() - aware(row.asked_at)).total_seconds() >= self.timeout_s:
                    # Conditional so a tap that lands at the same moment still wins.
                    s.execute(
                        update(Screen)
                        .where(Screen.id == row.id, Screen.decision == "")
                        .values(decision="timeout", decided_at=utcnow())
                    )
                    s.commit()
                    s.refresh(row)
                if row.decision:
                    return self.answer(row.decision)
            if waited >= self.wait_s:
                return self.answer("waiting")
            self.sleep(self.poll_s)
            waited += self.poll_s

    def just_tried(self, account_id: int, other_than: str = "") -> bool:
        """The owner was put on a call moments ago. If they didn't pick up, their phone forwards that call
        straight back to Suno as a new one, and asking again would go round in circles."""
        with self.sessions() as s:
            row = s.scalars(
                select(Screen)
                .where(Screen.account_id == account_id, Screen.decision == "put_through", Screen.call_key != other_than)
                .where(Screen.decided_at >= utcnow() - CAME_BACK)
            ).first()
        return row is not None

    def decide(self, account_id: int, screen_id: int, decision: str) -> str:
        """A tap. The first one wins, except "take it" can still override a message or timeout."""
        allowed_from = ["", "message", "timeout"] if decision == "put_through" else [""]
        with self.sessions() as s:
            done = s.execute(
                update(Screen)
                .where(Screen.id == screen_id, Screen.account_id == account_id, Screen.decision.in_(allowed_from))
                .values(decision=decision, decided_at=utcnow())
            ).rowcount
            s.commit()
            row = s.get(Screen, screen_id)
        if row is None or row.account_id != account_id:
            return "That call has ended."
        if done:
            return TOAST[decision]
        return "Suno is already taking a message." if row.decision == "timeout" else "Already decided."

    def _get_or_create(
        self, account_id: int, key: str, who: str, about: str, number: str, known_as: str, vip: bool
    ) -> int:
        with self.sessions() as s:
            existing = s.scalars(select(Screen).where(Screen.call_key == key)).first()
            if existing:
                return existing.id
            row = Screen(
                account_id=account_id,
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
            if not self.ring(row):  # nobody to ask: don't keep the caller waiting
                s.execute(
                    update(Screen)
                    .where(Screen.id == row.id, Screen.decision == "")
                    .values(decision="timeout", decided_at=utcnow())
                )
                s.commit()
            return row.id

    @staticmethod
    def answer(decision: str) -> dict[str, str]:
        return {
            "owner_decision": "message" if decision == "returned" else decision,
            "instruction": INSTRUCTIONS[decision],
        }
