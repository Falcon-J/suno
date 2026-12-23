from agent.config import ask_owner_tool, build_agent_payload
from app.db import make_sessionmaker
from app.screening import Screener, screen_key
from tests.conftest import ASK, HOOK, execution


def screener(tmp_path, reached=True, **kw):
    rung = []
    s = Screener(
        make_sessionmaker(f"sqlite:///{tmp_path}/s.db"),
        ring=lambda row: rung.append(row.who) or reached,
        sleep=lambda _: None,
        **kw,
    )
    return s, rung


def test_rings_once_however_often_bolna_asks(tmp_path):
    s, rung = screener(tmp_path, wait_s=1.0, timeout_s=25)
    for _ in range(2):
        assert s.ask(1, "sid-1", "Rahul, HDFC", "credit card", "")["owner_decision"] == "waiting"
    assert rung == ["Rahul, HDFC"]


def test_first_tap_wins(tmp_path):
    s, _ = screener(tmp_path, wait_s=0, timeout_s=60)
    s.ask(1, "sid-1", "Aai", "dinner", "")
    assert "Putting them through" in s.decide(1, 1, "put_through")
    assert s.decide(1, 1, "decline") == "Already decided."
    answer = s.ask(1, "sid-1", "Aai", "dinner", "")
    assert answer["owner_decision"] == "put_through" and "transfer_to_owner" in answer["instruction"]


def test_no_tap_times_out_then_owner_takes_it_back(tmp_path):
    s, _ = screener(tmp_path, wait_s=0, timeout_s=0)
    first = s.ask(1, "sid-1", "Someone", "something", "")
    assert first["owner_decision"] == "timeout" and "ask_owner once more" in first["instruction"]
    assert "Putting them through" in s.decide(1, 1, "put_through")
    assert s.ask(1, "sid-1", "Someone", "something", "")["owner_decision"] == "put_through"


def test_message_can_be_taken_back_but_decline_is_final(tmp_path):
    s, _ = screener(tmp_path, wait_s=0, timeout_s=60)
    s.ask(1, "a", "X", "Y", "")
    s.decide(1, 1, "message")
    assert "Putting them through" in s.decide(1, 1, "put_through")
    s.ask(1, "b", "X", "Y", "")
    s.decide(1, 2, "decline")
    assert s.decide(1, 2, "put_through") == "Already decided."


def test_nobody_reachable_takes_a_message_at_once(tmp_path):
    s, _ = screener(tmp_path, reached=False, wait_s=5, timeout_s=60)
    assert s.ask(1, "sid-1", "X", "Y", "")["owner_decision"] == "timeout"


def test_missing_call_id_still_asks_the_owner():
    assert screen_key(1, "", "exec-1", "", "x") == "1:exec-1"
    assert screen_key(1, "", "", "+91980", "Rahul").startswith("1:nokey:")
    assert screen_key(1, "", "", "+91", "R", now=0) != screen_key(1, "", "", "+91", "R", now=601)
    assert screen_key(1, "", "", "+91", "R", now=0) != screen_key(2, "", "", "+91", "R", now=0)


def test_a_transfer_nobody_picked_up_does_not_ring_again(world):
    """The owner's phone forwards it back to Suno. Asking or transferring again would go in circles."""
    world.get("/inbox")
    first = {"call_sid": "s1", "who": "Rahul", "about": "x", "caller_number": "+919811111111"}
    world.client.post(ASK, json=first)
    look = {"headers": {"Authorization": "Bearer lookup-secret"}}
    number = {"contact_number": "+919811111111"}
    assert world.client.get("/lookup", params=number, **look).json()["returned"] == "no"
    world.do("/live/1", {"decision": "put_through"})
    assert world.client.post(ASK, json=first).json()["owner_decision"] == "put_through"  # the same call still goes

    back = world.client.get("/lookup", params=number, **look).json()
    assert (back["returned"], back["screening"], back["is_vip"]) == ("yes", "off", "no")
    again = world.client.post(ASK, json={**first, "call_sid": "s2"}).json()
    assert again["owner_decision"] == "message" and "Don't transfer" in again["instruction"]
    assert len(world.get("/inbox")["live"]) == 1


def test_an_emergency_transfer_that_comes_back_is_spotted_too(world):
    world.client.post(HOOK, json=execution("in-progress"))  # still going when the same number "calls" again

    def returned(number, execution_id):
        params = {"contact_number": number, "execution_id": execution_id}
        r = world.client.get("/lookup", params=params, headers={"Authorization": "Bearer lookup-secret"})
        return r.json()["returned"]

    assert returned("+919900000044", "exec-2") == "yes"
    assert returned("+919900000044", "exec-1") == "no"  # that is the call itself
    assert returned("+919811111111", "exec-3") == "no"
    world.client.post(HOOK, json=execution())
    assert returned("+919900000044", "exec-4") == "no"


def test_important_people_can_always_ask_except_in_quiet_hours(world):
    world.do("/people", {"number": "9811111111", "name": "Aai", "kind": "vip"})
    world.do("/me", {"screening": "off"}, method="PATCH")

    def asks(number):
        r = world.client.get(
            "/lookup", params={"contact_number": number}, headers={"Authorization": "Bearer lookup-secret"}
        )
        return r.json()["screening"]

    assert (asks("9811111111"), asks("9822222222")) == ("on", "off")
    world.do("/me", {"quiet_hours": "00:00-23:59"}, method="PATCH")
    assert asks("9811111111") == "off"


def test_unfilled_placeholders_are_ignored(world):
    world.get("/inbox")
    body = {"call_sid": "%(call_sid)s", "execution_id": "ex-1", "who": "R", "about": "y", "caller_number": "%(x)s"}
    assert world.client.post("/tools/ask_owner", json=body).status_code == 401
    assert world.client.post(ASK, json=body).json()["owner_decision"] == "waiting"
    assert world.get("/inbox")["live"][0]["number"] == ""


def test_agent_has_ask_owner_tool_and_prompt_rules():
    p = build_agent_payload(
        owner_name="Omkar",
        owner_phone="+919800000000",
        public_base_url="https://suno.example",
        lookup_token="l",
        webhook_token="w",
    )
    params = p["agent_config"]["tasks"][0]["tools_config"]["api_tools"]["tools_params"]["ask_owner"]
    assert params["url"] == "https://suno.example/tools/ask_owner?token=w"
    assert params["param"]["call_sid"] == "%(call_sid)s"
    prompt = p["agent_prompts"]["task_1"]["system_prompt"]
    # Bolna only substitutes a lookup variable into tool params if the prompt mentions it.
    assert "{caller_number}" in prompt and "{screening}" in prompt


def test_ask_owner_params_only_use_variables_bolna_provides():
    """Bolna fails the whole tool call with KeyError on an unknown %(name)s (seen live: 'execution_id')."""
    tool, params = ask_owner_tool("https://x", "t")
    assert set(params["param"]) == {"who", "about", "call_sid", "caller_number", "execution_id"}
    # execution_id only resolves because the LLM passes it (Bolna doesn't fill it for custom functions).
    assert "execution_id" in tool["parameters"]["properties"]
