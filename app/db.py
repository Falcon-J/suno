"""Storage: one row per call, plus a log of every webhook delivery for dedupe and debugging."""

from datetime import UTC, datetime

from sqlalchemy import (
    JSON,
    Boolean,
    DateTime,
    Integer,
    String,
    Text,
    UniqueConstraint,
    create_engine,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, sessionmaker


def utcnow() -> datetime:
    return datetime.now(UTC)


class Base(DeclarativeBase):
    pass


class Call(Base):
    __tablename__ = "calls"

    execution_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    status: Mapped[str] = mapped_column(String(32), default="")
    from_number: Mapped[str] = mapped_column(String(32), default="")
    caller_name: Mapped[str] = mapped_column(String(128), default="")
    caller_org: Mapped[str] = mapped_column(String(128), default="")
    bucket: Mapped[str] = mapped_column(String(32), default="")
    reason: Mapped[str] = mapped_column(Text, default="")
    urgency: Mapped[str] = mapped_column(String(16), default="")
    callback_number: Mapped[str] = mapped_column(String(32), default="")
    caller_is_ai: Mapped[str] = mapped_column(String(16), default="")
    transferred: Mapped[bool] = mapped_column(Boolean, default=False)
    duration_s: Mapped[int] = mapped_column(Integer, default=0)
    transcript: Mapped[str] = mapped_column(Text, default="")
    recording_url: Mapped[str] = mapped_column(Text, default="")
    termination_reason: Mapped[str] = mapped_column(String(64), default="")
    notified_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)


class WebhookEvent(Base):
    """Every (execution, status) pair we have seen. Bolna retries on non-2xx and sends one
    webhook per status change, so the same pair can arrive more than once."""

    __tablename__ = "webhook_events"
    __table_args__ = (UniqueConstraint("execution_id", "status", name="uq_execution_status"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    execution_id: Mapped[str] = mapped_column(String(64), index=True)
    status: Mapped[str] = mapped_column(String(32))
    payload: Mapped[dict] = mapped_column(JSON)
    received_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class SavedContact(Base):
    """Contacts added from Telegram. They take priority over the contacts file."""

    __tablename__ = "contacts"

    number: Mapped[str] = mapped_column(String(32), primary_key=True)  # normalized E.164
    name: Mapped[str] = mapped_column(String(128))
    relation: Mapped[str] = mapped_column(String(64), default="contact")
    vip: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class Screen(Base):
    """A live call waiting for the owner's decision on Telegram (put through, message, decline)."""

    __tablename__ = "screens_v2"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    call_key: Mapped[str] = mapped_column(String(128), unique=True, index=True)  # call_sid, else execution id
    caller_number: Mapped[str] = mapped_column(String(32), default="")
    known_as: Mapped[str] = mapped_column(String(128), default="")
    vip: Mapped[bool] = mapped_column(Boolean, default=False)
    message_id: Mapped[int | None] = mapped_column(Integer, nullable=True)  # the Telegram card
    who: Mapped[str] = mapped_column(String(256), default="")
    about: Mapped[str] = mapped_column(Text, default="")
    decision: Mapped[str] = mapped_column(String(16), default="")  # put_through | message | decline | timeout
    asked_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class PushSub(Base):
    """A phone that turned on alerts in the web app (a Web Push subscription)."""

    __tablename__ = "push_subs"

    endpoint: Mapped[str] = mapped_column(String(1024), primary_key=True)
    p256dh: Mapped[str] = mapped_column(String(256))
    auth: Mapped[str] = mapped_column(String(64))
    label: Mapped[str] = mapped_column(String(128), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class Lead(Base):
    """One finished call in the broker pilot: a lead card, or a no-card row (Spam, No conversation)
    for the daily report. Keyed by the execution id, so a retried webhook can't make a second card."""

    __tablename__ = "leads"

    execution_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    outcome: Mapped[str] = mapped_column(String(32), default="")  # Lead | Spam | No conversation
    number: Mapped[str] = mapped_column(String(32), default="")
    name: Mapped[str] = mapped_column(String(128), default="")
    requirement: Mapped[str] = mapped_column(String(16), default="")  # Buy | Rent | Sell | Broker | ""
    area: Mapped[str] = mapped_column(String(256), default="")
    budget: Mapped[str] = mapped_column(String(256), default="")
    callback_time: Mapped[str] = mapped_column(String(256), default="")
    status: Mapped[str] = mapped_column(String(16), default="")  # "" | called_back | not_a_lead
    status_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    pushed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, index=True)


class KV(Base):
    """Small runtime settings, e.g. the Bolna agent id created from Telegram."""

    __tablename__ = "kv"

    key: Mapped[str] = mapped_column(String(64), primary_key=True)
    value: Mapped[str] = mapped_column(Text, default="")


def make_sessionmaker(database_url: str) -> sessionmaker:
    if database_url.startswith("postgres://"):  # Heroku/Neon style URLs
        database_url = "postgresql://" + database_url[len("postgres://") :]
    kwargs = {}
    if database_url.startswith("sqlite"):
        kwargs["connect_args"] = {"check_same_thread": False}
    engine = create_engine(database_url, **kwargs)
    Base.metadata.create_all(engine)
    return sessionmaker(engine, expire_on_commit=False)
