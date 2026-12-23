"""Web Push: rings the installed Suno app on your phone, even when the app is closed.

The server signs pushes with a VAPID key it creates
on first use and keeps in the database (or VAPID_PRIVATE_KEY, a PEM, if you set one), so there's
nothing to configure. Each phone that turns on alerts stores one PushSub row.
"""

import base64
import json
import logging
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from typing import Any

from cryptography.hazmat.primitives import serialization
from py_vapid import Vapid02
from pywebpush import WebPushException, webpush
from sqlalchemy import func, select
from sqlalchemy.orm import sessionmaker

from app.db import KV, PushSub

log = logging.getLogger("suno.push")

Sender = Callable[..., Any]


def _b64url(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()


class Pusher:
    def __init__(
        self,
        sessions: sessionmaker,
        private_pem: str = "",
        subject: str = "mailto:suno@example.com",
        send: Sender = webpush,
        timeout_s: float = 4.0,
    ):
        self.sessions = sessions
        self.subject = subject
        self.send = send
        self.timeout_s = timeout_s
        self._configured_pem = private_pem.strip()
        self._vapid: Vapid02 | None = None

    # ---------- keys ----------

    def vapid(self) -> Vapid02:
        if self._vapid is None:
            pem = self._configured_pem or self._stored_pem()
            self._vapid = Vapid02.from_pem(pem.encode())
        return self._vapid

    def _stored_pem(self) -> str:
        with self.sessions() as s:
            row = s.get(KV, "vapid_private_pem")
            if row and row.value:
                return row.value
            v = Vapid02()
            v.generate_keys()
            pem = v.private_pem().decode()
            s.merge(KV(key="vapid_private_pem", value=pem))
            s.commit()
        # Another worker may have stored one first; always use what's in the database.
        with self.sessions() as s:
            return s.get(KV, "vapid_private_pem").value

    def public_key(self) -> str:
        """The applicationServerKey the browser needs to subscribe (base64url, uncompressed point)."""
        raw = self.vapid().public_key.public_bytes(
            serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint
        )
        return _b64url(raw)

    # ---------- subscriptions ----------

    def subscribe(self, account_id: int, endpoint: str, p256dh: str, auth: str) -> None:
        with self.sessions() as s:
            s.merge(PushSub(account_id=account_id, endpoint=endpoint, p256dh=p256dh, auth=auth))
            s.commit()

    def unsubscribe(self, endpoint: str, account_id: int | None = None) -> None:
        with self.sessions() as s:
            row = s.get(PushSub, endpoint)
            if row and account_id in (None, row.account_id):
                s.delete(row)
                s.commit()

    def account_of(self, endpoint: str) -> int | None:
        """Whose phone this is. A push address is unguessable, so it can stand in for a sign-in."""
        with self.sessions() as s:
            row = s.get(PushSub, endpoint)
            return row.account_id if row else None

    def count(self, account_id: int) -> int:
        with self.sessions() as s:
            return s.scalar(select(func.count()).select_from(PushSub).where(PushSub.account_id == account_id)) or 0

    # ---------- sending ----------

    def notify(self, account_id: int, payload: dict[str, Any], ttl: int = 60, urgency: str = "high") -> int:
        """Push to all of one person's phones at once. Returns how many accepted it."""
        with self.sessions() as s:
            subs = [
                (r.endpoint, r.p256dh, r.auth)
                for r in s.scalars(select(PushSub).where(PushSub.account_id == account_id))
            ]
        if not subs:
            return 0
        data = json.dumps(payload)
        vapid = self.vapid()

        def one(sub: tuple[str, str, str]) -> bool:
            endpoint, p256dh, auth = sub
            try:
                self.send(
                    subscription_info={"endpoint": endpoint, "keys": {"p256dh": p256dh, "auth": auth}},
                    data=data,
                    vapid_private_key=vapid,
                    vapid_claims={"sub": self.subject},
                    ttl=ttl,
                    timeout=self.timeout_s,
                    headers={"Urgency": urgency},
                )
                return True
            except WebPushException as err:
                status = getattr(err.response, "status_code", 0)
                if status in (404, 410):  # the phone unsubscribed or uninstalled the app
                    self.unsubscribe(endpoint)
                log.warning("push failed (%s): %s", status, str(err)[:200])
            except Exception as err:  # never let a push break a call
                log.warning("push failed: %s", err)
            return False

        with ThreadPoolExecutor(max_workers=min(8, len(subs))) as pool:
            return sum(pool.map(one, subs))
