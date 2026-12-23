from tests.conftest import ASK, HOOK, PHONE, World, execution


def test_completed_call_is_stored_and_rings_once(world):
    world.do("/push/subscribe", PHONE)
    for _ in range(3):  # Bolna retries
        assert world.client.post(HOOK, json=execution()).json()["ok"] is True
    (sent,) = world.push.sent
    assert sent["title"] == "New message: Riya, TalentHub" and "Backend role" in sent["body"]
    assert len(world.get("/inbox")["calls"]) == 1


def test_only_completed_rings(world):
    world.do("/push/subscribe", PHONE)
    for status in ("queued", "ringing", "in-progress", "call-disconnected"):
        world.client.post(HOOK, json=execution(status=status, extracted_data=None))
    assert world.push.sent == [] and world.get("/inbox")["calls"] == []
    world.client.post(HOOK, json=execution())
    assert len(world.push.sent) == 1


def test_out_of_order_status_does_not_regress(world):
    world.client.post(HOOK, json=execution())
    world.client.post(HOOK, json=execution(status="in-progress", extracted_data=None))
    assert len(world.get("/inbox")["calls"]) == 1  # still completed


def test_late_fields_do_not_erase_earlier_ones(world):
    world.client.post(HOOK, json=execution(status="call-disconnected"))
    world.client.post(HOOK, json=execution(status="completed", extracted_data=None, transcript=""))
    assert world.get("/inbox")["calls"][0]["who"] == "Riya, TalentHub"


def test_failed_alert_is_retried_on_next_delivery(world):
    world.do("/push/subscribe", PHONE)
    world.push.fail_with = 500
    world.client.post(HOOK, json=execution())
    world.push.fail_with = 0
    world.client.post(HOOK, json=execution())  # Bolna's retry of the same event
    assert len(world.push.sent) == 1


def test_transfer_marks_put_through(world):
    world.do("/push/subscribe", PHONE)
    world.do("/people", {"number": "+919900000044", "name": "Aai", "kind": "vip"})
    world.client.post(HOOK, json=execution(transfer_call_data={"status": "completed"}))
    assert world.push.sent[0]["title"] == "Put through: Aai"


def test_turned_away_calls_do_not_buzz(world):
    world.do("/push/subscribe", PHONE)
    body = execution()
    body["extracted_data"]["Suno"]["call_bucket"] = {"objective": "Ended"}
    world.client.post(HOOK, json=body)
    assert world.push.sent == []


def test_auth_and_validation(client):
    assert client.post("/webhook", json=execution()).status_code == 401
    assert client.post("/webhook?token=wrong", json=execution()).status_code == 401
    assert client.post(HOOK, content=b"not json", headers={"content-type": "application/json"}).status_code == 400
    assert client.post(HOOK, json={"status": "completed"}).status_code == 422
    assert client.post(HOOK.replace("/webhook", "/webhooks/bolna"), json=execution()).status_code == 200


def test_ip_allowlist_covers_webhooks_but_not_tool_calls(tmp_path):
    """Bolna's webhook IPs don't cover custom function calls, so ask_owner relies on its token."""
    c = World(f"sqlite:///{tmp_path}/x.db", webhook_ip_allowlist="13.203.39.153").client
    elsewhere = {"x-forwarded-for": "13.203.39.153, 1.2.3.4"}  # the first entry is whatever the client sent
    assert c.post(HOOK, json=execution(), headers=elsewhere).status_code == 403
    assert c.post(HOOK, json=execution(), headers={"x-forwarded-for": "13.203.39.153"}).status_code == 200
    assert c.post(ASK, json={"who": "R", "about": "x"}, headers=elsewhere).status_code == 200
