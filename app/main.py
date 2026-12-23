"""Suno's backend. Bolna calls three endpoints, each with a token that says whose call it is:

- GET  /lookup           at call start, with the caller's number, so the agent knows who is calling;
- POST /tools/ask_owner  during the call, to ask the owner what to do (app/screening.py);
- POST /webhook          on every status change. A completed call lands in the app and rings the phone.
                         (Also served at /webhooks/bolna, for agents already pointing there.)

The app people use, and its API, are in app/web.py.
"""

import logging
import time
from datetime import timedelta
from typing import Annotated, Any

from fastapi import BackgroundTasks, FastAPI, Header, HTTPException, Query, Request
from fastapi.concurrency import run_in_threadpool
from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import sessionmaker

from app.accounts import Vault, ensure_operator
from app.caller_vars import caller_vars
from app.config import Settings, get_settings
from app.contacts import Contact, normalize_number
from app.db import Account, Call, Person, Screen, WebhookEvent, make_sessionmaker, utcnow
from app.execution import TERMINAL_STATUSES, CallSummary, parse_execution
from app.leads import LEAD, LeadCard, card_lines, parse_lead
from app.numbers import Numbers
from app.push import Pusher
from app.screening import Screener, screen_key
from app.web import bearer, client_ip, mount_static, web_router

log = logging.getLogger("suno")

# A summary claimed this long ago without being confirmed sent can be claimed again.
STALE_CLAIM = timedelta(minutes=5)
# The app asks for news every few seconds, so this recent means it's on screen somewhere.
APP_OPEN_S = 10
# A call never runs longer than this (call_terminate in agent/config.py, plus some room).
ONE_CALL = timedelta(minutes=4)


def _push_subject(base_url: str) -> str:
    """Push services want a way to reach whoever runs the server: the server's own https URL works."""
    return base_url if base_url.startswith("https://") else "mailto:suno@example.com"


def find_person(sessions: sessionmaker, account: Account, number: str) -> Contact | None:
    with sessions() as s:
        row = s.get(Person, (account.id, normalize_number(number)))
    return Contact(name=row.name, number=row.number, relation=row.kind, vip=row.kind == "vip") if row else None


def create_app(
    settings: Settings | None = None,
    sessions: sessionmaker | None = None,
    pusher: Pusher | None = None,
    numbers: Numbers | None = None,
) -> FastAPI:
    settings = settings or get_settings()
    sessions = sessions or make_sessionmaker(settings.database_url)
    ensure_operator(settings, sessions)
    pusher = pusher or Pusher(
        sessions,
        private_pem=settings.vapid_private_key,
        subject=settings.vapid_subject or _push_subject(settings.base_url),
    )
    numbers = numbers or Numbers(settings, Vault(settings.secret))
    app_seen: dict[int, float] = {}  # account id -> when its app last asked for news

    def ring(row: Screen) -> bool:
        """Ring the owner's phones. True if they can answer, from an alert or because the app is open."""
        try:
            reached = pusher.notify(
                row.account_id,
                {
                    "type": "screen",
                    "id": row.id,
                    "who": row.known_as or row.who or "Unknown caller",
                    "about": row.about,
                    "vip": row.vip,
                    "timeout_s": settings.screen_timeout_s,
                },
                ttl=int(settings.screen_timeout_s),
            )
        except Exception:  # an alert failing must never break the call
            log.exception("could not ring account %s", row.account_id)
            reached = 0
        return bool(reached) or time.monotonic() - app_seen.get(row.account_id, -APP_OPEN_S) < APP_OPEN_S

    screener = Screener(sessions, ring=ring, wait_s=settings.screen_wait_s, timeout_s=settings.screen_timeout_s)

    app = FastAPI(title="Suno", version="2.0.0")

    def by_token(column: Any, token: str | None) -> Account:
        """Whose call this is. The tokens are long and random, so finding the row is the check."""
        with sessions() as s:
            account = s.scalars(select(Account).where(column == token)).first() if token else None
        if account is None:
            raise HTTPException(401, "bad token")
        return account

    def already_on_a_call(account: Account, number: str, execution_id: str) -> bool:
        """Nobody can call twice at once: a second call from the same number is Suno's transfer coming back."""
        if not (number and execution_id):
            return False
        with sessions() as s:
            row = s.scalars(
                select(Call.execution_id)
                .where(Call.account_id == account.id, Call.direction == "inbound", Call.execution_id != execution_id)
                .where(Call.from_number == number, Call.status.not_in(TERMINAL_STATUSES | {"call-disconnected"}))
                .where(Call.created_at >= utcnow() - ONE_CALL)
            ).first()
        return row is not None

    @app.get("/health")
    def health() -> dict[str, Any]:
        return {"ok": True}

    # ---------- call start ----------

    @app.get("/lookup")
    def lookup(
        contact_number: str = Query(""),
        execution_id: str = Query(""),
        authorization: Annotated[str | None, Header()] = None,
    ) -> dict[str, str]:
        """Bolna's inbound caller lookup. Every key we return becomes a prompt variable.

        Must answer well under Bolna's timeout, so it only reads the database by key.
        Unknown callers get explicit defaults instead of a 404, so the prompt never sees NULL.
        """
        account = by_token(Account.lookup_token, bearer(authorization))
        number = normalize_number(contact_number)
        check = numbers.is_check(account, number)
        returned = (
            number == account.number != ""  # the call came from Suno's own number
            or screener.just_tried(account.id)
            or already_on_a_call(account, number, execution_id)
        )
        if number in (account.phone, account.number):
            contact_number = ""  # the carrier replaced the caller's number when forwarding
        known = find_person(sessions, account, contact_number)
        log.info("lookup account=%s execution=%s known=%s", account.id, execution_id, bool(known))
        return caller_vars(
            None if check else known,
            account.quiet_hours,
            number=contact_number,
            screening=account.screening,
            questions=account.questions,
            returned=returned and not check,
            check=check,
        )

    # ---------- during the call ----------

    @app.post("/tools/ask_owner")
    async def ask_owner(request: Request, token: str | None = Query(None)) -> dict[str, str]:
        """Bolna custom function. Returns the owner's decision, or "waiting" after a few seconds so the
        tool call never hits Bolna's timeout."""
        # No IP allowlist here: Bolna's published IPs are for execution webhooks, and tool calls
        # come from other addresses (seen live: every ask_owner got "ip not allowed"). The token guards it.
        account = await run_in_threadpool(by_token, Account.hook_token, token)
        try:
            body = await request.json()
        except ValueError:
            body = {}
        args = {**dict(request.query_params), **(body if isinstance(body, dict) else {})}

        def arg(name: str) -> str:
            value = str(args.get(name) or "").strip()
            return "" if value.startswith("%(") else value  # an unfilled Bolna placeholder

        number = "" if arg("caller_number") == "unknown" else arg("caller_number")
        known = await run_in_threadpool(find_person, sessions, account, number) if number else None
        key = screen_key(account.id, arg("call_sid"), arg("execution_id"), number, arg("who"))
        if await run_in_threadpool(screener.just_tried, account.id, key):
            return screener.answer("returned")
        return await run_in_threadpool(
            screener.ask,
            account.id,
            key,
            arg("who"),
            arg("about"),
            number,
            known.name if known else "",
            bool(known and known.vip),
        )

    # ---------- call end ----------

    def _alert(account: Account, call: Call) -> dict[str, Any] | None:
        """What to push for a finished call, or None when it isn't worth a buzz."""
        if call.lead is not None:
            if call.lead.get("outcome") != LEAD:
                return None
            lines = card_lines(LeadCard(**call.lead))
            return {"type": "lead", "id": call.execution_id, "title": lines[0], "body": "\n".join(lines[1:])}
        if call.is_check or call.bucket == "ended":  # turned away: it's in the app, no buzz
            return None
        known = find_person(sessions, account, call.from_number)
        who = known.name if known else call.caller_name or call.from_number or "Unknown caller"
        if call.caller_org and not known:
            who += f", {call.caller_org}"
        title = "Put through" if call.bucket == "put_through" else "New message"
        return {
            "type": "summary",
            "id": call.execution_id,
            "title": f"{title}: {who}",
            "body": " ".join(x for x in (call.reason, call.details) if x) or "No reason given",
        }

    def _notify(account: Account, execution_id: str) -> None:
        """Ring the owner's phones at most once per call, even if Bolna retries the webhook."""
        with sessions() as s:
            now = utcnow()
            claimed = s.execute(
                update(Call)
                .where(Call.execution_id == execution_id, Call.account_id == account.id)
                .where((Call.notified_at.is_(None)) | (Call.notified_at < now - STALE_CLAIM))
                .where(Call.direction != "outbound")
                .values(notified_at=now)
            ).rowcount
            s.commit()
            if not claimed:
                return
            message = _alert(account, s.get(Call, execution_id))
            if message is None:
                return
            sent = 0
            try:
                urgency = "high" if message["type"] == "lead" else "normal"
                sent = pusher.notify(account.id, message, ttl=24 * 3600, urgency=urgency)
            finally:
                if not sent and pusher.count(account.id):  # phones are set up but none got it: let a retry try again
                    s.execute(update(Call).where(Call.execution_id == execution_id).values(notified_at=None))
                    s.commit()

    def _record(account: Account, payload: dict[str, Any], summary: CallSummary) -> dict[str, Any]:
        with sessions() as s:
            call = s.get(Call, summary.execution_id)
            if call is not None and call.account_id != account.id:
                raise HTTPException(404, "no such call")

            # 1. Dedupe: the same (execution, status) is processed once.
            s.add(
                WebhookEvent(
                    account_id=account.id, execution_id=summary.execution_id, status=summary.status, payload=payload
                )
            )
            try:
                s.flush()
            except IntegrityError:
                s.rollback()
                return {"ok": True, "duplicate": True}

            # 2. Upsert the call. Statuses can arrive out of order; never go back from a final one.
            if call is None:
                check = summary.direction != "outbound" and numbers.is_check(account, summary.from_number)
                call = Call(execution_id=summary.execution_id, account_id=account.id, status="", is_check=check)
                s.add(call)
            if not (call.status in TERMINAL_STATUSES and summary.status not in TERMINAL_STATUSES):
                call.status = summary.status
            if not summary.direction and account.number:
                to = str((payload.get("telephony_data") or {}).get("to_number") or "")
                summary.direction = "inbound" if normalize_number(to) == account.number else ""
            for name in CallSummary.__dataclass_fields__:
                if name in ("execution_id", "status", "extras"):
                    continue
                value = getattr(summary, name)
                if value not in ("", 0, False, None):
                    setattr(call, name, value)
            if account.kind == "broker" and summary.status == "completed" and call.direction != "outbound":
                call.lead = vars(parse_lead(payload))
            s.commit()
        return {"ok": True}

    @app.post("/webhook")
    @app.post("/webhooks/bolna")
    async def webhook(request: Request, background: BackgroundTasks, token: str | None = Query(None)) -> dict[str, Any]:
        account = await run_in_threadpool(by_token, Account.hook_token, token)
        if settings.allowed_webhook_ips and client_ip(request) not in settings.allowed_webhook_ips:
            raise HTTPException(403, "ip not allowed")
        try:
            payload = await request.json()
        except ValueError:
            raise HTTPException(400, "body must be JSON") from None
        if not isinstance(payload, dict):
            raise HTTPException(400, "body must be a JSON object")
        summary = parse_execution(payload)
        if not summary.execution_id or not summary.status:
            raise HTTPException(422, "missing id or status")
        result = await run_in_threadpool(_record, account, payload, summary)
        # Only a completed call has a transcript and extractions. Reply fast, ring the phone after. A repeat
        # delivery comes here too: it may be what finally gets the alert out.
        if summary.status == "completed":
            background.add_task(_notify, account, summary.execution_id)
        return result

    app.include_router(web_router(settings, sessions, numbers, screener, pusher, app_seen))
    mount_static(app)
    return app


def get_app() -> FastAPI:
    """Entry point for uvicorn: `uvicorn app.main:get_app --factory`."""
    logging.basicConfig(level=logging.INFO)
    logging.getLogger("httpx").setLevel(logging.WARNING)
    return create_app()
