"""Telegram summaries: one short line per call, so nothing gets lost."""

import html
import logging

import httpx

from app.execution import CallSummary

log = logging.getLogger(__name__)

LABELS = {
    "put_through": "📞 Put through to you",
    "message": "📩 New message",
    "ended": "🚫 Screened out",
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

    label = LABELS.get(call.bucket, "📩 New message")
    lines = [f"<b>{label}</b>", f"<b>{html.escape(who)}</b>"]
    if call.reason:
        lines.append(html.escape(call.reason))
    details = []
    if call.callback_number:
        details.append(f"call back {html.escape(call.callback_number)}")
    if call.urgency and call.urgency.lower() not in ("", "low", "unclear", "na"):
        details.append(f"urgency {html.escape(call.urgency.lower())}")
    details.append(_mmss(call.duration_s))
    lines.append(" · ".join(details))
    return "\n".join(lines)


def summary_buttons(call: CallSummary) -> list[list[dict]]:
    row: list[dict] = []
    if call.recording_url.startswith("https://"):
        row.append({"text": "▶️ Recording", "url": call.recording_url})
    if call.from_number:
        row.append({"text": "⭐ Make VIP", "callback_data": f"vip:{call.execution_id}"[:64]})
        row.append({"text": "🚫 Block", "callback_data": f"block:{call.execution_id}"[:64]})
    return [row] if row else []


class Notifier:
    def __init__(self, bot_token: str, chat_id: str, client: httpx.Client | None = None):
        self.bot_token = bot_token
        self.chat_id = chat_id
        self.client = client or httpx.Client(timeout=10)

    @property
    def enabled(self) -> bool:
        return bool(self.bot_token and self.chat_id)

    def _api(self, method: str, body: dict) -> httpx.Response:
        return self.client.post(f"https://api.telegram.org/bot{self.bot_token}/{method}", json=body)

    def send(self, text: str, silent: bool = False, buttons: list[list[dict]] | None = None) -> bool:
        if not self.enabled:
            log.info("Telegram not configured; summary:\n%s", text)
            return True
        body = {
            "chat_id": self.chat_id,
            "text": text,
            "parse_mode": "HTML",
            "disable_web_page_preview": True,
            "disable_notification": silent,
        }
        if buttons:
            body["reply_markup"] = {"inline_keyboard": buttons}
        resp = self._api("sendMessage", body)
        if resp.status_code != 200:
            log.warning("Telegram send failed: %s %s", resp.status_code, resp.text[:200])
            return False
        return True

    def answer_callback(self, callback_id: str, text: str) -> None:
        self._api("answerCallbackQuery", {"callback_query_id": callback_id, "text": text[:190]})

    def mark_answered(self, message_id: int, note: str) -> None:
        """Swap the screening buttons for the decision, so an old question can't be tapped again."""
        if not self.enabled:
            return
        self._api(
            "editMessageReplyMarkup",
            {
                "chat_id": self.chat_id,
                "message_id": message_id,
                "reply_markup": {"inline_keyboard": [[{"text": note, "callback_data": "noop"}]]},
            },
        )

    def configure_bot(self, commands: list[tuple[str, str]], description: str, short_description: str) -> None:
        """Command menu, profile texts: what makes the bot look like a product, not a script."""
        self._api("setMyCommands", {"commands": [{"command": c, "description": d} for c, d in commands]})
        self._api("setMyDescription", {"description": description})
        self._api("setMyShortDescription", {"short_description": short_description})

    def set_webhook(self, url: str, secret: str) -> None:
        resp = self._api(
            "setWebhook",
            {
                "url": url,
                "secret_token": secret,
                "allowed_updates": ["message", "callback_query"],
                "drop_pending_updates": True,
            },
        )
        log.info("Telegram setWebhook -> %s %s", resp.status_code, resp.text[:200])
        resp.raise_for_status()
