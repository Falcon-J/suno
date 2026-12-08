"""Control Suno from Telegram, so nothing needs a laptop.

Only messages from TELEGRAM_CHAT_ID are answered. Every reply is HTML-escaped.
"""

import html
import logging
from collections.abc import Callable
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import sessionmaker

from agent.bolna import Bolna, BolnaError
from agent.config import build_agent_payload
from agent.extractions import DISPOSITIONS
from app.config import Settings
from app.contacts import ContactBook, normalize_number
from app.db import KV, Call, SavedContact

log = logging.getLogger("suno.telegram")

HELP = """<b>Suno commands</b>
/status – is everything connected
/setup – create your Suno agent on Bolna
/sync – push the latest prompt and settings to Bolna
/vip +9198… Name – put this person through
/contact +9198… Name – known, but takes a message
/remove +9198… – forget a contact
/contacts – list contacts
/calls – last 5 calls
/debug &lt;execution_id&gt; – latency per turn for one call
/testcall [+9198…] – Suno calls you (or that number) so you can play a caller"""

e = html.escape


class TelegramCommands:
    def __init__(
        self,
        settings: Settings,
        sessions: sessionmaker,
        file_contacts: ContactBook,
        bolna_factory: Callable[[], Bolna] | None = None,
    ):
        self.s = settings
        self.sessions = sessions
        self.file_contacts = file_contacts
        self.bolna_factory = bolna_factory or (lambda: Bolna(settings.bolna_api_key, settings.bolna_base_url))

    # ---------- helpers ----------

    def _kv(self, key: str) -> str:
        with self.sessions() as s:
            row = s.get(KV, key)
            return row.value if row else ""

    def _set_kv(self, key: str, value: str) -> None:
        with self.sessions() as s:
            s.merge(KV(key=key, value=value))
            s.commit()

    def agent_name(self) -> str:
        return f"Suno for {self.s.owner_name}"

    def agent_id(self, bolna: Bolna | None = None) -> str:
        """From env, then the database, then by name on Bolna (survives a wiped database)."""
        found = self.s.bolna_agent_id or self._kv("agent_id")
        if found or bolna is None:
            return found
        for a in bolna.list_agents() or []:
            if a.get("agent_name") == self.agent_name():
                found = str(a.get("id") or a.get("agent_id") or "")
                if found:
                    self._set_kv("agent_id", found)
                    return found
        return ""

    def payload(self) -> dict[str, Any]:
        return build_agent_payload(
            owner_name=self.s.owner_name,
            owner_phone=self.s.owner_phone,
            public_base_url=self.s.base_url,
            lookup_token=self.s.lookup_token,
            webhook_token=self.s.webhook_token,
            telephony_provider=self.s.telephony_provider,
        )

    # ---------- dispatch ----------

    def handle(self, text: str) -> str:
        parts = (text or "").strip().split()
        if not parts or not parts[0].startswith("/"):
            return HELP
        cmd, args = parts[0].split("@")[0].lower(), parts[1:]
        handler = {
            "/start": lambda a: HELP,
            "/help": lambda a: HELP,
            "/status": self.status,
            "/setup": self.setup,
            "/sync": self.sync,
            "/vip": lambda a: self.add_contact(a, vip=True),
            "/contact": lambda a: self.add_contact(a, vip=False),
            "/remove": self.remove_contact,
            "/contacts": self.list_contacts,
            "/calls": self.calls,
            "/debug": self.debug,
            "/testcall": self.testcall,
        }.get(cmd)
        if handler is None:
            return "Unknown command.\n\n" + HELP
        try:
            return handler(args)
        except BolnaError as err:
            log.warning("bolna error: %s", err)
            if "verified phone numbers" in str(err):
                return (
                    "Bolna trial accounts can only call verified numbers. Verify your number in the Bolna "
                    "dashboard, or use the agent's browser test call there instead."
                )
            return f"Bolna said no:\n<code>{e(str(err)[:400])}</code>"

    # ---------- commands ----------

    def status(self, _args: list[str]) -> str:
        lines = [f"<b>Suno for {e(self.s.owner_name)}</b>", f"App: {e(self.s.base_url)}"]
        missing = [
            n.upper()
            for n in ("bolna_api_key", "owner_phone", "lookup_token", "webhook_token")
            if not getattr(self.s, n)
        ]
        if missing:
            lines.append("⚠️ Missing settings on Render: " + ", ".join(missing))
        agent = ""
        if self.s.bolna_api_key:
            agent = self.agent_id(self.bolna_factory())
        lines.append(f"Agent: <code>{e(agent)}</code>" if agent else "Agent: not created yet, send /setup")
        with self.sessions() as s:
            n_calls = s.scalar(select(func.count()).select_from(Call)) or 0
            n_saved = s.scalar(select(func.count()).select_from(SavedContact)) or 0
        lines.append(f"Calls logged: {n_calls} · Contacts: {n_saved + len(self.file_contacts)}")
        if self.s.database_url.startswith("sqlite"):
            lines.append(
                "ℹ️ Using SQLite: contacts and call log reset when Render restarts. Set DATABASE_URL to keep them."
            )
        return "\n".join(lines)

    def setup(self, _args: list[str]) -> str:
        if not self.s.bolna_api_key:
            return "Add BOLNA_API_KEY in Render → Environment first, then send /setup again."
        if not self.s.owner_phone:
            return "Add OWNER_PHONE (your number, +91…) in Render → Environment first."
        bolna = self.bolna_factory()
        existing = self.agent_id(bolna)
        if existing:
            return f"Your agent already exists: <code>{e(existing)}</code>\nSend /sync to update it."
        res = bolna.create_agent(self.payload())
        agent = str(res.get("agent_id") or "")
        self._set_kv("agent_id", agent)
        bolna.bulk_create_dispositions(agent, DISPOSITIONS)
        return (
            f"✅ Created <b>{e(self.agent_name())}</b>\n<code>{e(agent)}</code>\n"
            f"Attached {len(DISPOSITIONS)} extractions.\n\n"
            "Next: open the agent in the Bolna dashboard and use its test call button, "
            "or send /testcall to have Suno ring your phone."
        )

    def sync(self, _args: list[str]) -> str:
        bolna = self.bolna_factory()
        agent = self.agent_id(bolna)
        if not agent:
            return "No agent yet. Send /setup."
        bolna.update_agent(agent, self.payload())
        return f"✅ Synced prompt and settings to <code>{e(agent)}</code>"

    def add_contact(self, args: list[str], vip: bool) -> str:
        # Numbers are often typed with spaces ("+91 98000 00001"), so take every leading
        # token made of digits and phone punctuation as the number, and the rest as the name.
        i = 0
        while i < len(args) and args[i] and all(ch.isdigit() or ch in "+-()" for ch in args[i]):
            i += 1
        number, name = normalize_number("".join(args[:i])), " ".join(args[i:])[:100]
        if not args or not name:
            return f"Usage: /{'vip' if vip else 'contact'} +919800000001 Name"
        if len(number) < 8:
            return "That doesn't look like a phone number."
        with self.sessions() as s:
            s.merge(SavedContact(number=number, name=name, relation="vip" if vip else "contact", vip=vip))
            s.commit()
        return f"{'⭐ VIP' if vip else '👤 Contact'} saved: {e(name)} {e(number)}"

    def remove_contact(self, args: list[str]) -> str:
        if not args:
            return "Usage: /remove +919800000001"
        number = normalize_number("".join(args))
        with self.sessions() as s:
            row = s.get(SavedContact, number)
            if not row:
                return "Not in your saved contacts."
            s.delete(row)
            s.commit()
        return f"Removed {e(number)}"

    def list_contacts(self, _args: list[str]) -> str:
        with self.sessions() as s:
            rows = s.scalars(select(SavedContact).order_by(SavedContact.vip.desc(), SavedContact.name)).all()
        if not rows:
            return "No saved contacts yet. Add one with /vip +9198… Name"
        return "\n".join(f"{'⭐' if r.vip else '👤'} {e(r.name)} {e(r.number)}" for r in rows)

    def calls(self, _args: list[str]) -> str:
        with self.sessions() as s:
            rows = s.scalars(select(Call).order_by(Call.created_at.desc()).limit(5)).all()
        if not rows:
            return "No calls yet."
        icon = {"put_through": "📞", "message": "📩", "ended": "🚫"}
        out = []
        for c in rows:
            who = c.caller_name or c.from_number or "unknown"
            out.append(
                f"{icon.get(c.bucket, '•')} {e(who)} · {e(c.reason or c.status)}\n   <code>{e(c.execution_id)}</code>"
            )
        return "\n".join(out)

    def debug(self, args: list[str]) -> str:
        if not args:
            return "Usage: /debug <execution_id> (get ids from /calls)"
        from scripts.debug_call import report

        bolna = self.bolna_factory()
        try:
            bundle = bolna.get_execution_debug(args[0])
        except BolnaError:
            bundle = bolna.get_execution(args[0])
        return f"<pre>{e(report(bundle))[:3500]}</pre>"

    def testcall(self, args: list[str]) -> str:
        to = normalize_number("".join(args)) if args else self.s.owner_phone
        if not to:
            return "Usage: /testcall +919800000001"
        bolna = self.bolna_factory()
        agent = self.agent_id(bolna)
        if not agent:
            return "No agent yet. Send /setup."
        res = bolna.make_call(
            agent,
            to,
            user_data={"caller_name": "", "relation": "unknown", "is_vip": "no", "greeting": "Hi there"},
        )
        ex = res.get("execution_id") or res.get("id") or ""
        return (
            f"📲 Calling {e(to)} now. Pretend to be a caller: a telecaller, a clinic bot, a recruiter.\n"
            f"<code>{e(str(ex))}</code>"
        )
