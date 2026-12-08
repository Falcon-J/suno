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
    """Build the Telegram message (HTML parse mode). Every value from the call is escaped.

    A message must always say how to call back: when the caller said "this number" the
    extraction is empty, so fall back to the number they called from.
    """
    who = known_name or call.caller_name or call.from_number or "Unknown caller"
    if call.caller_org:
        who = f"{who}, {call.caller_org}"
    if call.caller_is_ai.lower() == "yes":
        who += " (AI agent)"

    label = LABELS.get(call.bucket, "📩 New message")
    lines = [f"<b>{label}</b>", f"👤 <b>{html.escape(who)}</b>"]
    if call.reason:
        lines.append(f"💬 {html.escape(call.reason)}")
    elif call.bucket == "message":
        lines.append("💬 <i>No reason given</i>")

    callback = call.callback_number or (call.from_number if call.bucket == "message" else "")
    if callback:
        same = not call.callback_number or callback == call.from_number
        lines.append(f"📞 Call back: <code>{html.escape(callback)}</code>" + (" (same number)" if same else ""))
    if call.urgency and call.urgency.lower() not in ("", "low", "unclear", "na"):
        lines.append(f"⚡ Urgency: {html.escape(call.urgency.lower())}")
    lines.append(f"⏱ {_mmss(call.duration_s)}")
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
        return self.send_message(text, silent, buttons) is not None

    def send_message(self, text: str, silent: bool = False, buttons: list[list[dict]] | None = None) -> int | None:
        """Send and return Telegram's message id (0 when Telegram isn't configured), or None on failure."""
        if not self.enabled:
            log.info("Telegram not configured; message:\n%s", text)
            return 0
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
            return None
        return int((resp.json().get("result") or {}).get("message_id") or 0)

    def edit_message(self, message_id: int, text: str, buttons: list[list[dict]] | None = None) -> None:
        if not self.enabled or not message_id:
            return
        body = {
            "chat_id": self.chat_id,
            "message_id": message_id,
            "text": text,
            "parse_mode": "HTML",
            "disable_web_page_preview": True,
            "reply_markup": {"inline_keyboard": buttons or []},
        }
        try:
            resp = self._api("editMessageText", body)
            if resp.status_code != 200 and "not modified" not in resp.text:
                log.warning("Telegram edit failed: %s %s", resp.status_code, resp.text[:200])
        except Exception as err:  # a failed countdown tick must never break the call
            log.warning("Telegram edit error: %s", err)

    def answer_callback(self, callback_id: str, text: str) -> None:
        self._api("answerCallbackQuery", {"callback_query_id": callback_id, "text": text[:190]})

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
