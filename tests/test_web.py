from fastapi.testclient import TestClient

from app.config import Settings
from app.db import make_sessionmaker
from app.main import create_app
from tests.conftest import FakeNotifier, execution

AUTH = {"Authorization": "Bearer api-secret"}


def web_client(tmp_path, contacts, **over):
    settings = Settings(
        _env_file=None,
        lookup_token="lookup-secret",
        webhook_token="hook-secret",
        api_token="api-secret",
        database_url=f"sqlite:///{tmp_path}/web.db",
        screen_wait_s=0,
        screen_timeout_s=60,
        **over,
    )
    return TestClient(create_app(settings, FakeNotifier(), contacts, make_sessionmaker(settings.database_url)))


def test_app_shell_is_public_and_api_needs_the_token(client):
    page = client.get("/app/")
    assert page.status_code == 200 and "<title>Suno</title>" in page.text
    assert client.get("/app/static/app.js").status_code == 200
    assert client.get("/app/static/manifest.webmanifest").status_code == 200
    sw = client.get("/app/sw.js")
    assert sw.status_code == 200 and "javascript" in sw.headers["content-type"]
    assert client.get("/api/settings").status_code == 401
    assert client.get("/api/settings", headers={"Authorization": "Bearer wrong"}).status_code == 401
    assert client.get("/api/settings", headers=AUTH).status_code == 200


def test_deployed_app_without_api_token_refuses(tmp_path, contacts):
    settings = Settings(_env_file=None, api_token="", public_base_url="https://suno.example.com")
    settings.database_url = f"sqlite:///{tmp_path}/x.db"
    c = TestClient(create_app(settings, FakeNotifier(), contacts, make_sessionmaker(settings.database_url)))
    assert c.get("/api/live").status_code == 503


def test_live_call_shows_up_and_a_web_tap_decides_it(tmp_path, contacts):
    c = web_client(tmp_path, contacts)
    assert c.get("/api/live", headers=AUTH).json()["screens"] == []

    ask = {"call_sid": "sid-9", "who": "Rahul, HDFC", "about": "credit card", "caller_number": "+919800000001"}
    first = c.post("/tools/ask_owner?token=hook-secret", json=ask).json()
    assert first["owner_decision"] == "waiting"

    live = c.get("/api/live", headers=AUTH).json()["screens"]
    assert len(live) == 1
    card = live[0]
    assert card["who"] == "Aai" and card["says"] == "Rahul, HDFC" and card["vip"] is True
    assert card["decision"] == "" and 50 <= card["seconds_left"] <= 60

    r = c.post(f"/api/live/{card['id']}", headers=AUTH, json={"decision": "message"}).json()
    assert "message" in r["toast"] and r["screen"]["decision"] == "message"
    assert c.post("/tools/ask_owner?token=hook-secret", json=ask).json()["owner_decision"] == "message"

    # Still on the Live tab, so the owner can take it back, same as on Telegram.
    assert c.get("/api/live", headers=AUTH).json()["screens"][0]["decision"] == "message"
    r = c.post(f"/api/live/{card['id']}", headers=AUTH, json={"decision": "put_through"}).json()
    assert r["screen"]["decision"] == "put_through"
    assert c.post(f"/api/live/{card['id']}", headers=AUTH, json={"decision": "decline"}).json()["toast"] == (
        "Already decided."
    )
    assert c.post(f"/api/live/{card['id']}", headers=AUTH, json={"decision": "nope"}).status_code == 422


def test_call_log_detail_and_vip_from_a_call(client):
    client.post("/webhook?token=hook-secret", json=execution())
    rows = client.get("/api/calls", headers=AUTH).json()
    assert rows[0]["caller_name"] == "Riya" and rows[0]["bucket"] == "message" and rows[0]["has_recording"]
    assert "transcript" not in rows[0]

    one = client.get("/api/calls/exec-1", headers=AUTH).json()
    assert "TalentHub" in one["transcript"] and one["recording_url"].startswith("https://")
    assert client.get("/api/calls/nope", headers=AUTH).status_code == 404

    assert "VIP" in client.post("/api/calls/exec-1/vip", headers=AUTH).json()["message"]
    assert client.get("/api/calls/exec-1", headers=AUTH).json()["relation"] == "vip"
    assert client.post("/api/calls/exec-1/explode", headers=AUTH).status_code == 404


def test_contacts_add_list_remove(client):
    listed = client.get("/api/contacts", headers=AUTH).json()
    assert {r["name"] for r in listed} == {"Aai", "Karan"} and not any(r["editable"] for r in listed)

    r = client.post("/api/contacts", headers=AUTH, json={"number": "98000 00009", "name": "Neha", "kind": "vip"})
    assert r.status_code == 200 and "Neha" in r.json()["message"] and "<b>" not in r.json()["message"]
    blocked = client.post("/api/contacts", headers=AUTH, json={"number": "+919800000010", "kind": "blocked"})
    assert blocked.status_code == 200

    rows = {r["number"]: r for r in client.get("/api/contacts", headers=AUTH).json()}
    assert rows["+919800000009"]["kind"] == "vip" and rows["+919800000009"]["editable"]
    assert rows["+919800000010"]["kind"] == "blocked"

    assert client.post("/api/contacts", headers=AUTH, json={"number": "12", "name": "X"}).status_code == 422
    assert client.post("/api/contacts", headers=AUTH, json={"number": "+919800000011"}).status_code == 422
    assert "Removed" in client.delete("/api/contacts/+919800000009", headers=AUTH).json()["message"]
    assert "+919800000009" not in {r["number"] for r in client.get("/api/contacts", headers=AUTH).json()}


def test_settings_screening_quiet_hours_and_forwarding_codes(client):
    s = client.get("/api/settings", headers=AUTH).json()
    assert s["screening"] == "on" and s["forwarding"] == [] and s["telegram"] is False

    s = client.post(
        "/api/settings",
        headers=AUTH,
        json={"screening": "off", "quiet_hours": "22:00-07:00", "suno_number": "080 1234 5678"},
    ).json()
    assert s["screening"] == "off" and s["quiet_hours"] == "22:00-07:00"
    assert s["suno_number"] == "+918012345678"
    codes = [f["code"] for f in s["forwarding"]]
    assert "**61*+918012345678**15#" in codes and "**67*+918012345678#" in codes

    # The same settings reach the agent at call start.
    look = client.get("/lookup?contact_number=+919811111111", headers={"Authorization": "Bearer lookup-secret"}).json()
    assert look["screening"] == "off"

    assert client.post("/api/settings", headers=AUTH, json={"quiet_hours": "late"}).status_code == 422
    assert client.post("/api/settings", headers=AUTH, json={"screening": "maybe"}).status_code == 422
    assert client.post("/api/settings", headers=AUTH, json={"quiet_hours": ""}).json()["quiet_hours"] == ""
