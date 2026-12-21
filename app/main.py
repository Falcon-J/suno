"""Suno's backend. Bolna calls two endpoints:

- GET  /lookup   at call start, with the caller's number, so the agent knows who is calling.
- POST /webhook  on every status change of a call; on `completed` we store it and send a summary.
                 (Also served at /webhooks/bolna, the path in the broker pilot brief.)

With AGENT_MODE=broker, a completed call becomes a lead card in the Suno app instead of a Telegram
summary: see app/leads.py.
"""

import hmac
import html
import logging
import re
from contextlib import asynccontextmanager
from datetime import timedelta
from typing import Annotated, Any

from fastapi import BackgroundTasks, Depends, FastAPI, Header, HTTPException, Query, Request
from fastapi.concurrency import run_in_threadpool
from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, sessionmaker

from app.caller_vars import caller_vars
from app.config import Settings, get_settings
from app.contacts import ContactBook
from app.db import Call, Lead, WebhookEvent, make_sessionmaker, utcnow
from app.execution import TERMINAL_STATUSES, CallSummary, parse_execution
from app.leads import LeadCard, card_lines, parse_lead
from app.notify import Notifier, format_summary, summary_buttons
from app.push import Pusher
from app.screening import Screener, screen_key
from app.telegram_bot import COMMANDS, DESCRIPTION, SHORT_DESCRIPTION, TelegramCommands
from app.web import mount_static, web_router

log = logging.getLogger("suno")

# A summary claimed this long ago without being confirmed sent can be claimed again.
STALE_CLAIM = timedelta(minutes=5)


def _token_ok(given: str | None, expected: str) -> bool:
    if not expected:  # not configured: open (local dev only)
        return True
    return bool(given) and hmac.compare_digest(given, expected)


def _push_subject(base_url: str) -> str:
    """Push services want a way to reach whoever runs the server: the server's own https URL works."""
    return base_url if base_url.startswith("https://") else "mailto:suno@example.com"


def _bearer(authorization: str | None) -> str | None:
    if authorization and authorization.lower().startswith("bearer "):
        return authorization[7:].strip()
    return None


def create_app(
    settings: Settings | None = None,
    notifier: Notifier | None = None,
    contacts: ContactBook | None = None,
    sessions: sessionmaker | None = None,
    commands: TelegramCommands | None = None,
    pusher: Pusher | None = None,
) -> FastAPI:
    settings = settings or get_settings()
    notifier = notifier or Notifier(settings.telegram_bot_token, settings.telegram_chat_id)
    contacts = contacts if contacts is not None else ContactBook.from_file(settings.contacts_file)
    sessions = sessions or make_sessionmaker(settings.database_url)

    commands = commands or TelegramCommands(settings, sessions, contacts)
    pusher = pusher or Pusher(
        sessions,
        private_pem=settings.vapid_private_key,
        subject=settings.vapid_subject or _push_subject(settings.base_url),
    )

    def push_screen(row) -> int:
        """Ring the owner's phones: a call is waiting for a decision."""
        return pusher.notify(
            {
                "type": "screen",
                "id": row.id,
                "who": row.known_as or row.who or "Unknown caller",
                "about": row.about,
                "number": row.caller_number,
                "vip": row.vip,
                "timeout_s": settings.screen_timeout_s,
            },
            ttl=int(settings.screen_timeout_s),
        )

    screener = Screener(
        sessions,
        send=lambda text, buttons: notifier.send_message(text, buttons=buttons),
        edit=notifier.edit_message,
        wait_s=settings.screen_wait_s,
        timeout_s=settings.screen_timeout_s,
        on_new=push_screen,
    )

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        # Point the Telegram bot at this deployment, so commands work without any manual setup.
        if notifier.enabled and not settings.broker_mode and not settings.base_url.startswith("http://localhost"):
            try:
                notifier.set_webhook(f"{settings.base_url}/telegram", settings.telegram_secret)
                notifier.configure_bot(COMMANDS, DESCRIPTION, SHORT_DESCRIPTION)
            except Exception as err:  # never block startup on Telegram
                log.warning("could not register Telegram webhook: %s", err)
        yield

    app = FastAPI(title="Suno", version="1.1.0", lifespan=lifespan)
    app.state.settings = settings
    app.state.contacts = contacts

    def db() -> Session:
        with sessions() as s:
            yield s

    DB = Annotated[Session, Depends(db)]

    find_contact = commands.find_contact  # one lookup for calls and Telegram: saved contacts win over the file

    @app.get("/health")
    def health() -> dict[str, Any]:
        return {"ok": True, "contacts": len(contacts)}

    # ---------- call start ----------

    @app.get("/lookup")
    def lookup(
        contact_number: str = Query(""),
        agent_id: str = Query(""),
        execution_id: str = Query(""),
        authorization: Annotated[str | None, Header()] = None,
    ) -> dict[str, str]:
        """Bolna's inbound caller lookup. Every key we return becomes a prompt variable.

        Must answer well under Bolna's timeout, so it only reads the in-memory contact book.
        Unknown callers get explicit defaults instead of a 404, so the prompt never sees NULL.
        """
        if not _token_ok(_bearer(authorization), settings.lookup_token):
            raise HTTPException(401, "bad token")
        c = find_contact(contact_number)
        log.info("lookup %s execution=%s known=%s", contact_number[-4:], execution_id, bool(c))
        return caller_vars(c, commands.quiet_window(), number=contact_number, screening=commands.screening())

    def _check_source(request: Request) -> None:
        allow = settings.allowed_webhook_ips
        if allow:
            # Render's proxy appends the real client IP; the leftmost entry is whatever the client sent.
            client_ip = (request.headers.get("x-forwarded-for") or "").split(",")[-1].strip() or (
                request.client.host if request.client else ""
            )
            if client_ip not in allow:
                raise HTTPException(403, "ip not allowed")

    # ---------- during the call: live screening ----------

    @app.post("/tools/ask_owner")
    async def ask_owner(request: Request, token: str | None = Query(None)) -> dict[str, str]:
        """Bolna custom function. Asks the owner on Telegram and returns their decision,
        or "waiting" after a few seconds so the tool call never hits Bolna's timeout."""
        if not _token_ok(token, settings.webhook_token):
            raise HTTPException(401, "bad token")
        # No IP allowlist here: Bolna's published IPs are for execution webhooks, and tool calls
        # come from other addresses (seen live: every ask_owner got "ip not allowed"). The token guards it.
        try:
            body = await request.json()
        except ValueError:
            body = {}
        if not isinstance(body, dict):
            body = {}
        args = {**dict(request.query_params), **body}

        def arg(name: str) -> str:
            value = str(args.get(name) or "").strip()
            return "" if value.startswith("%(") else value  # an unfilled Bolna placeholder

        number = arg("caller_number")
        if number == "unknown":
            number = ""
        known = find_contact(number) if number else None
        key = screen_key(arg("call_sid"), arg("execution_id"), number, arg("who"))
        log.info("ask_owner key=%s who=%r number=%s", key, arg("who"), number[-4:])
        return await run_in_threadpool(
            screener.ask,
            key,
            arg("who"),
            arg("about"),
            number,
            known.name if known else "",
            bool(known and known.vip),
        )

    # ---------- call end ----------

    def _send_summary(execution_id: str) -> None:
        """Send the Telegram line at most once per call, even if Bolna retries the webhook."""
        with sessions() as s:
            now = utcnow()
            claimed = s.execute(
                update(Call)
                .where(Call.execution_id == execution_id)
                .where((Call.notified_at.is_(None)) | (Call.notified_at < now - STALE_CLAIM))
                .values(notified_at=now)
            ).rowcount
            s.commit()
            if not claimed:
                return
            call = s.get(Call, execution_id)
            summary = CallSummary(**{k: getattr(call, k) for k in CallSummary.__dataclass_fields__ if hasattr(call, k)})
            known = find_contact(call.from_number)
            ok = False
            try:
                ok = notifier.send(
                    format_summary(summary, known.name if known else ""),
                    silent=summary.bucket == "ended",
                    buttons=summary_buttons(summary),
                )
            finally:
                if not ok:  # release the claim so a later retry can send it
                    call.notified_at = None
                    s.commit()
        if ok:
            _push_summary(summary, known.name if known else "")

    def _push_summary(summary: CallSummary, known_name: str) -> None:
        if summary.bucket == "ended":  # declined spam: logged in the app, no buzz
            return
        who = known_name or summary.caller_name or summary.from_number or "Unknown caller"
        if summary.caller_org and not known_name:
            who += f", {summary.caller_org}"
        title = {"put_through": "📞 Put through", "message": "📩 New message"}.get(summary.bucket, "📞 Call")
        pusher.notify(
            {
                "type": "summary",
                "execution_id": summary.execution_id,
                "title": f"{title}: {who}",
                "body": summary.reason or "No reason given",
            },
            ttl=24 * 3600,
            urgency="normal",
        )

    # ---------- call end, broker pilot: the lead card ----------

    def _store_lead(s: Session, payload: dict[str, Any]) -> None:
        """Write the card (or the no-card row) once. A retried delivery finds the row and leaves it."""
        card = parse_lead(payload)
        if not card.execution_id or s.get(Lead, card.execution_id) is not None:
            return
        s.add(
            Lead(
                execution_id=card.execution_id,
                outcome=card.outcome,
                number=card.number,
                name=card.name,
                requirement=card.requirement,
                area=card.area,
                budget=card.budget,
                callback_time=card.callback_time,
            )
        )

    def _push_lead(execution_id: str) -> None:
        """Ring the broker's phones with the card, at most once per call."""
        with sessions() as s:
            now = utcnow()
            claimed = s.execute(
                update(Lead)
                .where(Lead.execution_id == execution_id)
                .where(Lead.outcome == "Lead")
                .where((Lead.pushed_at.is_(None)) | (Lead.pushed_at < now - STALE_CLAIM))
                .values(pushed_at=now)
            ).rowcount
            s.commit()
            if not claimed:
                return
            lines = card_lines(LeadCard.from_row(s.get(Lead, execution_id)))
        sent = 0
        try:
            sent = pusher.notify(
                {"type": "lead", "id": execution_id, "title": lines[0], "body": "\n".join(lines[1:])},
                ttl=24 * 3600,
            )
        finally:
            if not sent and pusher.count():  # phones are signed up but none got it: let a retry try again
                with sessions() as s:
                    s.execute(update(Lead).where(Lead.execution_id == execution_id).values(pushed_at=None))
                    s.commit()

    def _after_call(execution_id: str) -> None:
        if settings.broker_mode:
            _push_lead(execution_id)
        else:
            _send_summary(execution_id)

    @app.post("/webhook")
    @app.post("/webhooks/bolna")
    async def webhook(
        request: Request,
        background: BackgroundTasks,
        s: DB,
        token: str | None = Query(None),
    ) -> dict[str, Any]:
        if not _token_ok(token, settings.webhook_token):
            raise HTTPException(401, "bad token")
        _check_source(request)

        try:
            payload = await request.json()
        except ValueError:
            raise HTTPException(400, "body must be JSON") from None
        if not isinstance(payload, dict):
            raise HTTPException(400, "body must be a JSON object")

        summary = parse_execution(payload)
        if not summary.execution_id or not summary.status:
            raise HTTPException(422, "missing id or status")

        # 1. Dedupe: the same (execution, status) is processed once.
        s.add(WebhookEvent(execution_id=summary.execution_id, status=summary.status, payload=payload))
        try:
            s.flush()
        except IntegrityError:
            s.rollback()
            if summary.status == "completed":  # a retry may be what finally gets the summary out
                background.add_task(_after_call, summary.execution_id)
            return {"ok": True, "duplicate": True}

        # 2. Upsert the call. Statuses can arrive out of order; never go back from a final one.
        call = s.get(Call, summary.execution_id)
        if call is None:
            call = Call(execution_id=summary.execution_id)
            s.add(call)
        if not (call.status in TERMINAL_STATUSES and summary.status not in TERMINAL_STATUSES):
            call.status = summary.status
        for name in CallSummary.__dataclass_fields__:
            if name in ("execution_id", "status", "extras"):
                continue
            value = getattr(summary, name)
            if value not in ("", 0, False, None):
                setattr(call, name, value)
        if settings.broker_mode and summary.status == "completed":
            _store_lead(s, payload)  # in the same commit, so the card is in the app before we answer
        s.commit()

        # 3. Only a completed call has transcript, recording and extractions. Reply fast, send later.
        if summary.status == "completed":
            background.add_task(_after_call, summary.execution_id)
        return {"ok": True}

    # ---------- Telegram control ----------

    SLOW = {"/sync": "⏳ Syncing with Bolna…", "/setup": "⏳ Creating your agent…", "/trace": "⏳ Reading the call…"}

    def _run_command(text: str) -> None:
        """Every command gets a reply, even when something breaks."""
        cmd = (text or "").strip().split(" ")[0].split("@")[0].lower()
        if cmd in SLOW:
            notifier.send(SLOW[cmd], silent=True)
        try:
            reply = commands.handle(text)
        except Exception as err:  # handle() catches command errors; this is the last net
            log.exception("command failed")
            reply = f"⚠️ Something went wrong: {type(err).__name__}"
        if not notifier.send(reply[:4000]):
            # Usually Telegram rejecting the HTML; send it as plain text instead.
            plain = re.sub(r"<[^>]+>", "", reply)
            notifier.send(html.unescape(plain)[:4000] or "Done.")

    @app.post("/telegram")
    async def telegram(
        request: Request,
        background: BackgroundTasks,
        secret: Annotated[str | None, Header(alias="X-Telegram-Bot-Api-Secret-Token")] = None,
    ) -> dict[str, bool]:
        if not settings.telegram_bot_token or not _token_ok(secret, settings.telegram_secret):
            raise HTTPException(401, "bad secret")
        update_ = await request.json()
        cb = update_.get("callback_query")
        if cb:  # a button under a call summary, or a live screening question
            if str((cb.get("from") or {}).get("id", "")) == str(settings.telegram_chat_id):
                data = cb.get("data", "")
                if data.startswith("scr:"):
                    # Decide right here, not in the background: the caller is on hold.
                    _, code, screen_id = (data.split(":") + ["", ""])[:3]
                    toast = await run_in_threadpool(
                        screener.decide, int(screen_id) if screen_id.isdigit() else -1, code
                    )
                    background.add_task(notifier.answer_callback, cb["id"], toast)
                else:
                    background.add_task(lambda: notifier.answer_callback(cb["id"], commands.handle_callback(data)))
            return {"ok": True}
        msg = update_.get("message") or update_.get("edited_message") or {}
        chat_id = str((msg.get("chat") or {}).get("id", ""))
        if chat_id != str(settings.telegram_chat_id):  # only the owner can control Suno
            log.info("ignoring Telegram message from chat %s", chat_id)
            return {"ok": True}
        background.add_task(_run_command, msg.get("text") or "")
        return {"ok": True}

    # ---------- web app (/app) and its API (/api) ----------

    app.include_router(web_router(settings, sessions, commands, screener, pusher))
    mount_static(app)

    # ---------- read API ----------

    @app.get("/calls")
    def list_calls(
        s: DB,
        authorization: Annotated[str | None, Header()] = None,
        limit: int = Query(50, ge=1, le=200),
    ) -> list[dict[str, Any]]:
        if not _token_ok(_bearer(authorization), settings.api_token):
            raise HTTPException(401, "bad token")
        rows = s.scalars(select(Call).order_by(Call.created_at.desc()).limit(limit)).all()
        return [
            {
                "execution_id": c.execution_id,
                "status": c.status,
                "from_number": c.from_number,
                "caller_name": c.caller_name,
                "caller_org": c.caller_org,
                "bucket": c.bucket,
                "reason": c.reason,
                "urgency": c.urgency,
                "callback_number": c.callback_number,
                "caller_is_ai": c.caller_is_ai,
                "transferred": c.transferred,
                "duration_s": c.duration_s,
                "notified": c.notified_at is not None,
                "created_at": c.created_at.isoformat(),
            }
            for c in rows
        ]

    return app


def get_app() -> FastAPI:
    """Entry point for uvicorn: `uvicorn app.main:get_app --factory`."""
    logging.basicConfig(level=logging.INFO)
    return create_app()
