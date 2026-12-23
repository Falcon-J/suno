"""Talking to Suno: what a typed message means, and how to take it back.

Plain rules, no model: each thing Suno can do has a few ways to say it. When a message doesn't match, or could
mean two people, Suno says so instead of guessing.

`understand` only decides. The caller applies the change, so the same change can be undone the same way.
"""

import re
from dataclasses import dataclass, field
from typing import Any

from app.contacts import normalize_number

QUIET = "22:00-07:00"
MAX_QUESTIONS = 5

HELP = (
    "I can ask callers something new, block someone, mark someone important, set quiet hours, pause, "
    "or tell you who called. Try “ask which area they want” or “block Rakesh”."
)


@dataclass
class Known:
    """Someone the message could be about."""

    name: str
    number: str
    kind: str = ""  # vip | contact | blocked | "" for a caller who isn't saved
    call_id: str = ""  # their latest call that still waits for an answer


@dataclass
class Reply:
    text: str
    change: dict[str, Any] = field(default_factory=dict)  # see apply_change in app/web.py


def clean_question(raw: str) -> str:
    """It goes into the assistant's prompt, where {braces} mean a variable and ; separates questions."""
    text = " ".join("".join(ch for ch in raw if ch.isprintable() and ch not in "{}<>;").split())
    return text[:120]


def _times(text: str) -> str:
    """'10 pm to 7 am' or '22:00-07:00' -> '22:00-07:00'. Empty unless there are exactly two clear times."""
    found = []
    for hour, minute, half in re.findall(r"\b(\d{1,2})(?:[:.](\d{2}))?\s*(am|pm)?\b", text):
        h, m = int(hour), int(minute or 0)
        if half:
            if not 1 <= h <= 12:
                return ""
            h = h % 12 + (12 if half == "pm" else 0)
        elif not minute:
            return ""  # "10 to 7" could be morning or night
        if h > 23 or m > 59:
            return ""
        found.append(f"{h:02d}:{m:02d}")
    return "-".join(found) if len(found) == 2 and found[0] != found[1] else ""


def spoken(window: str) -> str:
    """'22:00-07:00' -> '10 pm to 7 am'"""

    def one(t: str) -> str:
        h, m = (int(x) for x in t.split(":"))
        return f"{h % 12 or 12}{f':{m:02d}' if m else ''} {'pm' if h >= 12 else 'am'}"

    return " to ".join(one(t) for t in window.split("-"))


def _who(text: str, people: list[Known]) -> list[Known]:
    """Who the message names: by number if it has one, otherwise by the longest name that fits."""
    digits = re.search(r"\+?\d[\d\s-]{8,}\d", text)
    if digits:
        number = normalize_number(digits.group())
        return [next((p for p in people if p.number == number), Known(name="", number=number))]
    hits = [p for p in people if p.name and re.search(rf"(?<!\w){re.escape(p.name.lower())}(?!\w)", text)]
    if not hits:  # "Rakesh" for "Rakesh Kumar"
        words = set(re.findall(r"\w+", text))
        hits = [p for p in people if p.name and p.name.lower().split()[0] in words]
    longest = max((len(p.name) for p in hits), default=0)
    return [p for p in hits if len(p.name) == longest]


def _person(text: str, people: list[Known], what: str) -> Known | Reply:
    found = _who(text, people)
    if not found:
        return Reply(f"I don't know who to {what}. Tell me their name as it shows on the call, or their number.")
    if len(found) > 1:
        numbers = " or ".join(p.number for p in found[:3])
        return Reply(f"I know more than one {found[0].name}. Which number: {numbers}?")
    return found[0]


def understand(raw: str, *, people: list[Known], questions: list[str], waiting: list[str]) -> Reply:
    text = raw.lower().strip(" .!?")

    asks = re.match(r"(?:please\s+)?(?:also\s+)?ask\s+(?:them\s+|callers\s+|everyone\s+)?(.+)", raw.strip(), re.I)
    stops = re.match(r"(?:stop asking|don'?t ask|do not ask)\s+(.+)", text)
    if stops:
        left = [q for q in questions if stops.group(1).strip() not in q.lower()]
        if len(left) == len(questions):
            return Reply("I'm not asking that. Tap my picture, then What Suno asks, to see the list.")
        return Reply("Done. I won't ask that any more.", {"set": {"questions": left}})
    if asks:
        question = clean_question(asks.group(1))
        if not question:
            return Reply(HELP)
        if question.lower() in (q.lower() for q in questions):
            return Reply("I already ask that.")
        if len(questions) >= MAX_QUESTIONS:
            return Reply(f"I can ask {MAX_QUESTIONS} things of yours at most, or callers hang up. Remove one first.")
        return Reply("Done. I'll ask that from the next call.", {"set": {"questions": [*questions, question]}})

    if re.search(r"\bunblock\b", text):
        who = _person(text, people, "unblock")
        if isinstance(who, Reply):
            return who
        name = who.name or who.number
        if who.kind != "blocked":
            return Reply(f"{name} isn't blocked.")
        return Reply(f"{name} is unblocked.", {"person": {"number": who.number, "kind": ""}})
    if re.search(r"\bblock\b", text):
        who = _person(text, people, "block")
        if isinstance(who, Reply):
            return who
        name = who.name or who.number
        return Reply(
            f"Blocked. I'll end calls from {name}.",
            {"person": {"number": who.number, "name": who.name, "kind": "blocked"}},
        )
    if re.search(r"\b(important|vip)\b", text):
        off = re.search(r"\b(not|isn'?t|no longer)\b", text)
        who = _person(text, people, "change" if off else "mark as important")
        if isinstance(who, Reply):
            return who
        name = who.name or who.number
        if off:
            if who.kind != "vip":
                return Reply(f"{name} isn't marked as important.")
            return Reply(f"Okay. {name} isn't marked as important now.", {"person": {"number": who.number, "kind": ""}})
        return Reply(
            f"Got it. I'll always check with you when {name} calls.",
            {"person": {"number": who.number, "name": who.name, "kind": "vip"}},
        )

    if "quiet" in text:
        if re.search(r"\b(off|stop|no|end|cancel)\b", text):
            return Reply("Quiet hours are off.", {"set": {"quiet_hours": ""}})
        window = _times(text)
        if not window and re.search(r"\d", text):
            return Reply("I didn't get the times. Say it like “quiet from 10 pm to 7 am”.")
        window = window or QUIET
        return Reply(
            f"Quiet from {spoken(window)}. I'll take messages without ringing you. Real emergencies still get through.",
            {"set": {"quiet_hours": window}},
        )

    if re.search(r"\b(resume|unpause|start answering|answer again|back on)\b", text):
        return Reply("I'm answering again.", {"paused": False})
    if re.search(r"\b(pause|stop answering)\b", text) or text in ("stop", "turn off"):
        return Reply(
            "Paused. Nobody answers the calls you miss until you say resume.",
            {"paused": True},
        )

    if re.search(r"\bcalled\b", text) and not re.search(r"\b(who|anyone|anybody|has|have|did)\b", text):
        found = [p for p in _who(text, people) if p.call_id]
        if len(found) == 1:
            return Reply(
                f"Good. I've marked {found[0].name} as called back.",
                {"handled": {"id": found[0].call_id, "to": "called_back"}},
            )

    if re.search(r"\b(who|anyone|anybody|calls?|called|missed|waiting|today)\b", text):
        if not waiting:
            return Reply("Nobody is waiting for a call back.")
        names = waiting[0] if len(waiting) == 1 else ", ".join(waiting[:-1]) + " and " + waiting[-1]
        return Reply(f"{names} {'is' if len(waiting) == 1 else 'are'} waiting for a call back.")

    if re.fullmatch(r"(ok(ay)?|thanks?|thank you|great|good|nice|shukriya|dhanyavaad)( suno)?", text):
        return Reply("Any time.")
    return Reply(HELP)
