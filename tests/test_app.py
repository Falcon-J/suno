"""The app's API once Suno is running: calls, live decisions, people, alerts, and one person never seeing another's."""

import pytest
from sqlalchemy import select

from app.db import Account
from tests.conftest import ASK, HOOK, OPERATOR, PHONE, execution

ASKED = {"call_sid": "s1", "who": "Rahul, HDFC", "about": "credit card", "caller_number": "+919800000001"}


def two_people(world):
    """The operator, and Asha with her own tokens."""
    asha = world.sign_up(phone="+919876500001")
    with world.sessions() as s:
        row = s.scalars(select(Account).where(Account.name == "Asha")).one()
    return asha, row


def test_the_app_is_public_and_the_api_is_not(client):
    assert "<title>Suno</title>" in client.get("/app/").text
    for path in ("app.js", "app.css", "icon-192.png"):
        assert client.get("/app/static/" + path).status_code == 200
    assert "javascript" in client.get("/app/sw.js").headers["content-type"]
    assert client.get("/").headers["location"] == "/app/"
    for headers in ({}, {"Authorization": "Bearer wrong"}, {"Authorization": "Bearer "}):
        assert client.get("/api/me", headers=headers).status_code == 401


def test_every_api_route_but_sign_up_and_sign_in_needs_a_sign_in(client):
    checked = 0
    for path, methods in client.get("/openapi.json").json()["paths"].items():
        if not path.startswith("/api/") or path in ("/api/signup", "/api/signin"):
            continue
        for method in methods:
            url = path.replace("{screen_id}", "1").replace("{action}", "vip").replace("{call_id}", "x")
            assert client.request(method, url.replace("{number}", "1"), json={}).status_code == 401, (method, path)
            checked += 1
    assert checked > 15


def test_live_call_is_decided_from_the_app(world):
    c = world.client
    world.do("/people", {"number": "9800000001", "name": "Aai", "kind": "vip"})
    world.get("/inbox")  # the app is open, so there's someone to ask
    assert c.post(ASK, json=ASKED).json()["owner_decision"] == "waiting"
    (card,) = world.get("/inbox")["live"]
    assert (card["who"], card["vip"], card["decision"]) == ("Aai", True, "") and 50 <= card["seconds_left"] <= 60

    assert "message" in world.do("/live/1", {"decision": "message"}).json()["toast"]
    assert c.post(ASK, json=ASKED).json()["owner_decision"] == "message"
    assert world.get("/inbox")["live"][0]["decision"] == "message"  # still there, to take it back
    world.do("/live/1", {"decision": "put_through"})
    assert c.post(ASK, json=ASKED).json()["owner_decision"] == "put_through"
    assert world.do("/live/1", {"decision": "decline"}).json()["toast"] == "Already decided."
    assert world.do("/live/1", {"decision": "nope"}).status_code == 422


def test_caller_is_not_kept_waiting_when_nobody_can_answer(world):
    assert world.client.post(ASK, json=ASKED).json()["owner_decision"] == "timeout"


def test_a_message_stays_to_do_until_called_back(world):
    world.client.post(HOOK, json=execution())
    (row,) = world.get("/inbox")["calls"]
    assert (row["who"], row["label"], row["todo"]) == ("Riya, TalentHub", "Message", True)
    assert row["call_back"] == "+919900000044"
    one = world.get("/calls/exec-1")
    assert "TalentHub" in one["transcript"] and one["recording_url"].startswith("https://")
    assert ["Number", "+91 99000 00044"] in one["facts"] and ["Length", "0:42"] in one["facts"]

    world.do("/calls/exec-1/called_back")
    (row,) = world.get("/inbox")["calls"]
    assert (row["label"], row["todo"]) == ("Called back", False)
    assert world.client.get("/api/calls/nope", headers=OPERATOR).status_code == 404
    assert world.do("/calls/exec-1/explode").status_code == 422


@pytest.mark.parametrize("bucket,label,todo", [("Ended", "Turned away", False), ("Put_Through", "Put through", False)])
def test_calls_that_need_nothing_are_not_to_do(world, bucket, label, todo):
    body = execution()
    body["extracted_data"]["Suno"]["call_bucket"] = {"objective": bucket}
    world.client.post(HOOK, json=body)
    (row,) = world.get("/inbox")["calls"]
    assert (row["label"], row["todo"]) == (label, todo)


def test_a_test_call_shows_as_one_and_never_rings(world):
    world.do("/push/subscribe", PHONE)
    body = execution()
    body["telephony_data"] |= {
        "call_type": "outbound",
        "from_number": "+918000000000",
        "to_number": "+919800000000",
    }
    world.client.post(HOOK, json=body)
    (row,) = world.get("/inbox")["calls"]
    assert (row["who"], row["label"], row["todo"], row["call_back"]) == ("You", "Test call", False, "")
    assert world.push.sent == []


def test_vip_and_block_from_a_call(world):
    world.client.post(HOOK, json=execution())
    assert "important" in world.do("/calls/exec-1/vip").json()["message"]
    assert world.get("/calls/exec-1")["relation"] == "vip"
    world.do("/calls/exec-1/block")
    assert world.get("/people") == [{"number": "+919900000044", "name": "Riya", "kind": "blocked"}]


def test_people_add_and_remove(world):
    assert world.do("/people", {"number": "98000 00009", "name": "Neha", "kind": "vip"}).status_code == 200
    assert world.do("/people", {"number": "12", "name": "X"}).status_code == 422
    assert world.do("/people", {"number": "9800000011"}).status_code == 422
    assert world.get("/people") == [{"number": "+919800000009", "name": "Neha", "kind": "vip"}]
    world.do("/people/+919800000009", method="DELETE")
    assert world.get("/people") == []


def test_settings_reach_the_next_call(world):
    me = world.do("/me", {"screening": "off", "quiet_hours": "00:00 - 23:59"}, method="PATCH").json()
    assert (me["screening"], me["quiet_hours"]) == ("off", "00:00-23:59")
    look = world.client.get("/lookup", headers={"Authorization": "Bearer lookup-secret"}).json()
    assert look["screening"] == "off"
    assert world.do("/me", {"quiet_hours": "late"}, method="PATCH").status_code == 422
    assert world.do("/me", {"quiet_hours": ""}, method="PATCH").json()["quiet_hours"] == ""


# ---------- one person never sees or touches another's ----------


def test_people_are_kept_apart(world):
    asha, row = two_people(world)
    world.client.post(HOOK, json=execution(id_="op-call"))
    world.client.post(f"/webhook?token={row.hook_token}", json=execution(id_="asha-call"))
    world.do("/people", {"number": "9800000001", "name": "Aai", "kind": "vip"})
    world.get("/inbox")
    world.client.post(ASK, json=ASKED)

    box = world.get("/inbox", asha)
    assert [c["id"] for c in box["calls"]] == ["asha-call"] and box["live"] == []
    assert world.get("/people", asha) == []
    assert world.client.get("/api/calls/op-call", headers=asha).status_code == 404
    for action in ("called_back", "vip", "block"):
        assert world.do(f"/calls/op-call/{action}", who=asha).status_code == 404
    assert world.do("/live/1", {"decision": "put_through"}, asha).json()["toast"] == "That call has ended."
    assert world.client.post(ASK, json=ASKED).json()["owner_decision"] == "waiting"
    look = world.client.get(
        "/lookup?contact_number=9800000001", headers={"Authorization": f"Bearer {row.lookup_token}"}
    ).json()
    assert look["caller_name"] == ""


def test_one_persons_agent_cannot_rewrite_anothers_call(world):
    _, row = two_people(world)
    world.client.post(HOOK, json=execution())
    forged = execution(status="busy", transcript="forged")
    assert world.client.post(f"/webhook?token={row.hook_token}", json=forged).status_code == 404
    assert "forged" not in world.get("/calls/exec-1")["transcript"]


def test_the_same_call_id_from_two_people_makes_two_cards(world):
    asha, row = two_people(world)
    world.get("/inbox"), world.get("/inbox", asha)
    world.client.post(ASK, json=ASKED)
    world.client.post(f"/tools/ask_owner?token={row.hook_token}", json=ASKED)
    assert len(world.get("/inbox")["live"]) == len(world.get("/inbox", asha)["live"]) == 1


# ---------- alerts ----------


def test_push_key_is_created_once(world):
    key = world.get("/push/key")["public_key"]
    assert len(key) == 87 and world.get("/push/key")["public_key"] == key


def test_a_waiting_call_rings_only_that_persons_phones(world):
    asha, _ = two_people(world)
    world.do("/push/subscribe", PHONE)
    world.do("/push/subscribe", {**PHONE, "endpoint": "https://push.example.com/asha"}, asha)
    for _ in range(2):  # the re-ask doesn't ring again
        assert world.client.post(ASK, json=ASKED).json()["owner_decision"] == "waiting"
    (sent,) = world.push.sent
    assert (sent["to"], sent["type"], sent["who"], sent["ttl"]) == (PHONE["endpoint"], "screen", "Rahul, HDFC", 60)


def test_notification_buttons_use_the_phone_as_proof(world):
    asha, _ = two_people(world)
    world.do("/push/subscribe", PHONE)
    world.do("/push/subscribe", {**PHONE, "endpoint": "https://push.example.com/asha"}, asha)
    world.client.post(ASK, json=ASKED)
    world.client.post(HOOK, json=execution())

    def tap(path, endpoint, **body):
        return world.client.post(path, json={"endpoint": endpoint, **body})

    take = {"id": 1, "decision": "put_through"}
    assert tap("/push/decide", "https://push.example.com/nope", **take).status_code == 401
    assert tap("/push/decide", "https://push.example.com/asha", **take).json()["toast"] == "That call has ended."
    assert "Putting them through" in tap("/push/decide", PHONE["endpoint"], **take).json()["toast"]
    back = {"id": "exec-1", "action": "called_back"}
    assert tap("/push/handled", "https://push.example.com/asha", **back).status_code == 404
    assert tap("/push/handled", PHONE["endpoint"], **back).status_code == 200
    assert world.get("/calls/exec-1")["handled"] == "called_back"


def test_uninstalled_phone_is_forgotten(world):
    world.do("/push/subscribe", PHONE)
    world.push.fail_with = 410
    assert world.do("/push/test").json()["sent"] == 0
    world.push.fail_with = 0
    assert world.do("/push/test").json()["sent"] == 0
    assert world.do("/push/subscribe", {**PHONE, "endpoint": "http://x"}).status_code == 422


def test_turning_alerts_off_only_works_on_your_own_phone(world):
    asha, _ = two_people(world)
    world.do("/push/subscribe", PHONE)
    world.do("/push/unsubscribe", PHONE, asha)
    assert world.do("/push/test").json()["sent"] == 1
    world.do("/push/unsubscribe", PHONE)
    assert world.do("/push/test").json()["sent"] == 0


def test_the_live_card_goes_away_when_the_call_is_over(world):
    world.get("/inbox")
    world.client.post(ASK, json=ASKED)
    world.do("/live/1", {"decision": "put_through"})
    assert len(world.get("/inbox")["live"]) == 1
    world.client.post(HOOK, json=execution())
    assert world.get("/inbox")["live"] == []
