import json

from fastapi.testclient import TestClient
from pywebpush import WebPushException

from app.config import Settings
from app.db import make_sessionmaker
from app.main import create_app
from app.push import Pusher
from tests.conftest import FakeNotifier, execution

AUTH = {"Authorization": "Bearer api-secret"}
PHONE = {"endpoint": "https://push.example.com/abc", "keys": {"p256dh": "BPk", "auth": "au"}, "label": "Android"}


class FakeSend:
    def __init__(self):
        self.calls = []
        self.fail_with = 0

    def __call__(self, **kw):
        if self.fail_with:
            resp = type("R", (), {"status_code": self.fail_with})()
            raise WebPushException("gone", response=resp)
        self.calls.append(kw)


def make(tmp_path, contacts, notifier=None):
    settings = Settings(
        _env_file=None,
        lookup_token="lookup-secret",
        webhook_token="hook-secret",
        api_token="api-secret",
        database_url=f"sqlite:///{tmp_path}/push.db",
        screen_wait_s=0,
        screen_timeout_s=60,
    )
    sessions = make_sessionmaker(settings.database_url)
    send = FakeSend()
    pusher = Pusher(sessions, send=send)
    app = create_app(settings, notifier or FakeNotifier(), contacts, sessions, pusher=pusher)
    return TestClient(app), send, pusher


def test_key_is_created_once_and_kept(tmp_path, contacts):
    c, _, pusher = make(tmp_path, contacts)
    key = c.get("/api/push/key", headers=AUTH).json()["public_key"]
    assert len(key) == 87  # 65-byte uncompressed P-256 point, base64url without padding
    again = Pusher(pusher.sessions)  # e.g. after a restart
    assert again.public_key() == key


def test_a_waiting_call_rings_every_subscribed_phone(tmp_path, contacts):
    c, send, _ = make(tmp_path, contacts)
    assert c.post("/api/push/subscribe", json=PHONE).status_code == 401
    assert c.post("/api/push/subscribe", headers=AUTH, json=PHONE).json()["devices"] == 1
    assert c.get("/api/settings", headers=AUTH).json()["push_devices"] == 1

    ask = {"call_sid": "s1", "who": "Rahul, HDFC", "about": "card", "caller_number": "+919811111111"}
    c.post("/tools/ask_owner?token=hook-secret", json=ask)
    c.post("/tools/ask_owner?token=hook-secret", json=ask)  # the re-ask doesn't ring again
    assert len(send.calls) == 1
    sent = send.calls[0]
    assert sent["subscription_info"]["endpoint"] == PHONE["endpoint"]
    assert sent["headers"]["Urgency"] == "high" and sent["ttl"] == 60
    msg = json.loads(sent["data"])
    assert msg["type"] == "screen" and msg["who"] == "Rahul, HDFC" and msg["about"] == "card"


def test_notification_button_decides_with_the_device_as_proof(tmp_path, contacts):
    c, _, _ = make(tmp_path, contacts)
    c.post("/api/push/subscribe", headers=AUTH, json=PHONE)
    ask = {"call_sid": "s1", "who": "Aai", "about": "dinner", "caller_number": "+919800000001"}
    c.post("/tools/ask_owner?token=hook-secret", json=ask)

    stranger = {"endpoint": "https://push.example.com/nope", "screen_id": 1, "decision": "put_through"}
    assert c.post("/push/decide", json=stranger).status_code == 401
    ok = c.post("/push/decide", json={"endpoint": PHONE["endpoint"], "screen_id": 1, "decision": "put_through"})
    assert "Putting them through" in ok.json()["toast"]
    assert c.post("/tools/ask_owner?token=hook-secret", json=ask).json()["owner_decision"] == "put_through"


def test_push_keeps_the_caller_waiting_even_if_telegram_is_down(tmp_path, contacts):
    c, _, _ = make(tmp_path, contacts, notifier=FakeNotifier(fail_times=99))
    c.post("/api/push/subscribe", headers=AUTH, json=PHONE)
    ask = {"call_sid": "s1", "who": "X", "about": "Y", "caller_number": ""}
    assert c.post("/tools/ask_owner?token=hook-secret", json=ask).json()["owner_decision"] == "waiting"


def test_no_way_to_reach_the_owner_takes_a_message_at_once(tmp_path, contacts):
    c, _, _ = make(tmp_path, contacts, notifier=FakeNotifier(fail_times=99))
    ask = {"call_sid": "s1", "who": "X", "about": "Y", "caller_number": ""}
    assert c.post("/tools/ask_owner?token=hook-secret", json=ask).json()["owner_decision"] == "timeout"


def test_summary_push_and_silent_for_declined_spam(tmp_path, contacts):
    c, send, _ = make(tmp_path, contacts)
    c.post("/api/push/subscribe", headers=AUTH, json=PHONE)
    c.post("/webhook?token=hook-secret", json=execution())
    msg = json.loads(send.calls[-1]["data"])
    assert msg["type"] == "summary" and "Riya" in msg["title"] and "Backend role" in msg["body"]

    spam = execution(id_="exec-2", extracted_data={"Suno": {"call_bucket": {"objective": "End politely"}}})
    c.post("/webhook?token=hook-secret", json=spam)
    assert len(send.calls) == 1


def test_uninstalled_phone_is_forgotten(tmp_path, contacts):
    c, send, pusher = make(tmp_path, contacts)
    c.post("/api/push/subscribe", headers=AUTH, json=PHONE)
    send.fail_with = 410
    assert c.post("/api/push/test", headers=AUTH).json()["sent"] == 0
    assert pusher.count() == 0
    assert c.post("/api/push/subscribe", headers=AUTH, json={**PHONE, "endpoint": "http://x"}).status_code == 422
