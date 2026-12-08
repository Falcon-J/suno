from fastapi.testclient import TestClient

from app.db import make_sessionmaker
from app.main import create_app
from tests.conftest import FakeNotifier, execution

HOOK = "/webhook?token=hook-secret"
API = {"Authorization": "Bearer api-secret"}


def test_completed_call_is_stored_and_summarised_once(client, notifier):
    assert client.post(HOOK, json=execution()).json() == {"ok": True}
    assert len(notifier.sent) == 1
    text, silent = notifier.sent[0]
    assert "New message" in text and "Riya, TalentHub" in text
    assert "Call back: <code>+919900000044</code>" in text
    assert "Urgency: medium" in text
    assert silent is False

    calls = client.get("/calls", headers=API).json()
    assert calls[0]["bucket"] == "message" and calls[0]["notified"] is True


def test_retried_webhook_does_not_double_send(client, notifier):
    for _ in range(3):
        client.post(HOOK, json=execution())
    assert len(notifier.sent) == 1


def test_only_completed_status_notifies(client, notifier):
    for status in ("queued", "ringing", "in-progress", "call-disconnected"):
        client.post(HOOK, json=execution(status=status, extracted_data=None))
    assert notifier.sent == []
    client.post(HOOK, json=execution())
    assert len(notifier.sent) == 1


def test_out_of_order_status_does_not_regress(client):
    client.post(HOOK, json=execution())
    client.post(HOOK, json=execution(status="in-progress", extracted_data=None))
    assert client.get("/calls", headers=API).json()[0]["status"] == "completed"


def test_late_fields_do_not_erase_earlier_ones(client):
    client.post(HOOK, json=execution(status="call-disconnected"))
    client.post(HOOK, json=execution(status="completed", extracted_data=None, transcript=""))
    call = client.get("/calls", headers=API).json()[0]
    assert call["caller_name"] == "Riya"


def test_failed_telegram_send_is_retried_on_next_delivery(settings, contacts):
    notifier = FakeNotifier(fail_times=1)
    client = TestClient(create_app(settings, notifier, contacts, make_sessionmaker(settings.database_url)))
    client.post(HOOK, json=execution())
    assert notifier.sent == []
    assert client.get("/calls", headers=API).json()[0]["notified"] is False
    client.post(HOOK, json=execution())  # Bolna's retry of the same event
    assert len(notifier.sent) == 1


def test_transfer_marks_put_through(client, notifier):
    body = execution(id_="exec-2", transfer_call_data={"status": "completed", "to_number": "+919800000000"})
    body["telephony_data"]["from_number"] = "+919800000001"
    client.post(HOOK, json=body)
    assert "Put through to you" in notifier.sent[0][0] and "Aai" in notifier.sent[0][0]


def test_spam_is_sent_silently(client, notifier):
    body = execution(id_="exec-3")
    body["extracted_data"]["Suno"]["call_bucket"] = {"objective": "Ended"}
    client.post(HOOK, json=body)
    assert notifier.sent[0][1] is True


def test_webhook_auth_and_validation(client):
    assert client.post("/webhook", json=execution()).status_code == 401
    assert client.post("/webhook?token=wrong", json=execution()).status_code == 401
    assert client.post(HOOK, content=b"not json", headers={"content-type": "application/json"}).status_code == 400
    assert client.post(HOOK, json={"status": "completed"}).status_code == 422


def test_ip_allowlist(settings, contacts, notifier):
    settings.webhook_ip_allowlist = "13.203.39.153"
    client = TestClient(create_app(settings, notifier, contacts, make_sessionmaker(settings.database_url)))
    assert client.post(HOOK, json=execution(), headers={"x-forwarded-for": "1.2.3.4"}).status_code == 403
    assert client.post(HOOK, json=execution(), headers={"x-forwarded-for": "13.203.39.153"}).status_code == 200


def test_caller_text_is_escaped(client, notifier):
    body = execution(id_="exec-4")
    body["extracted_data"]["Suno"]["reason"] = {"subjective": "<script>alert(1)</script>"}
    client.post(HOOK, json=body)
    assert "<script>" not in notifier.sent[0][0]


def test_ip_allowlist_does_not_block_tool_calls(settings, contacts, notifier):
    """Bolna's webhook IPs don't cover custom function calls, so ask_owner relies on its token."""
    settings.webhook_ip_allowlist = "13.203.39.153"
    client = TestClient(create_app(settings, notifier, contacts, make_sessionmaker(settings.database_url)))
    body = {"who": "R", "about": "x", "call_sid": "c-1"}
    r = client.post(
        f"/tools/ask_owner?token={settings.webhook_token}", json=body, headers={"x-forwarded-for": "1.2.3.4"}
    )
    assert r.status_code != 403
