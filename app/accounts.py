"""Accounts: signing up, signing in, and the operator's account that owns the number pool."""

import base64
import hashlib
import secrets
from datetime import timedelta

from cryptography.fernet import Fernet, InvalidToken
from sqlalchemy import delete, inspect, select, text, update
from sqlalchemy.orm import Session, sessionmaker

from app.config import Settings
from app.contacts import normalize_number
from app.db import KV, OPERATOR_ID, Account, Device, Invite, Person, SignInCode, utcnow

KINDS = ("screener", "broker")
CODE_LIFETIME = timedelta(hours=1)
ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"  # no 0/O or 1/I, so a code can be read out


class Problem(Exception):
    """Something the person can fix. The message is shown to them as it is."""

    def __init__(self, message: str, status: int = 422):
        super().__init__(message)
        self.status = status


def _hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def _code() -> str:
    return "".join(secrets.choice(ALPHABET) for _ in range(10))


class Vault:
    """Encrypts people's Bolna keys, so a copy of the database alone can't use them."""

    def __init__(self, secret: str):
        self._fernet = Fernet(base64.urlsafe_b64encode(hashlib.sha256(secret.encode()).digest())) if secret else None

    def lock(self, value: str) -> str:
        if self._fernet is None:
            raise Problem("This server can't store keys yet. Its owner needs to set API_TOKEN.", 503)
        return self._fernet.encrypt(value.encode()).decode()

    def unlock(self, value: str) -> str:
        try:
            return self._fernet.decrypt(value.encode()).decode() if self._fernet else ""
        except InvalidToken:  # the server's secret changed
            return ""


def clean_name(raw: str) -> str:
    """The name goes into the assistant's prompt, where {braces} mean a variable."""
    name = " ".join("".join(ch for ch in raw if ch.isprintable() and ch not in "{}<>").split())[:60]
    if not name:
        raise Problem("Add your name, so Suno knows who it's answering for.")
    return name


def clean_phone(raw: str) -> str:
    phone = normalize_number(raw)
    if not 9 <= len(phone) <= 16:
        raise Problem("That doesn't look like a phone number. Try all 10 digits.")
    return phone


def new_account(name: str, phone: str, kind: str) -> Account:
    if kind not in KINDS:
        raise Problem("Pick what Suno should do.")
    return Account(
        name=clean_name(name),
        phone=clean_phone(phone),
        kind=kind,
        hook_token=secrets.token_urlsafe(24),
        lookup_token=secrets.token_urlsafe(24),
    )


# ---------- signing in ----------


def new_device(s: Session, account_id: int) -> str:
    token = secrets.token_urlsafe(32)
    s.add(Device(token_hash=_hash(token), account_id=account_id))
    return token


def account_for(s: Session, token: str) -> Account | None:
    device = s.get(Device, _hash(token)) if token else None
    return s.get(Account, device.account_id) if device else None


def sign_out(s: Session, token: str) -> None:
    s.execute(delete(Device).where(Device.token_hash == _hash(token)))


def new_signin_code(s: Session, account_id: int) -> str:
    s.execute(delete(SignInCode).where(SignInCode.created_at < utcnow() - CODE_LIFETIME))
    code = _code()
    s.add(SignInCode(code_hash=_hash(code), account_id=account_id))
    return code


def redeem_signin_code(s: Session, code: str) -> str | None:
    """A device token for a valid code. Deleting the row is what makes it single use."""
    row = s.get(SignInCode, _hash(code.strip().upper()))
    if row is None:
        return None
    account_id = row.account_id
    fresh = s.execute(
        delete(SignInCode)
        .where(SignInCode.code_hash == row.code_hash)
        .where(SignInCode.created_at >= utcnow() - CODE_LIFETIME)
        .execution_options(synchronize_session=False)
    ).rowcount
    return new_device(s, account_id) if fresh else None


# ---------- invites ----------


def new_invite(s: Session) -> str:
    code = _code()
    s.add(Invite(code=code))
    return code


def use_invite(s: Session, account: Account, code: str) -> bool:
    if account.invited:
        return True
    used = s.execute(
        update(Invite).where(Invite.code == code.strip().upper(), Invite.used_by.is_(None)).values(used_by=account.id)
    ).rowcount
    account.invited = bool(used)
    return account.invited


# ---------- the operator ----------


def ensure_operator(settings: Settings, sessions: sessionmaker) -> None:
    """Account 1 belongs to whoever runs the server, and API_TOKEN signs in to it.

    On the first start after the single-user version, it takes over that setup: name, phone, agent,
    number, contacts and tokens, so the agent already on Bolna keeps working.
    """
    if not settings.operator_token:
        return
    with sessions() as s:
        if s.get(Account, OPERATOR_ID) is None:
            kv = {r.key: r.value for r in s.scalars(select(KV))}
            quiet = kv.get("quiet_hours", "")
            s.add(
                Account(
                    id=OPERATOR_ID,
                    name=settings.owner_name or "the owner",
                    phone=normalize_number(settings.owner_phone),
                    kind="broker" if settings.agent_mode.strip().lower() == "broker" else "screener",
                    invited=True,
                    screening="off" if kv.get("screening") == "off" else "on",
                    quiet_hours="" if quiet == "off" else quiet,
                    agent_id=settings.bolna_agent_id or kv.get("agent_id", ""),
                    number=normalize_number(kv.get("suno_number", "")),
                    hook_token=settings.webhook_token or secrets.token_urlsafe(24),
                    lookup_token=settings.lookup_token or secrets.token_urlsafe(24),
                )
            )
            s.flush()
            if s.get_bind().dialect.name == "postgresql":  # we chose the id, so move the counter past it
                s.execute(text("SELECT setval(pg_get_serial_sequence('accounts', 'id'), 1)"))
            if inspect(s.connection()).has_table("contacts"):
                for number, name, relation, vip in s.execute(text("SELECT number, name, relation, vip FROM contacts")):
                    kind = "blocked" if relation == "blocked" else ("vip" if vip else "contact")
                    s.merge(Person(account_id=OPERATOR_ID, number=number, name=name, kind=kind))
        s.merge(Device(token_hash=_hash(settings.operator_token), account_id=OPERATOR_ID))
        s.commit()
