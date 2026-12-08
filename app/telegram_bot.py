"""Control Suno from Telegram, so nothing needs a laptop.

Only messages from TELEGRAM_CHAT_ID are answered. Every reply is HTML-escaped.
"""

import html
import logging
import re
from collections.abc import Callable
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import sessionmaker

from agent.bolna import Bolna, BolnaError
from agent.config import build_agent_payload
from agent.extractions import DISPOSITIONS
from agent.lint import check_tool_variables
from app.caller_vars import caller_vars, parse_window
from app.config import Settings
from app.contacts import Contact, ContactBook, normalize_number
from app.db import KV, Call, SavedContact

log = logging.getLogger("suno.telegram")

COMMANDS = [
    ("status", "Check that everything is connected"),
    ("calls", "Your last 5 calls"),
    ("vip", "Always put this person through: /vip +91… Name"),
    ("contact", "Known caller, takes a message: /contact +91… Name"),
    ("block", "Never take this number: /block +91…"),
    ("remove", "Forget a number: /remove +91…"),
    ("contacts", "List saved contacts"),
    ("screen", "Ask me live before Suno decides: /screen on or off"),
    ("quiet", "Quiet hours: /quiet 22:00-07:00 or /quiet off"),
    ("testcall", "Suno calls you so you can play a caller"),
    ("debug", "Latency per turn: /debug <execution_id>"),
    ("trace", "What Suno did on a call, tools included: /trace [id]"),
    ("number", "Link your Bolna number and get forwarding codes"),
    ("setup", "Create your Suno agent on Bolna"),
    ("sync", "Push the latest prompt and settings to Bolna"),
    ("help", "What Suno can do"),
]

DESCRIPTION = (
    "Suno is your AI call screener, built on Bolna. It answers the calls you decline or miss, "
    "finds out who is calling and why, and asks you here, live: take it, message or decline. "
    "Every call ends in a one-line summary. Telecallers and spam get screened out."
)
SHORT_DESCRIPTION = "Your AI call screener. Answers the calls you can't take."

HELP = (
    "<b>Suno</b> · your AI call screener\n\n"
    "<b>Calls</b>\n/testcall [+91…] – Suno rings you or a friend\n/calls – last 5 calls\n"
    "/trace – what Suno did on the last call\n/debug &lt;id&gt; – latency per turn\n\n"
    "<b>People</b>\n/vip +91… Name – always put through\n/contact +91… Name – takes a message\n"
    "/block +91… – screen out\n/remove +91… · /contacts\n\n"
    "<b>Rules</b>\n/screen on – Suno asks you here, live, before deciding\n/screen off – Suno decides alone\n"
    "/quiet 22:00-07:00 – only emergencies get through\n/quiet off\n\n"
    "<b>Setup</b>\n/status · /setup · /sync · /number"
)

WELCOME = (
    "👋 <b>Welcome to Suno</b>\n\n"
    "I answer the calls you decline or miss, find out who's calling and why, and ask you here, live.\n\n"
    "🔔 <b>Live card</b>: tap Take it myself, Message or Decline\n"
    "📞 <b>Put through</b>: VIPs and real emergencies\n"
    "📩 <b>Message</b>: real calls that can wait\n"
    "🚫 <b>Screened out</b>: sales, spam, robocalls\n\n"
    "Start with /status, then /setup. Type /help any time."
)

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

    def quiet_window(self) -> str:
        stored = self._kv("quiet_hours")
        return self.s.quiet_hours if stored == "" else ("" if stored == "off" else stored)

    def screening(self) -> str:
        """Live screening is on unless turned off with /screen off."""
        return "off" if self._kv("screening") == "off" else "on"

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
            "/start": lambda a: WELCOME,
            "/help": lambda a: HELP,
            "/status": self.status,
            "/setup": self.setup,
            "/sync": self.sync,
            "/vip": lambda a: self.add_contact(a, vip=True),
            "/block": lambda a: self.add_contact(a, vip=False, blocked=True),
            "/quiet": self.quiet,
            "/screen": self.screen,
            "/contact": lambda a: self.add_contact(a, vip=False),
            "/remove": self.remove_contact,
            "/contacts": self.list_contacts,
            "/calls": self.calls,
            "/debug": self.debug,
            "/trace": self.trace,
            "/number": self.number,
            "/testcall": self.testcall,
        }.get(cmd)
        if handler is None:
            return "Unknown command.\n\n" + HELP
        try:
            return handler(args)
        except Exception as err:
            if not isinstance(err, BolnaError):
                log.exception("command %s failed", cmd)
                return f"⚠️ {e(cmd)} failed: <code>{e(type(err).__name__)}: {e(str(err)[:300])}</code>"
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
        window = self.quiet_window()
        lines.append(f"Quiet hours: {e(window)}" if window else "Quiet hours: off")
        lines.append(f"Live screening: {self.screening()}")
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
        payload = self.payload()
        problems = check_tool_variables(payload)
        if problems:
            return "❌ <b>Not created</b>: these tool settings would break live calls.\n" + "\n".join(
                f"• {e(p)}" for p in problems
            )
        res = bolna.create_agent(payload)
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
        payload = self.payload()
        problems = check_tool_variables(payload)
        if problems:
            return "❌ <b>Not synced</b>: these tool settings would break live calls.\n" + "\n".join(
                f"• {e(p)}" for p in problems
            )
        bolna.update_agent(agent, payload)
        lines = [
            f"✅ <b>Synced</b> to <code>{e(agent)}</code>",
            "• Prompt and voice settings updated",
            "• Tools: transfer_to_owner, ask_owner (variables checked ✅)",
        ]
        try:
            replaced = self._replace_dispositions(bolna, agent)
            lines.append(f"• {replaced} extractions replaced")
        except Exception as err:  # the agent itself is updated; extractions are a bonus
            log.warning("disposition sync failed: %s", err)
            lines.append(f"⚠️ Extractions not updated: {e(str(err)[:200])}")
        lines.append(f"Live screening: {self.screening()} · try /testcall")
        return "\n".join(lines)

    def _replace_dispositions(self, bolna: Bolna, agent: str) -> int:
        """Swap our extractions for the versions in the repo. Others on the agent are left alone."""
        ours = {d["name"] for d in DISPOSITIONS}
        data = bolna.list_dispositions(agent) or []
        rows = data.get("data", data) if isinstance(data, dict) else data
        for row in rows if isinstance(rows, list) else []:
            if isinstance(row, dict) and row.get("name") in ours and row.get("id"):
                bolna.delete_disposition(row["id"])
        bolna.bulk_create_dispositions(agent, DISPOSITIONS)
        return len(DISPOSITIONS)

    def quiet(self, args: list[str]) -> str:
        if not args:
            window = self.quiet_window()
            return (
                f"🌙 Quiet hours: <b>{e(window)}</b> (India time)"
                if window
                else "Quiet hours are off. Set them with /quiet 22:00-07:00"
            )
        raw = "".join(args).lower()
        if raw == "off":
            self._set_kv("quiet_hours", "off")
            return "☀️ Quiet hours off. VIPs get put through any time."
        try:
            parse_window(raw)
        except ValueError:
            return "Use 24-hour times, like /quiet 22:00-07:00"
        self._set_kv("quiet_hours", raw)
        return f"🌙 Quiet hours set: <b>{e(raw)}</b>. Only real emergencies get through then, even for VIPs."

    def screen(self, args: list[str]) -> str:
        choice = "".join(args).lower()
        if choice in ("on", "off"):
            self._set_kv("screening", choice)
        elif choice:
            return "Use /screen on or /screen off"
        if self.screening() == "on":
            return (
                "🔔 Live screening is <b>on</b>. When someone calls, Suno asks who it is and why, then asks you "
                "here: put through, message or decline. No tap in 20 seconds and Suno takes a message.\n"
                "Blocked numbers and obvious spam are handled without asking. /screen off to let Suno decide alone."
            )
        return "Live screening is <b>off</b>. Suno decides by your VIP list and rules. /screen on to be asked."

    def handle_callback(self, data: str) -> str:
        """Buttons under a call summary: make the caller a VIP, or block them."""
        if data == "noop":
            return "Already handled."
        action, _, execution_id = (data or "").partition(":")
        with self.sessions() as s:
            call = s.get(Call, execution_id)
        if call is None or not call.from_number:
            return "I can't find that call any more."
        name = call.caller_name or "Caller"
        if action == "vip":
            self.add_contact([call.from_number, name], vip=True)
            return f"⭐ {name} is now a VIP"
        if action == "block":
            self.add_contact([call.from_number, name], vip=False, blocked=True)
            return f"🚫 Blocked {call.from_number}"
        return "Unknown button"

    def add_contact(self, args: list[str], vip: bool, blocked: bool = False) -> str:
        # Numbers are often typed with spaces ("+91 98000 00001"), so take every leading
        # token made of digits and phone punctuation as the number, and the rest as the name.
        i = 0
        while i < len(args) and args[i] and all(ch.isdigit() or ch in "+-()" for ch in args[i]):
            i += 1
        number, name = normalize_number("".join(args[:i])), " ".join(args[i:])[:100]
        if blocked and not name:
            name = "Blocked"
        if not args or not name:
            return f"Usage: /{'vip' if vip else 'contact'} +919800000001 Name"
        if len(number) < 8:
            return "That doesn't look like a phone number."
        with self.sessions() as s:
            relation = "blocked" if blocked else ("vip" if vip else "contact")
            s.merge(SavedContact(number=number, name=name, relation=relation, vip=vip))
            s.commit()
        label = "🚫 Blocked" if blocked else ("⭐ VIP" if vip else "👤 Contact")
        return f"{label} saved: {e(name)} {e(number)}"

    def remove_contact(self, args: list[str]) -> str:
        if not args:
            return "Usage: /remove +919800000001"
        raw = " ".join(args)
        with self.sessions() as s:
            if any(ch.isdigit() for ch in raw):
                row = s.get(SavedContact, normalize_number(raw))
            else:  # by name, e.g. /remove omkar
                row = s.scalars(select(SavedContact).where(func.lower(SavedContact.name) == raw.lower())).first()
            if not row:
                return "Not in your saved contacts."
            removed = f"{row.name} {row.number}"
            s.delete(row)
            s.commit()
        return f"Removed {e(removed)}"

    def list_contacts(self, _args: list[str]) -> str:
        with self.sessions() as s:
            rows = s.scalars(select(SavedContact).order_by(SavedContact.vip.desc(), SavedContact.name)).all()
        if not rows:
            return "No saved contacts yet. Add one with /vip +9198… Name"
        icon = lambda r: "🚫" if r.relation == "blocked" else ("⭐" if r.vip else "👤")  # noqa: E731
        return "\n".join(f"{icon(r)} {e(r.name)} {e(r.number)}" for r in rows)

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
            return "Usage: /debug &lt;execution_id&gt; (get ids from /calls)"
        from scripts.debug_call import report

        bolna = self.bolna_factory()
        try:
            bundle = bolna.get_execution_debug(args[0])
        except BolnaError:
            bundle = bolna.get_execution(args[0])
        return f"<pre>{e(report(bundle))[:3500]}</pre>"

    def trace(self, args: list[str]) -> str:
        """Why didn't Suno ask me? Shows whether the live agent has the tool, and every tool
        request and response Bolna logged for the call, with the exact substituted values."""
        bolna = self.bolna_factory()
        agent = self.agent_id(bolna)
        execution_id = args[0] if args else ""
        if not execution_id:
            with self.sessions() as s:
                last = s.scalars(select(Call).order_by(Call.created_at.desc()).limit(1)).first()
            execution_id = last.execution_id if last else ""
        lines = []
        if agent:
            cfg = bolna.get_agent(agent) or {}
            names = [
                t.get("name", "")
                for task in (cfg.get("agent_config") or cfg).get("tasks", [])
                for t in ((task.get("tools_config") or {}).get("api_tools") or {}).get("tools", [])
            ]
            mark = "✅" if "ask_owner" in names else "❌ missing, send /sync"
            lines.append(f"Agent tools: {e(', '.join(names) or 'none')} {mark}")
        if not execution_id:
            return "\n".join(lines + ["No calls logged yet. Use /trace &lt;execution_id&gt;."])
        lines.append(f"Call <code>{e(execution_id)}</code>")
        try:
            ex = bolna.get_execution(execution_id) or {}
            lines.append(
                f"Status: {e(str(ex.get('status', '?')))} · ended by: {e(str(ex.get('termination_reason') or '-'))}"
            )
            ctx = ex.get("context_details") or {}
            udata = (ctx.get("recipient_data") or ctx.get("user_data") or {}) if isinstance(ctx, dict) else {}
            if isinstance(udata, dict) and udata:
                lines.append(
                    f"Variables: screening={e(str(udata.get('screening', '?')))}, is_vip={e(str(udata.get('is_vip', '?')))}"
                )
        except Exception as err:
            lines.append(f"(execution not readable: {e(str(err)[:120])})")
        data = bolna.get_execution_log(execution_id) or {}
        entries = data.get("data", data) if isinstance(data, dict) else data
        entries = entries if isinstance(entries, list) else []
        comps: dict[str, int] = {}
        for entry in entries:
            if isinstance(entry, dict):
                comps[str(entry.get("component", "?"))] = comps.get(str(entry.get("component", "?")), 0) + 1
        lines.append(
            f"Log entries: {len(entries)} "
            + (f"({e(', '.join(f'{k} {v}' for k, v in comps.items()))})" if comps else "")
        )
        if not entries:
            return "\n".join(lines + ["The log is empty. If the call is still going, run /trace again after it ends."])
        said = [
            str(x.get("data", ""))[:120]
            for x in entries
            if isinstance(x, dict) and x.get("component") == "llm" and x.get("type") == "response"
        ]
        for text in said[-4:]:
            lines.append(f"🗣 Suno: {e(text)}")
        shown = 0
        for entry in entries:
            if not isinstance(entry, dict):
                continue
            text = re.sub(r"token=[^\s&'\")]+", "token=***", str(entry.get("data", "")))
            comp = entry.get("component", "")
            if comp == "tool" or entry.get("tool_name") or "function_call" in text:
                kind = f"{comp} {entry.get('type', '')} {entry.get('tool_name', '')}".strip()
                lines.append(f"• <b>{e(kind)}</b>: <code>{e(text[:300])}</code>")
                shown += 1
            if shown >= 12:
                break
        if not shown:
            lines.append("No tool calls in this call: the LLM never used ask_owner or the transfer.")
        return "\n".join(lines)

    def number(self, args: list[str]) -> str:
        """List Bolna numbers, link one to Suno for inbound calls, and show the forwarding codes."""
        bolna = self.bolna_factory()
        agent = self.agent_id(bolna)
        if not agent:
            return "No agent yet. Send /setup first."
        data = bolna.list_phone_numbers() or []
        nums = data.get("data", data) if isinstance(data, dict) else data
        nums = [n for n in (nums if isinstance(nums, list) else []) if isinstance(n, dict) and n.get("phone_number")]
        if not nums:
            return (
                "No phone number on your Bolna account yet.\n\n"
                "Buy one in the Bolna dashboard → Phone numbers ($5/month). Pick an <b>Indian</b> number so "
                "forwarding from your SIM is a normal local call (Indian numbers need KYC). Then send /number again."
            )
        pick = None
        if args and args[0].lower() == "link" and len(args) > 1:
            want = normalize_number("".join(args[1:]))
            pick = next((n for n in nums if normalize_number(str(n["phone_number"])) == want), None)
            if pick is None:
                return f"{e(want)} isn't on your Bolna account."
        elif len(nums) == 1:
            pick = nums[0]
        if pick is None:
            listing = "\n".join(
                f"• {e(str(n['phone_number']))}{' ✅ Suno' if n.get('agent_id') == agent else ''}" for n in nums
            )
            return f"Your Bolna numbers:\n{listing}\n\nLink one with /number link +91…"
        if pick.get("agent_id") != agent:
            bolna.set_inbound_agent(agent, str(pick["id"]))
            self._set_kv("suno_number", str(pick["phone_number"]))
            head = f"✅ Linked <b>{e(str(pick['phone_number']))}</b> to Suno. Calls to it are answered by Suno now."
        else:
            head = f"✅ <b>{e(str(pick['phone_number']))}</b> is already linked to Suno."
        local = re.sub(r"[^\d+]", "", str(pick["phone_number"]))  # full +91… works in GSM forwarding codes
        return (
            f"{head}\n\n<b>Now set forwarding on your phone</b> (dial each, press call):\n"
            f"• Calls you don't answer in 15 s: <code>**61*{e(local)}**15#</code>\n"
            f"• Calls you decline: <code>**67*{e(local)}#</code>\n"
            "Skip the second one if you want a decline to stay a real decline.\n"
            "Turn off: <code>##61#</code> and <code>##67#</code>\n\n"
            "Then have a friend call you and let it ring. Suno answers and asks you here."
        )

    def testcall(self, args: list[str]) -> str:
        to = normalize_number("".join(args)) if args else self.s.owner_phone
        if not to:
            return "Usage: /testcall +919800000001"
        bolna = self.bolna_factory()
        agent = self.agent_id(bolna)
        if not agent:
            return "No agent yet. Send /setup."
        contact = self.find_contact(to)
        res = bolna.make_call(
            agent, to, user_data=caller_vars(contact, self.quiet_window(), number=to, screening=self.screening())
        )
        ex = res.get("execution_id") or res.get("id") or ""
        if contact:
            tag = "VIP, can be put through" if contact.vip else e(contact.relation or "contact")
            who = f"Suno will treat them as <b>{e(contact.name)}</b> ({tag})."
        else:
            who = "Pretend to be a caller: a telecaller, a clinic bot, a recruiter."
        if to == normalize_number(self.s.owner_phone):
            who += (
                "\n<i>You're the caller on this one, so 'Take it myself' can't ring you: your phone is "
                "already on the call. Try /testcall +91… with a friend to see the transfer.</i>"
            )
        return f"📲 Calling {e(to)} now. {who}\n<code>{e(str(ex))}</code>"

    def find_contact(self, number: str) -> Contact | None:
        """Same lookup as /lookup: contacts saved from Telegram win over the file."""
        with self.sessions() as s:
            row = s.get(SavedContact, normalize_number(number))
            if row:
                return Contact(name=row.name, number=row.number, relation=row.relation, vip=row.vip)
        return self.file_contacts.find(number)
