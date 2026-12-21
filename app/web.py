"""The Suno web app: a small installable PWA, served at /app, that does what the Telegram bot does.

- Leads (broker pilot): the after-call lead card, with Called back and Not a lead.
- Live: calls waiting for your decision, with the same first-tap-wins logic as the Telegram card.
- Calls: the call log with summary, transcript and recording.
- Contacts: VIPs, known contacts and blocked numbers.
- Setup: live screening, quiet hours, a test call and the call forwarding codes.

The JSON API lives under /api and uses the same bearer token as /calls (API_TOKEN).
"""

import hmac
import html
import re
from datetime import timedelta
from pathlib import Path
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Header, HTTPException
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import FileResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.orm import sessionmaker

from app.caller_vars import parse_window
from app.config import Settings
from app.contacts import normalize_number
from app.db import Call, Lead, SavedContact, Screen, utcnow
from app.leads import ACTIONS, HINT, LeadCard, card_lines
from app.push import Pusher
from app.screening import Screener, _aware
from app.telegram_bot import TelegramCommands

STATIC = Path(__file__).parent / "static"

# How long a decided card stays on the Live tab, so "Take it myself instead" can still be tapped.
RECENT = timedelta(seconds=90)

CODES = {"put_through": "p", "message": "m", "decline": "d"}


def plain(text: str) -> str:
    """Telegram replies are HTML; the web app shows text."""
    return html.unescape(re.sub(r"<[^>]+>", "", text or ""))


def forwarding_codes(number: str) -> list[dict[str, str]]:
    if not number:
        return []
    n = re.sub(r"[^\d+]", "", number)
    return [
        {"label": "Calls you don't answer in 15 s", "code": f"**61*{n}**15#"},
        {"label": "Calls you decline or while you're busy", "code": f"**67*{n}#"},
        {"label": "Everything (focus mode)", "code": f"**21*{n}#"},
        {"label": "Turn focus mode off", "code": "##21#"},
        {"label": "Turn all forwarding off", "code": "##002#"},
    ]


class Decision(BaseModel):
    decision: str


class SettingsIn(BaseModel):
    screening: str | None = None
    quiet_hours: str | None = None
    suno_number: str | None = None


class ContactIn(BaseModel):
    number: str
    name: str = ""
    kind: str = "contact"  # contact | vip | blocked


class TestCallIn(BaseModel):
    number: str = ""


class PushKeys(BaseModel):
    p256dh: str
    auth: str


class PushSubIn(BaseModel):
    endpoint: str
    keys: PushKeys
    label: str = ""


class PushEndpoint(BaseModel):
    endpoint: str


class PushLeadAction(BaseModel):
    endpoint: str
    lead_id: str
    action: str  # cb | nl


class PushDecision(BaseModel):
    endpoint: str
    screen_id: int
    decision: str


def web_router(
    settings: Settings, sessions: sessionmaker, commands: TelegramCommands, screener: Screener, pusher: Pusher
) -> APIRouter:
    router = APIRouter()

    def auth(authorization: Annotated[str | None, Header()] = None) -> None:
        expected = settings.api_token
        if not expected:
            # Open only when running locally; a deployed app must set API_TOKEN.
            if settings.base_url.startswith("http://localhost"):
                return
            raise HTTPException(503, "Set API_TOKEN to use the web app")
        given = authorization[7:].strip() if authorization and authorization.lower().startswith("bearer ") else ""
        if not (given and hmac.compare_digest(given, expected)):
            raise HTTPException(401, "bad token")

    api = APIRouter(prefix="/api", dependencies=[Depends(auth)])

    # ---------- live screening ----------

    def screen_json(row: Screen) -> dict[str, Any]:
        left = 0
        if not row.decision:
            elapsed = (utcnow() - _aware(row.asked_at)).total_seconds()
            left = max(int(settings.screen_timeout_s - elapsed + 0.999), 0)
        return {
            "id": row.id,
            "who": row.known_as or row.who or "Unknown caller",
            "says": row.who if row.known_as and row.who and row.who.lower() != row.known_as.lower() else "",
            "about": row.about,
            "number": row.caller_number,
            "vip": row.vip,
            "decision": row.decision,
            "seconds_left": left,
            "asked_at": _aware(row.asked_at).isoformat(),
        }

    @api.get("/live")
    def live() -> dict[str, Any]:
        now = utcnow()
        with sessions() as s:
            rows = s.scalars(select(Screen).order_by(Screen.id.desc()).limit(10)).all()
        out = []
        for r in rows:
            asked = _aware(r.asked_at)
            if not r.decision and now - asked < timedelta(seconds=settings.screen_timeout_s + 10):
                out.append(screen_json(r))
            elif r.decision and r.decided_at and now - _aware(r.decided_at) < RECENT:
                out.append(screen_json(r))
        return {"screens": out, "timeout_s": settings.screen_timeout_s}

    @api.post("/live/{screen_id}")
    async def decide(screen_id: int, body: Decision) -> dict[str, Any]:
        code = CODES.get(body.decision)
        if not code:
            raise HTTPException(422, "decision must be put_through, message or decline")
        # Same path as a Telegram tap, so the first answer wins whichever app it came from.
        toast = await run_in_threadpool(screener.decide, screen_id, code)
        with sessions() as s:
            row = s.get(Screen, screen_id)
            return {"toast": toast, "screen": screen_json(row) if row else None}

    # ---------- leads (broker pilot) ----------

    def lead_json(row: Lead) -> dict[str, Any]:
        lines = card_lines(LeadCard.from_row(row))
        return {
            "id": row.execution_id,
            "title": lines[0],
            "lines": lines[1:],
            "number": row.number,
            "status": row.status,
            "created_at": _aware(row.created_at).isoformat(),
        }

    def set_lead_status(lead_id: str, action: str) -> dict[str, Any]:
        status = ACTIONS.get(action)
        if not status:
            raise HTTPException(422, "action must be cb (Called back) or nl (Not a lead)")
        with sessions() as s:
            row = s.get(Lead, lead_id)
            if row is None or row.outcome != "Lead":
                raise HTTPException(404, "no such lead")
            row.status = status  # the last tap wins, so a wrong tap can be fixed
            row.status_at = utcnow()
            s.commit()
            return lead_json(row)

    @api.get("/leads")
    def leads(limit: int = 50) -> dict[str, Any]:
        limit = min(max(limit, 1), 200)
        with sessions() as s:
            cards = s.scalars(
                select(Lead).where(Lead.outcome == "Lead").order_by(Lead.created_at.desc()).limit(limit)
            ).all()
            since = utcnow() - timedelta(days=1)
            skipped = s.scalars(
                select(Lead.outcome).where(Lead.outcome != "Lead").where(Lead.created_at >= since)
            ).all()
        return {
            "leads": [lead_json(r) for r in cards],
            "hint": HINT,
            "no_card_24h": {o: skipped.count(o) for o in sorted(set(skipped))},
        }

    @api.post("/leads/{lead_id}/{action}")
    def lead_action(lead_id: str, action: str) -> dict[str, Any]:
        return set_lead_status(lead_id, action)

    # ---------- call log ----------

    def call_json(c: Call, full: bool = False) -> dict[str, Any]:
        known = commands.find_contact(c.from_number) if c.from_number else None
        out = {
            "execution_id": c.execution_id,
            "status": c.status,
            "from_number": c.from_number,
            "known_as": known.name if known else "",
            "relation": known.relation if known else "",
            "caller_name": c.caller_name,
            "caller_org": c.caller_org,
            "bucket": c.bucket,
            "reason": c.reason,
            "urgency": c.urgency,
            "callback_number": c.callback_number,
            "caller_is_ai": c.caller_is_ai,
            "transferred": c.transferred,
            "duration_s": c.duration_s,
            "created_at": _aware(c.created_at).isoformat(),
            "has_recording": bool(c.recording_url),
        }
        if full:
            out["transcript"] = c.transcript
            out["recording_url"] = c.recording_url
        return out

    @api.get("/calls")
    def calls(limit: int = 50) -> list[dict[str, Any]]:
        limit = min(max(limit, 1), 200)
        with sessions() as s:
            rows = s.scalars(select(Call).order_by(Call.created_at.desc()).limit(limit)).all()
        return [call_json(c) for c in rows]

    @api.get("/calls/{execution_id}")
    def call_detail(execution_id: str) -> dict[str, Any]:
        with sessions() as s:
            c = s.get(Call, execution_id)
        if c is None:
            raise HTTPException(404, "no such call")
        return call_json(c, full=True)

    @api.post("/calls/{execution_id}/{action}")
    def call_action(execution_id: str, action: str) -> dict[str, str]:
        if action not in ("vip", "block"):
            raise HTTPException(404, "unknown action")
        return {"message": plain(commands.handle_callback(f"{action}:{execution_id}"))}

    # ---------- contacts ----------

    @api.get("/contacts")
    def contacts() -> list[dict[str, Any]]:
        with sessions() as s:
            saved = s.scalars(select(SavedContact).order_by(SavedContact.vip.desc(), SavedContact.name)).all()
        out = [
            {
                "number": r.number,
                "name": r.name,
                "kind": "blocked" if r.relation == "blocked" else ("vip" if r.vip else "contact"),
                "editable": True,
            }
            for r in saved
        ]
        seen = {r["number"] for r in out}
        for c in commands.file_contacts.all():
            n = normalize_number(c.number)
            if n not in seen:
                kind = "blocked" if c.relation == "blocked" else ("vip" if c.vip else "contact")
                out.append({"number": n, "name": c.name, "kind": kind, "editable": False})
        return out

    @api.post("/contacts")
    def add_contact(body: ContactIn) -> dict[str, str]:
        if body.kind not in ("contact", "vip", "blocked"):
            raise HTTPException(422, "kind must be contact, vip or blocked")
        number = normalize_number(body.number)
        if len(number) < 9:
            raise HTTPException(422, "That doesn't look like a phone number.")
        name = body.name.strip() or ("Blocked" if body.kind == "blocked" else "")
        if not name:
            raise HTTPException(422, "Add a name.")
        msg = commands.add_contact([number, name], vip=body.kind == "vip", blocked=body.kind == "blocked")
        return {"message": plain(msg)}

    @api.delete("/contacts/{number}")
    def remove_contact(number: str) -> dict[str, str]:
        return {"message": plain(commands.remove_contact([number]))}

    # ---------- settings ----------

    def settings_json() -> dict[str, Any]:
        number = commands._kv("suno_number")
        return {
            "owner_name": settings.owner_name,
            "mode": "broker" if settings.broker_mode else "screener",
            "screening": commands.screening(),
            "quiet_hours": commands.quiet_window(),
            "suno_number": number,
            "forwarding": forwarding_codes(number),
            "telegram": bool(settings.telegram_bot_token and settings.telegram_chat_id),
            "agent_ready": bool(commands.agent_id()),
            "owner_phone_set": bool(settings.owner_phone),
            "push_devices": pusher.count(),
        }

    @api.get("/settings")
    def get_settings_() -> dict[str, Any]:
        return settings_json()

    @api.post("/settings")
    def set_settings(body: SettingsIn) -> dict[str, Any]:
        if body.screening is not None:
            if body.screening not in ("on", "off"):
                raise HTTPException(422, "screening must be on or off")
            commands.screen([body.screening])
        if body.quiet_hours is not None:
            raw = body.quiet_hours.replace(" ", "").lower() or "off"
            if raw != "off":
                try:
                    parse_window(raw)
                except ValueError:
                    raise HTTPException(422, "Use 24-hour times, like 22:00-07:00") from None
            commands.quiet([raw])
        if body.suno_number is not None:
            n = normalize_number(body.suno_number) if body.suno_number.strip() else ""
            if n and len(n) < 9:
                raise HTTPException(422, "That doesn't look like a phone number.")
            commands._set_kv("suno_number", n)
        return settings_json()

    @api.post("/testcall")
    def testcall(body: TestCallIn) -> dict[str, str]:
        try:
            msg = commands.testcall([body.number] if body.number.strip() else [])
        except Exception as err:  # Bolna errors: show them, don't 500
            raise HTTPException(502, f"Bolna: {err}") from None
        return {"message": plain(msg)}

    # ---------- phone alerts (web push) ----------

    def valid_push_endpoint(endpoint: str) -> bool:
        return endpoint.startswith("https://") and len(endpoint) <= 1024

    @api.get("/push/key")
    def push_key() -> dict[str, Any]:
        return {"public_key": pusher.public_key(), "devices": pusher.count()}

    @api.post("/push/subscribe")
    def push_subscribe(body: PushSubIn) -> dict[str, Any]:
        if not valid_push_endpoint(body.endpoint):
            raise HTTPException(422, "bad push endpoint")
        pusher.subscribe(body.endpoint, body.keys.p256dh, body.keys.auth, body.label)
        return {"ok": True, "devices": pusher.count()}

    @api.post("/push/unsubscribe")
    def push_unsubscribe(body: PushEndpoint) -> dict[str, Any]:
        pusher.unsubscribe(body.endpoint)
        return {"ok": True, "devices": pusher.count()}

    @api.post("/push/test")
    async def push_test() -> dict[str, Any]:
        sent = await run_in_threadpool(
            pusher.notify,
            {"type": "test", "title": "🔔 Suno alerts work", "body": "This is how a call will reach you."},
        )
        return {"sent": sent}

    router.include_router(api)

    @router.post("/push/decide")
    async def push_decide(body: PushDecision) -> dict[str, str]:
        """A button on a call notification. The service worker has no API token, so the device's own
        push subscription (an unguessable URL only this server and that phone know) proves who it is."""
        code = CODES.get(body.decision)
        if not code:
            raise HTTPException(422, "bad decision")
        if not (valid_push_endpoint(body.endpoint) and pusher.is_subscribed(body.endpoint)):
            raise HTTPException(401, "unknown device")
        toast = await run_in_threadpool(screener.decide, body.screen_id, code)
        return {"toast": toast}

    @router.post("/push/lead")
    def push_lead(body: PushLeadAction) -> dict[str, str]:
        """Called back / Not a lead, tapped on the notification itself. Same device check as /push/decide."""
        if not (valid_push_endpoint(body.endpoint) and pusher.is_subscribed(body.endpoint)):
            raise HTTPException(401, "unknown device")
        set_lead_status(body.lead_id, body.action)
        return {"toast": "✅ Called back, noted" if body.action == "cb" else "🚫 Marked not a lead"}

    # ---------- the app itself ----------

    @router.get("/app", include_in_schema=False)
    def app_root() -> RedirectResponse:
        return RedirectResponse("/app/")

    @router.get("/app/", include_in_schema=False)
    def app_index() -> FileResponse:
        return FileResponse(STATIC / "index.html", headers={"Cache-Control": "no-cache"})

    @router.get("/app/sw.js", include_in_schema=False)
    def service_worker() -> FileResponse:
        # Served from /app/ (not /app/static/) so it may control the whole app.
        return FileResponse(STATIC / "sw.js", media_type="text/javascript", headers={"Cache-Control": "no-cache"})

    return router


def mount_static(app) -> None:
    app.mount("/app/static", StaticFiles(directory=STATIC), name="static")
