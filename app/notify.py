"""Telegram summaries: one short line per call, so nothing gets lost."""

import html
import logging

import httpx

from app.execution import CallSummary

log = logging.getLogger(__name__)

LABELS = {
    "put_through": "📞 Put through",
    "message": "📩 Message",
    "ended": "🚫 Ended",
}


def _mmss(seconds: int) -> str:
    return f"{seconds // 60}:{seconds % 60:02d}"


def format_summary(call: CallSummary, known_name: str = "") -> str:
    """Build the Telegram message (HTML parse mode). Every value from the call is escaped."""
    who = known_name or call.caller_name or call.from_number or "Unknown caller"
    if call.caller_org:
        who = f"{who}, {call.caller_org}"
    if call.caller_is_ai.lower() == "yes":
        who += " (AI agent)"

    label = LABELS.get(call.bucket, "📩 Message")
    lines = [f"<b>{label} · {html.escape(who)}</b>"]
    if call.reason:
        lines.append(html.escape(call.reason))
    details = []
    if call.callback_number:
        details.append(f"call back {html.escape(call.callback_number)}")
    if call.urgency and call.urgency.lower() not in ("", "low", "unclear", "na"):
        details.append(f"urgency {html.escape(call.urgency.lower())}")
    details.append(_mmss(call.duration_s))
    lines.append(" · ".join(details))
    if call.recording_url:
        lines.append(f'<a href="{html.escape(call.recording_url, quote=True)}">Recording</a>')
    return "\n".join(lines)


class Notifier:
    def __init__(self, bot_token: str, chat_id: str, client: httpx.Client | None = None):
        self.bot_token = bot_token
        self.chat_id = chat_id
        self.client = client or httpx.Client(timeout=10)

    @property
    def enabled(self) -> bool:
        return bool(self.bot_token and self.chat_id)

    def send(self, text: str, silent: bool = False) -> bool:
        if not self.enabled:
            log.info("Telegram not configured; summary:\n%s", text)
            return True
        resp = self.client.post(
            f"https://api.telegram.org/bot{self.bot_token}/sendMessage",
            json={
                "chat_id": self.chat_id,
                "text": text,
                "parse_mode": "HTML",
                "disable_web_page_preview": True,
                "disable_notification": silent,
            },
        )
        if resp.status_code != 200:
            log.warning("Telegram send failed: %s %s", resp.status_code, resp.text[:200])
            return False
        return True

    def set_webhook(self, url: str, secret: str) -> None:
        resp = self.client.post(
            f"https://api.telegram.org/bot{self.bot_token}/setWebhook",
            json={"url": url, "secret_token": secret, "allowed_updates": ["message"], "drop_pending_updates": True},
        )
        log.info("Telegram setWebhook -> %s %s", resp.status_code, resp.text[:200])
        resp.raise_for_status()
