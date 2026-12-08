"""The variables Bolna injects into Suno's prompt for one call.

Computed on our side (not by the LLM) so time rules are deterministic: the model is told
"quiet hours: yes", it never has to do clock arithmetic.
"""

from datetime import datetime, time
from zoneinfo import ZoneInfo

from app.contacts import Contact

TZ = ZoneInfo("Asia/Kolkata")


def parse_window(raw: str) -> tuple[time, time] | None:
    """'22:00-07:00' -> (22:00, 07:00). Empty or 'off' -> None. Raises ValueError on bad input."""
    raw = (raw or "").strip().lower()
    if raw in ("", "off", "none"):
        return None
    start, end = (part.strip() for part in raw.split("-", 1))
    return time.fromisoformat(start.zfill(5)), time.fromisoformat(end.zfill(5))


def in_window(now: time, window: tuple[time, time] | None) -> bool:
    if window is None:
        return False
    start, end = window
    if start <= end:
        return start <= now < end
    return now >= start or now < end  # crosses midnight


def caller_vars(
    contact: Contact | None,
    quiet_window: str = "",
    now: datetime | None = None,
    number: str = "",
    screening: str = "on",
) -> dict[str, str]:
    now = (now or datetime.now(TZ)).astimezone(TZ)
    try:
        quiet = in_window(now.time(), parse_window(quiet_window))
    except ValueError:
        quiet = False
    base = {
        "local_time": now.strftime("%A %I:%M %p"),
        "quiet_hours": "yes" if quiet else "no",
        # Live screening: Suno asks the owner on Telegram before deciding. The ask_owner tool
        # sends caller_number back to us, so the owner sees who is on the line.
        "screening": "on" if screening == "on" else "off",
        "caller_number": number or "unknown",
    }
    if contact is None:
        return {"caller_name": "", "relation": "unknown", "is_vip": "no", "greeting": "Hi there", **base}
    return {
        "caller_name": contact.name,
        "relation": contact.relation,
        "is_vip": "yes" if contact.vip else "no",
        "greeting": f"Hi {contact.name}",
        **base,
    }
