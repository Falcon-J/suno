"""The broker pilot's after-call lead card (brief: "Webhook contract" and "The card", 18 Dec 2026).

A finished call becomes one of:
- a Lead: a card in the Suno app, pushed to the broker's phone, with Called back and Not a lead buttons;
- Spam or No conversation: no card, only a count of what was left out.

The card is built from the "Lead" extractions. The caller's number always comes from the payload
(telephony_data.from_number), never from the transcript.
"""

import re
from dataclasses import dataclass
from typing import Any

from app.execution import _flatten_extractions, _value

DASH = "-"
NO_TIME = "koi time nahi bataya"
REQUIREMENTS = ("Buy", "Rent", "Sell", "Broker")

LEAD = "Lead"
SPAM = "Spam"
NO_CONVERSATION = "No conversation"

# Bolna says these when nobody picked up, so there is nothing to put on a card.
NO_CALL_REASONS = {"no-answer", "busy", "failed"}


@dataclass
class LeadCard:
    execution_id: str
    outcome: str  # Lead | Spam | No conversation
    number: str = ""
    name: str = ""
    requirement: str = ""
    area: str = ""
    budget: str = ""
    callback_time: str = ""


def _clean(text: str) -> str:
    """The extraction returns an empty string for a refused field. Treat 'none'-style answers the same."""
    t = (text or "").strip()
    return "" if t.lower() in ("none", "null", "n/a", "na", "-", "unknown") else t


def _requirement(raw: str) -> str:
    r = _clean(raw).lower()
    for value in REQUIREMENTS:
        if r == value.lower():
            return value
    return ""  # never a fifth value, never a guess


def _outcome(raw: str) -> str:
    r = _clean(raw).lower().replace("_", " ")
    if r == "spam":
        return SPAM
    if r in ("no conversation", "noconversation"):
        return NO_CONVERSATION
    return LEAD  # "Lead", or an empty or failed extraction: a thin card beats a lost lead


def parse_lead(payload: dict[str, Any]) -> LeadCard:
    """Read a completed Bolna execution the way the brief's webhook contract says."""
    tel = payload.get("telephony_data") or {}
    execution_id = str(payload.get("id") or payload.get("execution_id") or "")
    number = str(tel.get("from_number") or payload.get("user_number") or "")

    try:
        duration = float(payload.get("conversation_duration") or tel.get("duration") or 0)
    except (TypeError, ValueError):
        duration = 0
    termination = str(payload.get("termination_reason") or "").lower()
    if duration <= 0 or termination in NO_CALL_REASONS:
        return LeadCard(execution_id, NO_CONVERSATION, number=number)

    data = payload.get("extracted_data")
    lead = data.get(LEAD) if isinstance(data, dict) and isinstance(data.get(LEAD), dict) else data
    ex = _flatten_extractions(lead)

    def text(name: str) -> str:
        return _clean(_value(ex.get(name), "subjective"))

    return LeadCard(
        execution_id=execution_id,
        outcome=_outcome(_value(ex.get("card_outcome"))),
        number=number,
        name=text("caller_name"),
        requirement=_requirement(_value(ex.get("requirement"))),
        area=text("area"),
        budget=text("budget_or_price"),
        callback_time=text("callback_time"),
    )


def format_number(number: str) -> str:
    """+919876543210 -> +91 98765 43210, the brief's spacing. Anything else (masked, foreign) as given."""
    digits = re.sub(r"\D", "", number or "")
    if len(digits) == 12 and digits.startswith("91"):
        return f"+91 {digits[2:7]} {digits[7:]}"
    if len(digits) == 10 and digits[0] in "6789" and not (number or "").strip().startswith("+"):
        return f"+91 {digits[:5]} {digits[5:]}"
    return (number or "").strip() or DASH


def card_lines(card: LeadCard) -> list[str]:
    """The card text, exactly as the brief lays it out. The first line is the notification preview."""

    def v(x: str) -> str:
        return x or DASH

    budget_label = "Expected price" if card.requirement == "Sell" else "Budget"
    return [
        f"📞 Naya lead: {v(card.name)}, {v(card.requirement)}, {v(card.area)}",
        f"Naam: {v(card.name)}",
        f"Requirement: {v(card.requirement)}",
        f"Area: {v(card.area)}",
        f"{budget_label}: {v(card.budget)}",
        f"Call back: {card.callback_time or NO_TIME}",
        f"Number: {format_number(card.number)}",
    ]


def card_facts(card: LeadCard) -> list[tuple[str, str]]:
    """The same card as label and value pairs, for the call's page in the app."""
    return [tuple(line.split(": ", 1)) for line in card_lines(card)[1:]]


def card_summary(card: LeadCard) -> str:
    """One line for the list of calls: 'Buy, Whitefield, 80 lakh. Call back kal subah.'"""
    what = ", ".join(x for x in (card.requirement, card.area, card.budget) if x) or "No details given"
    return f"{what}." + (f" Call back {card.callback_time}." if card.callback_time else "")
