"""Storage. Everything a person owns carries their account_id."""

from datetime import UTC, datetime

from sqlalchemy import (
    JSON,
    Boolean,
    DateTime,
    Engine,
    ForeignKey,
    Integer,
    String,
    Text,
    UniqueConstraint,
    create_engine,
    inspect,
    text,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, sessionmaker

OPERATOR_ID = 1  # whoever runs the server; rows from the single-user version belong to them


def utcnow() -> datetime:
    return datetime.now(UTC)


def aware(dt: datetime) -> datetime:
    return dt if dt.tzinfo else dt.replace(tzinfo=UTC)  # SQLite drops the timezone


class Base(DeclarativeBase):
    pass


class Account(Base):
    """One person using Suno: who they are, their number, and how Suno answers for them."""

    __tablename__ = "accounts"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    name: Mapped[str] = mapped_column(String(64), default="")
    phone: Mapped[str] = mapped_column(String(32), default="")  # their own mobile, E.164
    kind: Mapped[str] = mapped_column(String(16), default="screener")  # screener | broker
    invited: Mapped[bool] = mapped_column(Boolean, default=False)  # may take a number from the operator's pool
    screening: Mapped[str] = mapped_column(String(8), default="on")
    quiet_hours: Mapped[str] = mapped_column(String(16), default="")
    questions: Mapped[list | None] = mapped_column(JSON, nullable=True)  # what to ask callers, besides the basics
    paused: Mapped[bool] = mapped_column(Boolean, default=False)  # the number is kept, but nobody answers it
    no_offer: Mapped[list | None] = mapped_column(JSON, nullable=True)  # callers Suno shouldn't suggest again

    bolna_key: Mapped[str] = mapped_column(Text, default="")  # encrypted; empty means the operator's account
    agent_id: Mapped[str] = mapped_column(String(64), default="")
    agent_stale: Mapped[bool] = mapped_column(Boolean, default=False)  # a change hasn't fully reached Bolna yet
    agent_rev: Mapped[int] = mapped_column(Integer, default=0)  # which version of our prompt the agent has
    number: Mapped[str] = mapped_column(String(32), default="")  # what missed calls are forwarded to
    number_id: Mapped[str | None] = mapped_column(String(64), unique=True, nullable=True)
    number_since: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    forwarded_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    check_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)  # a running check

    # Bolna proves who a call is for with these: one in the webhook and tool URLs, one on /lookup.
    hook_token: Mapped[str] = mapped_column(String(128), unique=True)
    lookup_token: Mapped[str] = mapped_column(String(128), unique=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class Device(Base):
    """A signed-in phone or browser. Only the token's hash is kept."""

    __tablename__ = "devices"

    token_hash: Mapped[str] = mapped_column(String(64), primary_key=True)
    account_id: Mapped[int] = mapped_column(ForeignKey("accounts.id"), index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class SignInCode(Base):
    """Signs one more phone in, once, within an hour."""

    __tablename__ = "signin_codes"

    code_hash: Mapped[str] = mapped_column(String(64), primary_key=True)
    account_id: Mapped[int] = mapped_column(ForeignKey("accounts.id"), index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class Invite(Base):
    """Lets one person use a number from the operator's Bolna account."""

    __tablename__ = "invites"

    code: Mapped[str] = mapped_column(String(32), primary_key=True)
    used_by: Mapped[int | None] = mapped_column(Integer, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class NumberHold(Base):
    """A pool number somebody gave back. Their SIM may still forward to it, so nobody else gets it for a while."""

    __tablename__ = "number_holds"

    number_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    account_id: Mapped[int] = mapped_column(Integer)
    released_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class Call(Base):
    __tablename__ = "calls"

    execution_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    account_id: Mapped[int] = mapped_column(Integer, default=OPERATOR_ID, index=True)
    status: Mapped[str] = mapped_column(String(32), default="")
    direction: Mapped[str] = mapped_column(String(16), default="")  # inbound | outbound (a test call)
    from_number: Mapped[str] = mapped_column(String(32), default="")
    caller_name: Mapped[str] = mapped_column(String(128), default="")
    caller_org: Mapped[str] = mapped_column(String(128), default="")
    bucket: Mapped[str] = mapped_column(String(32), default="")
    reason: Mapped[str] = mapped_column(Text, default="")
    details: Mapped[str] = mapped_column(Text, default="")  # what the caller answered, and when to call back
    unsure: Mapped[str] = mapped_column(Text, default="")  # what Suno may have misheard
    urgency: Mapped[str] = mapped_column(String(16), default="")
    callback_number: Mapped[str] = mapped_column(String(32), default="")
    caller_is_ai: Mapped[str] = mapped_column(String(16), default="")
    transferred: Mapped[bool] = mapped_column(Boolean, default=False)
    duration_s: Mapped[int] = mapped_column(Integer, default=0)
    transcript: Mapped[str] = mapped_column(Text, default="")
    recording_url: Mapped[str] = mapped_column(Text, default="")
    termination_reason: Mapped[str] = mapped_column(String(64), default="")
    is_check: Mapped[bool] = mapped_column(Boolean, default=False)  # Suno testing the forwarding, not a caller
    lead: Mapped[dict | None] = mapped_column(JSON, nullable=True)  # the broker's card, see app/leads.py
    handled: Mapped[str] = mapped_column(String(16), default="")  # "" | called_back | messaged | not_a_lead
    notified_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)


class WebhookEvent(Base):
    """Every (execution, status) pair we have seen. Bolna retries on non-2xx and sends one
    webhook per status change, so the same pair can arrive more than once."""

    __tablename__ = "webhook_events"
    __table_args__ = (UniqueConstraint("execution_id", "status", name="uq_execution_status"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    account_id: Mapped[int] = mapped_column(Integer, default=OPERATOR_ID, index=True)
    execution_id: Mapped[str] = mapped_column(String(64), index=True)
    status: Mapped[str] = mapped_column(String(32))
    payload: Mapped[dict] = mapped_column(JSON)
    received_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class Person(Base):
    """Someone Suno should recognise: a VIP, a contact or a blocked number."""

    __tablename__ = "people"

    account_id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=False)
    number: Mapped[str] = mapped_column(String(32), primary_key=True)  # normalized E.164
    name: Mapped[str] = mapped_column(String(128))
    kind: Mapped[str] = mapped_column(String(16), default="contact")  # vip | contact | blocked


class Screen(Base):
    """A live call waiting for the owner's decision (put through, message, decline)."""

    __tablename__ = "screens_v2"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    account_id: Mapped[int] = mapped_column(Integer, default=OPERATOR_ID, index=True)
    call_key: Mapped[str] = mapped_column(String(128), unique=True, index=True)  # account, then call_sid or a fallback
    caller_number: Mapped[str] = mapped_column(String(32), default="")
    known_as: Mapped[str] = mapped_column(String(128), default="")
    vip: Mapped[bool] = mapped_column(Boolean, default=False)
    who: Mapped[str] = mapped_column(String(256), default="")
    about: Mapped[str] = mapped_column(Text, default="")
    decision: Mapped[str] = mapped_column(String(16), default="")  # put_through | message | decline | timeout
    asked_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class Message(Base):
    """One line of the chat with Suno. The calls themselves are in Call; the app puts the two together."""

    __tablename__ = "messages"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    account_id: Mapped[int] = mapped_column(Integer, index=True)
    role: Mapped[str] = mapped_column(String(8))  # you | suno
    text: Mapped[str] = mapped_column(Text)
    undo: Mapped[dict | None] = mapped_column(JSON, nullable=True)  # how to take back what this message did
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class PushSub(Base):
    """A phone that turned on alerts (a Web Push subscription)."""

    __tablename__ = "push_subs"

    endpoint: Mapped[str] = mapped_column(String(1024), primary_key=True)
    account_id: Mapped[int] = mapped_column(Integer, default=OPERATOR_ID, index=True)
    p256dh: Mapped[str] = mapped_column(String(256))
    auth: Mapped[str] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class KV(Base):
    """Server-wide values, e.g. the push key."""

    __tablename__ = "kv"

    key: Mapped[str] = mapped_column(String(64), primary_key=True)
    value: Mapped[str] = mapped_column(Text, default="")


def _add_missing_columns(engine: Engine) -> None:
    """Bring a database from an older version up to date. Only ever adds columns, never changes or drops."""
    for table in Base.metadata.sorted_tables:
        have = {c["name"] for c in inspect(engine).get_columns(table.name)}
        for col in table.columns:
            if col.name in have:
                continue
            ddl = f"ALTER TABLE {table.name} ADD COLUMN {col.name} {col.type.compile(engine.dialect)}"
            default = col.default.arg if col.default is not None and col.default.is_scalar else None
            if default is not None:
                literal = f"'{default}'" if isinstance(default, str) else str(default)
                ddl += f" DEFAULT {literal}"
            with engine.begin() as c:
                c.execute(text(ddl))
        for index in table.indexes:
            index.create(engine, checkfirst=True)


def with_driver(database_url: str) -> str:
    """Neon, Supabase and Render hand out postgres:// or postgresql://. Name the driver we install,
    because SQLAlchemy's default one changed between 2.0 and 2.1."""
    scheme, sep, rest = database_url.partition("://")
    return f"postgresql+psycopg://{rest}" if sep and scheme in ("postgres", "postgresql") else database_url


def make_sessionmaker(database_url: str) -> sessionmaker:
    database_url = with_driver(database_url)
    kwargs = {}
    if database_url.startswith("sqlite"):
        kwargs["connect_args"] = {"check_same_thread": False}
    engine = create_engine(database_url, **kwargs)
    Base.metadata.create_all(engine)
    _add_missing_columns(engine)
    return sessionmaker(engine, expire_on_commit=False)
