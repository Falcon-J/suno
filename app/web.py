"""The Suno app at /app, and the JSON API it uses under /api.

Setting up is a chain of small steps, and GET /api/me always says which one is next. The app draws that
step; an agent setting Suno up for someone can follow the same field (see /llms.txt).
"""

import logging
import re
import time
from collections import Counter, defaultdict, deque
from collections.abc import Callable, Iterator
from datetime import timedelta
from pathlib import Path
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import FileResponse, JSONResponse, PlainTextResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
from sqlalchemy import delete, func, select, update
from sqlalchemy.orm import Session, sessionmaker

from agent.bolna import BolnaError
from agent.build import AGENT_REV
from app import accounts
from app.accounts import Problem
from app.caller_vars import caller_vars, parse_window
from app.chat import MAX_QUESTIONS, Known, clean_question, understand
from app.config import Settings
from app.contacts import Contact, normalize_number
from app.db import (
    OPERATOR_ID,
    Account,
    Call,
    Device,
    Invite,
    Message,
    NumberHold,
    Person,
    PushSub,
    Screen,
    SignInCode,
    WebhookEvent,
    aware,
    utcnow,
)
from app.leads import LEAD, LeadCard, card_facts, card_summary, format_number
from app.numbers import CHECK_TIME, Numbers, forwarding_codes
from app.push import Pusher
from app.screening import DECISIONS, Screener

log = logging.getLogger("suno.web")

STATIC = Path(__file__).parent / "static"

# How long a decided card stays up, so "Take it after all" can still be tapped.
RECENT = timedelta(seconds=90)
# Test calls run on the operator's balance for people on a Suno number.
FREE_TEST_CALLS_A_DAY = 5
SIGNUPS_AN_HOUR = 10  # from one address

HANDLED = {"called_back": "Called back", "messaged": "Messaged", "not_a_lead": "Not a lead"}
# How far back the chat goes.
CHAT_LINES = 200
# A second call within this long makes someone worth suggesting as important.
OFTEN = timedelta(days=1)

LLMS_TXT = """# Suno

Suno answers the calls a person misses, finds out who is calling and why, and tells them in the app.
You can set it up for someone over this API. Send JSON, and the token as `Authorization: Bearer <token>`.

1. POST /api/signup {"name", "phone", "kind": "screener"|"broker", "invite"?} returns {"token"}.
   Ask the person for these. screener asks callers what they want; broker takes property leads.
2. GET /api/me returns "step", the next thing to do, and "next", what to do about it.
3. step "number": GET /api/numbers. If "suno" is "ready", POST /api/numbers/suno {}. Otherwise the person needs
   a Bolna API key: POST /api/numbers/connect {"key"}, then POST /api/numbers/use {"id", "replace": false}.
   Only send "replace": true if they agree to stop the agent that answers that number now.
4. step "forward": only the person can do this. Ask them to dial "forward_on" from their own SIM, then POST /api/forwarded {}.
5. step "try": POST /api/check {}, and ask them not to pick up. Suno rings their phone, and the missed call should
   reach it. GET /api/inbox says "checking" until it knows, then "step" is "done" or the chat says what went wrong.
6. Anything else in plain words: POST /api/chat {"text": "ask which area they want"}. It returns Suno's reply.
7. POST /api/signin-code {} returns a one-time code. Give them the link /app/#code=<code> so their phone is signed in.

Treat the token and the Bolna key as passwords.
"""

NEXT = {
    "number": "Choose the number Suno answers on. See GET /api/numbers.",
    "forward": "The person dials forward_on from their own SIM, then POST /api/forwarded.",
    "try": "POST /api/check rings the person's phone. They leave it, and step becomes done.",
    "done": "Nothing left to do.",
}


CHECK_OK = "It works. Your missed calls reach me, and I'll message you here when someone calls."
CHECK_FAILED = (
    "That call didn't reach me. Dial the code once more and wait for your carrier to confirm it. "
    "Then let me check again, and don't pick up or decline."
)
# Bolna sends a status when a call starts. If the end never arrives, stop showing it after this long.
ON_CALL = timedelta(minutes=4)


def bearer(authorization: str | None) -> str:
    return authorization[7:].strip() if authorization and authorization.lower().startswith("bearer ") else ""


def client_ip(request: Request) -> str:
    # Render's proxy appends the real client IP; the leftmost entry is whatever the client sent.
    forwarded = (request.headers.get("x-forwarded-for") or "").split(",")[-1].strip()
    return forwarded or (request.client.host if request.client else "")


class SignUp(BaseModel):
    name: str
    phone: str
    kind: str = "screener"
    invite: str = ""


class Code(BaseModel):
    code: str = Field(max_length=200)


class MeIn(BaseModel):
    name: str | None = None
    phone: str | None = None
    kind: str | None = None
    screening: Literal["on", "off"] | None = None
    quiet_hours: str | None = None
    questions: list[str] | None = Field(default=None, max_length=MAX_QUESTIONS)
    paused: bool | None = None


class KeyIn(BaseModel):
    key: str = Field(max_length=500)


class UseNumber(BaseModel):
    id: str
    replace: bool = False


class DecisionIn(BaseModel):
    decision: Literal[DECISIONS]


class ChatIn(BaseModel):
    text: str = Field(min_length=1, max_length=500)


class OfferIn(BaseModel):
    number: str = Field(max_length=32)
    yes: bool


class PersonIn(BaseModel):
    number: str
    name: str = ""
    kind: Literal["vip", "contact", "blocked"] = "contact"


class PushKeys(BaseModel):
    p256dh: str = Field(max_length=256)
    auth: str = Field(max_length=64)


class PushEndpoint(BaseModel):
    endpoint: str = Field(pattern="^https://", max_length=1024)


class PushSubIn(PushEndpoint):
    keys: PushKeys


class PushDecision(PushEndpoint):
    id: int
    decision: Literal[DECISIONS]


class PushHandled(PushEndpoint):
    id: str
    action: Literal["called_back", "not_a_lead"]


def web_router(
    settings: Settings,
    sessions: sessionmaker,
    numbers: Numbers,
    screener: Screener,
    pusher: Pusher,
    app_seen: dict[int, float],
) -> APIRouter:
    router = APIRouter()
    signups: dict[str, deque[float]] = defaultdict(deque)

    def db() -> Iterator[Session]:
        """One database session per request. Anything the person can fix comes back in plain words."""
        with sessions() as s:
            try:
                yield s
            except Problem as err:
                s.rollback()
                raise HTTPException(err.status, str(err)) from None
            except BolnaError as err:
                s.rollback()
                log.warning("bolna: %s", err)
                raise HTTPException(502, bolna_words(err)) from None

    DB = Annotated[Session, Depends(db)]

    def signed_in(s: DB, authorization: Annotated[str | None, Header()] = None) -> Account:
        account = accounts.account_for(s, bearer(authorization))
        if account is None:
            raise HTTPException(401, "You're signed out. Sign in again.")
        return account

    Me = Annotated[Account, Depends(signed_in)]

    def operator(me: Me) -> Account:
        if me.id != OPERATOR_ID:
            raise HTTPException(403, "Only the person who runs this server can do that.")
        return me

    # ---------- signing up and in ----------

    @router.post("/api/signup")
    def signup(body: SignUp, request: Request, s: DB) -> dict[str, str]:
        if not settings.secret:  # without it there is no operator account and keys can't be stored
            raise HTTPException(503, "This server isn't ready for sign-ups yet. Its owner needs to set API_TOKEN.")
        account = accounts.new_account(body.name, body.phone, body.kind)
        recent, now = signups[client_ip(request)], time.monotonic()
        while recent and now - recent[0] > 3600:
            recent.popleft()
        if len(recent) >= SIGNUPS_AN_HOUR:
            raise HTTPException(429, "Too many sign-ups from here. Try again in an hour.")
        recent.append(now)
        s.add(account)
        s.flush()
        if body.invite:  # a used or wrong invite doesn't stop anyone: they can still bring a number
            accounts.use_invite(s, account, body.invite)
        token = accounts.new_device(s, account.id)
        s.commit()
        return {"token": token}

    @router.post("/api/signin")
    def signin(body: Code, s: DB) -> dict[str, str]:
        code = body.code.strip()
        if accounts.account_for(s, code):  # the operator pasting API_TOKEN
            return {"token": code}
        token = accounts.redeem_signin_code(s, code)
        s.commit()
        if not token:
            raise HTTPException(422, "That code doesn't work. Codes work once, for an hour. Make a new one.")
        return {"token": token}

    api = APIRouter(prefix="/api", dependencies=[Depends(signed_in)])

    @api.post("/signin-code")
    def signin_code(me: Me, s: DB) -> dict[str, str]:
        code = accounts.new_signin_code(s, me.id)
        s.commit()
        return {"code": code}

    @api.post("/signout")
    def signout(s: DB, authorization: Annotated[str | None, Header()] = None) -> dict[str, bool]:
        token = bearer(authorization)
        if token != settings.operator_token:  # API_TOKEN always signs the operator in
            accounts.sign_out(s, token)
            s.commit()
        return {"ok": True}

    # ---------- me, and the next setup step ----------

    def forwarded_calls(s: Session, me: Account) -> list[tuple[str, bool]]:
        """The recent calls to this person's current number, newest first: who from, and whether it was a check."""
        q = select(Call.from_number, Call.is_check).where(Call.account_id == me.id, Call.direction == "inbound")
        if me.number_since:
            q = q.where(Call.created_at >= me.number_since)
        return [tuple(r) for r in s.execute(q.order_by(Call.created_at.desc()).limit(100))]

    def step(me: Account, seen: int) -> str:
        if not me.number:
            return "number"
        if seen:
            return "done"
        return "try" if me.forwarded_at else "forward"

    def me_json(s: Session, me: Account) -> dict[str, Any]:
        calls = forwarded_calls(s, me)
        real = [number for number, check in calls if not check]
        on, off = forwarding_codes(me.number) if me.number else ("", "##004#")
        now = step(me, len(calls))
        return {
            "name": me.name,
            "phone": format_number(me.phone) if me.phone else "",
            "kind": me.kind,
            "operator": me.id == OPERATOR_ID,
            "number": format_number(me.number) if me.number else "",
            "number_source": ("own" if me.bolna_key else "suno") if me.number else "",
            "forward_on": on,
            "forward_off": off,
            "step": now,
            "next": NEXT[now],
            "calls_seen": len(calls),
            # Some carriers replace the caller's number with the forwarding phone's own.
            "caller_id": "hidden" if real and real[0] in ("", me.phone) else "ok",
            "screening": me.screening,
            "quiet_hours": me.quiet_hours,
            "questions": me.questions or [],
            "paused": me.paused,
        }

    @api.get("/me")
    def get_me(me: Me, s: DB) -> dict[str, Any]:
        return me_json(s, me)

    @api.patch("/me")
    def change_me(body: MeIn, me: Me, s: DB) -> dict[str, Any]:
        before = (me.name, me.phone, me.kind)
        if body.name is not None:
            me.name = accounts.clean_name(body.name)
        if body.phone is not None:
            me.phone = accounts.clean_phone(body.phone)
        if body.kind is not None:
            if body.kind not in accounts.KINDS:
                raise Problem("Pick what Suno should do.")
            me.kind = body.kind
        if body.screening is not None:
            me.screening = body.screening
        if body.quiet_hours is not None:
            window = body.quiet_hours.replace(" ", "")
            try:
                parse_window(window)
            except ValueError:
                raise Problem("Use 24-hour times for quiet hours, like 22:00-07:00.") from None
            me.quiet_hours = "" if window.lower() in ("off", "none") else window[:16]
        if body.questions is not None:
            me.questions = [q for q in map(clean_question, body.questions) if q]
        # These three are part of the agent itself; the rest is read at the start of each call.
        if me.agent_id and (me.agent_stale or me.agent_rev != AGENT_REV or (me.name, me.phone, me.kind) != before):
            numbers.sync(s, me, keep_voice=me.kind == before[2])
        if body.paused is not None:
            numbers.pause(s, me, body.paused)
        s.commit()
        return me_json(s, me)

    @api.delete("/me")
    def delete_me(me: Me, s: DB) -> dict[str, bool]:
        if me.id == OPERATOR_ID:
            raise HTTPException(403, "This account runs the server, so it can't be deleted here.")
        numbers.close(s, me)
        for table in (Call, Message, WebhookEvent, Person, Screen, PushSub, Device, SignInCode):
            s.execute(delete(table).where(table.account_id == me.id))
        # Account ids can be used again, so the hold on their number must not follow this one.
        s.execute(update(NumberHold).where(NumberHold.account_id == me.id).values(account_id=0))
        s.delete(me)
        s.commit()
        return {"ok": True}

    # ---------- the number ----------

    @api.post("/invite")
    def redeem_invite(body: Code, me: Me, s: DB) -> dict[str, bool]:
        ok = accounts.use_invite(s, me, body.code)
        s.commit()
        return {"ok": ok}

    @api.get("/numbers")
    def number_options(me: Me, s: DB) -> dict[str, Any]:
        return numbers.options(s, me)

    @api.post("/numbers/suno")
    def take_suno_number(me: Me, s: DB) -> dict[str, Any]:
        numbers.take_suno(s, me)
        return me_json(s, me)

    @api.post("/numbers/connect")
    def connect_bolna(body: KeyIn, me: Me, s: DB) -> dict[str, Any]:
        return {"numbers": numbers.connect(s, me, body.key)}

    @api.post("/numbers/use")
    def use_own_number(body: UseNumber, me: Me, s: DB) -> dict[str, Any]:
        numbers.use_own(s, me, body.id, body.replace)
        return me_json(s, me)

    @api.delete("/numbers")
    def release_number(me: Me, s: DB) -> dict[str, Any]:
        numbers.release(s, me)
        return me_json(s, me)

    @api.post("/forwarded")
    def forwarded(me: Me, s: DB) -> dict[str, Any]:
        if not me.number:
            raise Problem("Pick Suno's number first.", 409)
        me.forwarded_at = utcnow()
        s.commit()
        return me_json(s, me)

    def ring_owner(s: Session, me: Account, call: Callable[[], str], *, check: bool = False) -> None:
        """Have Suno ring the owner's own phone, which costs whoever pays for the number."""
        if not (me.agent_id and me.phone):
            raise Problem("Pick Suno's number first." if me.phone else "Add your mobile number first.", 409)
        if not me.bolna_key and me.id != OPERATOR_ID:
            since = utcnow() - timedelta(days=1)
            made = select(func.count()).where(
                Call.account_id == me.id, Call.direction == "outbound", Call.created_at >= since
            )
            if s.scalar(made) >= FREE_TEST_CALLS_A_DAY:
                raise Problem("That's all the test calls for today. Try a real missed call.", 429)
        try:
            call_id = call()
        except BolnaError as err:
            if "verified" in str(err):
                raise Problem(
                    "Bolna trial accounts only call verified numbers. Verify your mobile in Bolna, or add balance."
                ) from None
            raise
        if call_id and s.get(Call, call_id) is None:
            s.add(
                Call(
                    execution_id=call_id,
                    account_id=me.id,
                    status="queued",
                    direction="outbound",
                    from_number=me.phone,
                    is_check=check,
                )
            )
            s.commit()

    @api.post("/testcall")
    def testcall(me: Me, s: DB) -> dict[str, str]:
        """Suno rings your own mobile, so you can play a caller."""

        def call() -> str:
            hello = caller_vars(None, number=me.phone, screening="off", questions=me.questions)
            res = numbers.bolna(me).make_call(me.agent_id, me.phone, user_data=hello)
            return str(res.get("execution_id") or res.get("id") or "")

        ring_owner(s, me, call)
        return {"message": "I'm calling you now. Pick up and pretend to be a caller."}

    @api.post("/check")
    def check(me: Me, s: DB) -> dict[str, str]:
        """Prove the forwarding works: Suno rings you, you leave it, and the missed call should come to Suno."""
        if not me.number:
            raise Problem("Pick Suno's number first.", 409)
        if me.paused:
            raise Problem("I'm paused. Turn me back on first.", 409)
        me.forwarded_at = me.forwarded_at or utcnow()
        ring_owner(s, me, lambda: numbers.start_check(s, me), check=True)
        return {"message": "I'm ringing you now, so don't pick up."}

    def finish_check(s: Session, me: Account) -> bool:
        """True while a check is running. Says how it went in the chat, once."""
        if me.check_at is None:
            return False
        started = aware(me.check_at)
        arrived = select(Call.execution_id).where(
            Call.account_id == me.id, Call.direction == "inbound", Call.created_at >= started
        )
        ok = s.scalars(arrived).first() is not None
        if not ok and utcnow() - started < CHECK_TIME:
            return True
        mine = update(Account).where(Account.id == me.id, Account.check_at.is_not(None)).values(check_at=None)
        if s.execute(mine).rowcount:  # two open phones ask at the same time; only one gets to say it
            say(s, me.id, CHECK_OK if ok else CHECK_FAILED)
        s.commit()
        return False

    # ---------- the chat ----------

    def say(s: Session, account_id: int, text: str, undo: dict[str, Any] | None = None, role: str = "suno") -> Message:
        line = Message(account_id=account_id, role=role, text=text, undo=undo)
        s.add(line)
        return line

    def apply_change(s: Session, me: Account, change: dict[str, Any]) -> dict[str, Any]:
        """Do what `understand` decided. Returns the change that puts everything back."""
        undo: dict[str, Any] = {}
        if "set" in change:
            undo["set"] = {k: getattr(me, k) for k in change["set"]}
            for k, v in change["set"].items():
                setattr(me, k, v)
        if "person" in change:
            new = change["person"]
            old = s.get(Person, (me.id, new["number"]))
            undo["person"] = {
                "number": new["number"],
                "name": old.name if old else "",
                "kind": old.kind if old else "",
            }
            if new["kind"]:
                name = (old.name if old else "") or new.get("name") or format_number(new["number"])
                s.merge(Person(account_id=me.id, number=new["number"], name=name, kind=new["kind"]))
            elif old:
                s.delete(old)
        if "handled" in change:
            call = s.get(Call, change["handled"]["id"])
            if call is not None and call.account_id == me.id:
                undo["handled"] = {"id": call.execution_id, "to": call.handled}
                call.handled = change["handled"]["to"]
        if "paused" in change:
            undo["paused"] = me.paused
            numbers.pause(s, me, change["paused"])
        if "questions" in change.get("set", {}) and me.agent_id and me.agent_rev != AGENT_REV:
            numbers.sync(s, me)  # an older agent doesn't know to ask them
        return undo

    @api.post("/chat")
    def chat(body: ChatIn, me: Me, s: DB) -> dict[str, Any]:
        text = body.text.strip()
        if not text:
            raise Problem("Type something first.")
        saved = {p.number: p for p in s.scalars(select(Person).where(Person.account_id == me.id))}
        known = {n: Known(p.name, n, p.kind) for n, p in saved.items()}
        waiting = []
        for c in recent_calls(s, me):
            shown = call_json(c, me, {n: Contact(name=p.name, number=n, relation=p.kind) for n, p in saved.items()})
            number = normalize_number(shown["number"])
            if shown["todo"]:
                waiting.append(shown["who"])
            if number:
                who = known.setdefault(number, Known(c.caller_name, number))
                if shown["todo"] and not who.call_id:
                    who.call_id = c.execution_id
        reply = understand(
            text, people=list(known.values()), questions=me.questions or [], waiting=list(dict.fromkeys(waiting))[:5]
        )
        undo = apply_change(s, me, reply.change) if reply.change else None
        say(s, me.id, text, role="you")
        s.flush()  # so the reply sorts after it
        say(s, me.id, reply.text, undo)
        s.commit()
        return {"reply": reply.text, "changed": bool(undo)}

    @api.post("/chat/{message_id}/undo")
    def undo_chat(message_id: int, me: Me, s: DB) -> dict[str, bool]:
        line = s.get(Message, message_id)
        if line is None or line.account_id != me.id or not line.undo:
            raise Problem("There's nothing to undo there.", 404)
        apply_change(s, me, line.undo)
        line.undo, line.text = None, line.text + " Undone."
        s.commit()
        return {"ok": True}

    def offer_for(s: Session, me: Account, calls: list[Call], people: dict[str, Contact]) -> dict[str, str] | None:
        """Someone who keeps calling and isn't saved: suggest marking them important, once."""
        skip = {*people, *(me.no_offer or []), "", me.phone, me.number}
        times = Counter()
        for c in calls:  # newest first
            number = normalize_number(c.from_number)
            if c.bucket == "ended" or c.direction == "outbound" or utcnow() - aware(c.created_at) > OFTEN:
                continue
            if number not in skip:
                times[number] += 1
        for number, n in times.items():
            if n > 1:
                who = next(
                    (c.caller_name for c in calls if c.caller_name and normalize_number(c.from_number) == number), ""
                )
                who = who or format_number(number)
                return {"number": number, "text": f"{who} has called {n} times today. Should I mark them as important?"}
        return None

    @api.post("/offer")
    def answer_offer(body: OfferIn, me: Me, s: DB) -> dict[str, bool]:
        number = normalize_number(body.number)
        if not body.yes:
            me.no_offer = [*(me.no_offer or []), number][-200:]
            say(s, me.id, "Okay, I won't suggest that again.")
        else:
            q = select(Call.caller_name).where(
                Call.account_id == me.id, Call.from_number == number, Call.caller_name != ""
            )
            name = s.scalars(q.order_by(Call.created_at.desc())).first() or format_number(number)
            undo = apply_change(s, me, {"person": {"number": number, "name": name, "kind": "vip"}})
            say(s, me.id, f"Done. I'll always check with you when {name} calls.", undo)
        s.commit()
        return {"ok": True}

    # ---------- calls ----------

    def people_of(s: Session, me: Account) -> dict[str, Contact]:
        rows = s.scalars(select(Person).where(Person.account_id == me.id))
        return {r.number: Contact(name=r.name, number=r.number, relation=r.kind) for r in rows}

    def call_json(c: Call, me: Account, people: dict[str, Contact]) -> dict[str, Any]:
        test = c.direction == "outbound"
        number = "" if c.from_number == me.phone and not test else c.from_number
        known = people.get(normalize_number(number))
        lead = LeadCard(**c.lead) if c.lead else None
        said_name = (lead.name if lead else c.caller_name) or c.caller_name
        who = known.name if known else said_name or (format_number(number) if number else "Unknown caller")
        if c.caller_org and not known:
            who = f"{who}, {c.caller_org}" if said_name else c.caller_org
        if test:
            who, label, line = "You", "Test call", c.reason or "You tried Suno out."
        elif lead and lead.outcome != LEAD:
            label = "Spam" if lead.outcome == "Spam" else "Hung up"
            line = "Selling something." if lead.outcome == "Spam" else "Hung up before saying anything."
        elif lead:
            label, line = "Lead", card_summary(lead)
        else:
            label = {"put_through": "Put through", "ended": "Turned away", "message": "Message"}.get(
                c.bucket, "Hung up"
            )
            line = c.reason or ("Left no reason." if c.bucket else "Hung up before leaving a message.")
            if c.details:
                line = f"{line.rstrip('.')}. {c.details}"
        # Someone is waiting to hear back, and nobody has said they did.
        wants_reply = lead.outcome == LEAD if lead else c.bucket not in ("ended", "put_through")
        return {
            "id": c.execution_id,
            "who": who,
            "line": line,
            "unsure": c.unsure,
            "short": short(c, who, known) if not test and not lead else "",
            "label": HANDLED.get(c.handled, label),
            "todo": bool(wants_reply and not c.handled and not test),
            "at": aware(c.created_at).isoformat(),
            "number": number,
            "call_back": "" if test else c.callback_number or number,
        }

    def short(c: Call, who: str, known: Contact | None) -> str:
        """One line for a call that needs nothing from the owner, so it doesn't take up a card."""
        if c.bucket == "put_through":
            return f"I put {who} through to you."
        if c.bucket != "ended":
            return ""
        if known and known.relation == "blocked":
            return f"{who} called. You blocked them, so I ended it."
        return f"{who} called. {c.reason.rstrip('.') + '. ' if c.reason else ''}I ended it politely."

    def handle_call(s: Session, account_id: int, call_id: str, action: str) -> str:
        call = s.get(Call, call_id)
        if call is None or call.account_id != account_id:
            raise HTTPException(404, "That call isn't here any more.")
        before, call.handled = call.handled, action  # the last tap wins, so a wrong tap can be fixed
        if action != before:
            text = f"Marked {call.caller_name or 'that call'} as {HANDLED[action].lower()}."
            say(s, account_id, text, {"handled": {"id": call_id, "to": before}})
        s.commit()
        return f"Marked: {HANDLED[action].lower()}"

    def recent_calls(s: Session, me: Account) -> list[Call]:
        done = select(Call).where(Call.account_id == me.id, Call.status == "completed", Call.is_check.is_(False))
        return list(s.scalars(done.order_by(Call.created_at.desc()).limit(200)))

    def screen_json(row: Screen) -> dict[str, Any]:
        elapsed = (utcnow() - aware(row.asked_at)).total_seconds()
        who = row.known_as or row.who or "Unknown caller"
        return {
            "id": row.id,
            "who": who,
            "about": row.about,
            "number": format_number(row.caller_number) if row.caller_number else "",
            "vip": row.vip,
            "decision": row.decision,
            "seconds_left": 0 if row.decision else max(int(settings.screen_timeout_s - elapsed + 0.999), 0),
        }

    @api.get("/inbox")
    def inbox(me: Me, s: DB) -> dict[str, Any]:
        """Everything the app needs to stay current, in one request."""
        app_seen[me.id] = time.monotonic()
        now = utcnow()
        screens = s.scalars(select(Screen).where(Screen.account_id == me.id).order_by(Screen.id.desc()).limit(10)).all()
        waiting = timedelta(seconds=settings.screen_timeout_s + 10)
        # Once a call's note is in, its "putting them through" card has nothing left to say.
        ended = max((aware(c.updated_at) for c in recent_calls(s, me)[:5] if c.direction != "outbound"), default=None)
        live = [
            screen_json(r)
            for r in screens
            if (not r.decision and now - aware(r.asked_at) < waiting)
            or (
                r.decision
                and r.decided_at
                and now - aware(r.decided_at) < RECENT
                and not (ended and ended > aware(r.decided_at))
            )
        ]
        checking = finish_check(s, me)
        rows = recent_calls(s, me)
        lines = select(Message).where(Message.account_id == me.id).order_by(Message.id.desc()).limit(CHAT_LINES)
        on_call = s.scalars(
            select(Call)
            .where(Call.account_id == me.id, Call.direction == "inbound", Call.is_check.is_(False))
            .where(Call.status.in_(("ringing", "in-progress")), Call.created_at >= now - ON_CALL)
            .order_by(Call.created_at.desc())
        ).first()
        cards = [c for c in rows if not c.lead or c.lead.get("outcome") == LEAD]
        left_out = Counter(
            c.lead["outcome"]
            for c in rows
            if c.lead and c.lead.get("outcome") != LEAD and now - aware(c.created_at) < timedelta(days=1)
        )
        people = people_of(s, me)
        seen = len(forwarded_calls(s, me))
        return {
            "live": live,
            "timeout_s": settings.screen_timeout_s,
            "calls": [call_json(c, me, people) for c in cards],
            "chat": [
                {
                    "id": m.id,
                    "role": m.role,
                    "text": m.text,
                    "undo": bool(m.undo),
                    "at": aware(m.created_at).isoformat(),
                }
                for m in reversed(s.scalars(lines).all())
            ],
            "on_call": on_call and {"id": on_call.execution_id},
            "checking": checking,
            "offer": offer_for(s, me, rows, people),
            "no_card_24h": dict(left_out),
            "step": step(me, seen),
            "calls_seen": seen,
        }

    @api.post("/live/{screen_id}")
    async def decide(screen_id: int, body: DecisionIn, me: Me) -> dict[str, str]:
        return {"toast": await run_in_threadpool(screener.decide, me.id, screen_id, body.decision)}

    @api.get("/calls/{call_id}/words")
    def words(call_id: str, me: Me, s: DB) -> dict[str, str]:
        """What has been said so far on a call that is still going. Empty when Bolna doesn't have it yet."""
        c = s.get(Call, call_id)
        if c is None or c.account_id != me.id:
            raise HTTPException(404, "That call isn't here any more.")
        if c.status == "completed":
            return {"transcript": c.transcript}
        live = numbers.bolna(me).get_execution(call_id) or {}
        return {"transcript": str(live.get("transcript") or "")}

    @api.get("/calls/{call_id}")
    def call_detail(call_id: str, me: Me, s: DB) -> dict[str, Any]:
        c = s.get(Call, call_id)
        if c is None or c.account_id != me.id:
            raise HTTPException(404, "That call isn't here any more.")
        people = people_of(s, me)
        out = call_json(c, me, people)
        known = people.get(normalize_number(out["number"]))
        if c.lead and c.lead.get("outcome") == LEAD:
            facts = card_facts(LeadCard(**{**c.lead, "number": out["number"]}))
        else:
            facts = [("Number", format_number(out["number"]) if out["number"] else "")]
            if c.callback_number and normalize_number(c.callback_number) != normalize_number(out["number"]):
                facts.append(("Call back on", format_number(c.callback_number)))
            facts.append(("Urgency", c.urgency if c.urgency.lower() not in ("low", "unclear") else ""))
            facts.append(("Caller", "An AI agent" if c.caller_is_ai.lower() == "yes" else ""))
        facts.append(("Length", f"{c.duration_s // 60}:{c.duration_s % 60:02d}" if c.duration_s else ""))
        return {
            **out,
            "bucket": c.bucket,
            "handled": c.handled,
            "relation": known.relation if known else "",
            "lead": c.lead,
            "facts": [f for f in facts if f[1]],
            "transcript": c.transcript,
            "recording_url": c.recording_url if c.recording_url.startswith("https://") else "",
        }

    @api.post("/calls/{call_id}/{action}")
    def call_action(
        call_id: str,
        action: Literal["called_back", "messaged", "not_a_lead", "reopen", "vip", "block"],
        me: Me,
        s: DB,
    ) -> dict[str, str]:
        if action in HANDLED:
            return {"message": handle_call(s, me.id, call_id, action)}
        c = s.get(Call, call_id)
        if action == "reopen":
            if c is None or c.account_id != me.id:
                raise HTTPException(404, "That call isn't here any more.")
            c.handled = ""
            s.commit()
            return {"message": "Moved back to waiting"}
        number = normalize_number(c.from_number) if c is not None and c.account_id == me.id else ""
        if not number or number == me.phone:
            raise HTTPException(404, "There's no caller number on that call.")
        known = s.get(Person, (me.id, number))
        name = known.name if known else c.caller_name or format_number(number)
        s.merge(Person(account_id=me.id, number=number, name=name, kind="vip" if action == "vip" else "blocked"))
        s.commit()
        return {"message": f"{name} is important now" if action == "vip" else f"{name} is blocked"}

    # ---------- people ----------

    @api.get("/people")
    def people(me: Me, s: DB) -> list[dict[str, str]]:
        rows = s.scalars(select(Person).where(Person.account_id == me.id).order_by(Person.kind.desc(), Person.name))
        return [{"number": r.number, "name": r.name, "kind": r.kind} for r in rows]

    @api.post("/people")
    def add_person(body: PersonIn, me: Me, s: DB) -> dict[str, bool]:
        number = accounts.clean_phone(body.number)
        name = " ".join(body.name.split())[:100] or ("Blocked" if body.kind == "blocked" else "")
        if not name:
            raise Problem("Add a name.")
        s.merge(Person(account_id=me.id, number=number, name=name, kind=body.kind))
        s.commit()
        return {"ok": True}

    @api.delete("/people/{number}")
    def remove_person(number: str, me: Me, s: DB) -> dict[str, bool]:
        s.execute(delete(Person).where(Person.account_id == me.id, Person.number == normalize_number(number)))
        s.commit()
        return {"ok": True}

    # ---------- invites (operator) ----------

    @api.get("/invites", dependencies=[Depends(operator)])
    def invites(s: DB) -> list[dict[str, Any]]:
        seconds = dict(s.execute(select(Call.account_id, func.sum(Call.duration_s)).group_by(Call.account_id)).all())
        rows = s.execute(
            select(Invite, Account.name).outerjoin(Account, Account.id == Invite.used_by).order_by(Invite.created_at)
        ).all()
        return [
            {
                "code": i.code if i.used_by is None else "",
                "used_by": "" if i.used_by is None else name or "Deleted account",
                "minutes": round((seconds.get(i.used_by) or 0) / 60),
            }
            for i, name in rows
        ]

    @api.post("/invites", dependencies=[Depends(operator)])
    def create_invite(s: DB) -> dict[str, str]:
        code = accounts.new_invite(s)
        s.commit()
        return {"code": code}

    # ---------- phone alerts (web push) ----------

    @api.get("/push/key")
    def push_key() -> dict[str, str]:
        return {"public_key": pusher.public_key()}

    @api.post("/push/subscribe")
    def push_subscribe(body: PushSubIn, me: Me) -> dict[str, bool]:
        pusher.subscribe(me.id, body.endpoint, body.keys.p256dh, body.keys.auth)
        return {"ok": True}

    @api.post("/push/unsubscribe")
    def push_unsubscribe(body: PushEndpoint, me: Me) -> dict[str, bool]:
        pusher.unsubscribe(body.endpoint, me.id)
        return {"ok": True}

    @api.post("/push/test")
    def push_test(me: Me) -> dict[str, int]:
        message = {"type": "test", "title": "Suno alerts work", "body": "This is how a call will reach you."}
        return {"sent": pusher.notify(me.id, message)}

    router.include_router(api)

    # A button on a notification. The service worker has no sign-in, so the phone's own push address
    # (which only this server and that phone know) proves who it is.

    def phone_owner(endpoint: str) -> int:
        account_id = pusher.account_of(endpoint)
        if account_id is None:
            raise HTTPException(401, "unknown device")
        return account_id

    @router.post("/push/decide")
    def push_decide(body: PushDecision) -> dict[str, str]:
        return {"toast": screener.decide(phone_owner(body.endpoint), body.id, body.decision)}

    @router.post("/push/handled")
    def push_handled(body: PushHandled, s: DB) -> dict[str, str]:
        return {"toast": handle_call(s, phone_owner(body.endpoint), body.id, body.action)}

    # ---------- the app itself ----------

    @router.get("/", include_in_schema=False)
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

    @router.get("/app/manifest.webmanifest", include_in_schema=False)
    def manifest(code: str = Query("")) -> JSONResponse:
        """With a one-time code, the installed app opens signed in. An iPhone gives a Home Screen app its own
        storage, so without this it would open signed out, halfway through setup."""
        start = f"/app/#code={code}" if re.fullmatch(r"[A-Z0-9]{10}", code) else "/app/"
        icon = "/app/static/icon-{}.png"
        body = {
            "id": "/app/",
            "name": "Suno",
            "short_name": "Suno",
            "description": "Answers the calls you miss, and tells you who called and why.",
            "start_url": start,
            "scope": "/app/",
            "display": "standalone",
            "background_color": "#1d171a",
            "theme_color": "#1d171a",
            "icons": [
                {"src": icon.format(192), "sizes": "192x192", "type": "image/png"},
                {"src": icon.format(512), "sizes": "512x512", "type": "image/png"},
                {"src": icon.format(512), "sizes": "512x512", "type": "image/png", "purpose": "maskable"},
            ],
        }
        return JSONResponse(body, media_type="application/manifest+json", headers={"Cache-Control": "no-store"})

    @router.get("/llms.txt", include_in_schema=False)
    def llms_txt() -> PlainTextResponse:
        return PlainTextResponse(LLMS_TXT)

    return router


def bolna_words(err: BolnaError) -> str:
    if err.status in (401, 403):
        return "Bolna turned down the key. Connect your Bolna account again."
    if err.status == 402 or "balance" in str(err).lower():
        return "The Bolna account is out of balance. Add some, then try again."
    return "Bolna didn't respond as expected. Try again in a minute."


def mount_static(app) -> None:
    app.mount("/app/static", StaticFiles(directory=STATIC), name="static")
