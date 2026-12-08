from fastapi.testclient import TestClient

from app.config import Settings
from app.db import make_sessionmaker
from app.main import create_app
from app.screening import Screener, screen_key
from tests.conftest import FakeNotifier


def screener(tmp_path, **kw):
    sent, edits = [], []
    sessions = make_sessionmaker(f"sqlite:///{tmp_path}/s.db")
    s = Screener(
        sessions,
        send=lambda t, b: sent.append((t, b)) or 500 + len(sent),
        edit=lambda mid, t, b: edits.append((mid, t, b)),
        sleep=lambda _: None,
        **kw,
    )
    return s, sent, edits


def test_first_ask_sends_one_card_with_countdown(tmp_path):
    s, sent, edits = screener(tmp_path, wait_s=1.0, timeout_s=25)
    assert s.ask("sid-1", "Rahul, HDFC", "credit card", "+919800000007")["owner_decision"] == "waiting"
    assert s.ask("sid-1", "Rahul, HDFC", "credit card", "+919800000007")["owner_decision"] == "waiting"
    assert len(sent) == 1
    text, buttons = sent[0]
    assert "Rahul, HDFC" in text and "credit card" in text and "25s" in text
    assert [b["callback_data"] for row in buttons for b in row] == ["scr:p:1", "scr:m:1", "scr:d:1"]
    assert edits and edits[0][0] == 501 and "⏳" in edits[0][1]


def test_tap_decides_and_first_tap_wins(tmp_path):
    s, _, edits = screener(tmp_path, wait_s=0, timeout_s=60)
    s.ask("sid-1", "Aai", "dinner", "+919800000001")
    assert "Putting them through" in s.decide(1, "p")
    assert s.decide(1, "d") == "Already decided."
    answer = s.ask("sid-1", "Aai", "dinner", "+919800000001")
    assert answer["owner_decision"] == "put_through"
    assert "transfer_to_owner" in answer["instruction"]
    assert "Putting them through" in edits[-1][1] and edits[-1][2] == []


def test_no_tap_times_out_then_owner_takes_it_back(tmp_path):
    s, _, edits = screener(tmp_path, wait_s=0, timeout_s=0)
    first = s.ask("sid-1", "Someone", "something", "")
    assert first["owner_decision"] == "timeout"
    assert "ask_owner once more" in first["instruction"]
    assert "Take it myself instead" in str(edits[-1][2])
    # Owner taps "take it myself" while Suno is still taking the message.
    assert "Putting them through" in s.decide(1, "p")
    assert s.ask("sid-1", "Someone", "something", "")["owner_decision"] == "put_through"


def test_message_can_be_taken_back_but_decline_is_final(tmp_path):
    s, _, _ = screener(tmp_path, wait_s=0, timeout_s=60)
    s.ask("a", "X", "Y", "")
    s.decide(1, "m")
    assert "Putting them through" in s.decide(1, "p")
    s.ask("b", "X", "Y", "")
    s.decide(2, "d")
    assert s.decide(2, "p") == "Already decided."


def test_countdown_warns_in_the_last_five_seconds():
    from app.screening import _tick, countdown_line

    assert _tick(23, 5) == 25 and _tick(7, 5) == 10 and _tick(4, 5) == 4
    assert "⚠️" in countdown_line(4) and "⏳" in countdown_line(15)


def test_telegram_down_does_not_hold_the_caller(tmp_path):
    sessions = make_sessionmaker(f"sqlite:///{tmp_path}/s.db")
    s = Screener(sessions, send=lambda t, b: None, wait_s=5, timeout_s=60, sleep=lambda _: None)
    assert s.ask("sid-1", "X", "Y", "")["owner_decision"] == "timeout"


def test_missing_call_id_still_asks_the_owner():
    assert screen_key("", "exec-1", "", "x") == "exec-1"
    assert screen_key("", "", "+91980", "Rahul").startswith("nokey:")


def make_app(tmp_path, contacts):
    settings = Settings(
        _env_file=None,
        owner_name="Omkar",
        webhook_token="hook-secret",
        lookup_token="lookup-secret",
        telegram_bot_token="123:abc",
        telegram_chat_id="42",
        database_url=f"sqlite:///{tmp_path}/t.db",
        screen_wait_s=0,
    )
    notifier = FakeNotifier()
    app = create_app(settings, notifier, contacts, make_sessionmaker(settings.database_url))
    return TestClient(app), notifier, settings


def test_ask_owner_endpoint_end_to_end(tmp_path, contacts):
    client, notifier, settings = make_app(tmp_path, contacts)
    body = {"call_sid": "sid-9", "who": "Aai", "about": "dinner plans", "caller_number": "+919800000001"}

    assert client.post("/tools/ask_owner", json=body).status_code == 401
    r = client.post("/tools/ask_owner?token=hook-secret", json=body)
    assert r.json()["owner_decision"] == "waiting"
    text, _ = notifier.sent[0]
    assert "Aai" in text and "⭐" in text  # known VIP from the contact book

    tap = {"callback_query": {"id": "cb1", "from": {"id": 42}, "data": "scr:p:1", "message": {"message_id": 5}}}
    secret = {"X-Telegram-Bot-Api-Secret-Token": settings.telegram_secret}
    assert client.post("/telegram", json=tap, headers=secret).status_code == 200
    assert "Putting them through" in notifier.callbacks[0]

    r = client.post("/tools/ask_owner?token=hook-secret", json=body)
    assert r.json()["owner_decision"] == "put_through"


def test_unfilled_placeholders_are_ignored(tmp_path, contacts):
    client, notifier, _ = make_app(tmp_path, contacts)
    body = {"call_sid": "%(call_sid)s", "execution_id": "ex-1", "who": "R", "about": "y", "caller_number": "%(x)s"}
    assert client.post("/tools/ask_owner?token=hook-secret", json=body).json()["owner_decision"] == "waiting"
    assert len(notifier.sent) == 1


def test_someone_else_cannot_tap(tmp_path, contacts):
    client, notifier, settings = make_app(tmp_path, contacts)
    client.post("/tools/ask_owner?token=hook-secret", json={"call_sid": "s", "who": "x", "about": "y"})
    tap = {"callback_query": {"id": "cb1", "from": {"id": 7}, "data": "scr:p:1"}}
    client.post("/telegram", json=tap, headers={"X-Telegram-Bot-Api-Secret-Token": settings.telegram_secret})
    r = client.post("/tools/ask_owner?token=hook-secret", json={"call_sid": "s", "who": "x", "about": "y"})
    assert r.json()["owner_decision"] == "waiting"


def test_agent_has_ask_owner_tool_and_prompt_rules():
    from agent.config import build_agent_payload

    p = build_agent_payload(
        owner_name="Omkar",
        owner_phone="+919800000000",
        public_base_url="https://suno.example",
        lookup_token="l",
        webhook_token="w",
    )
    tools = p["agent_config"]["tasks"][0]["tools_config"]["api_tools"]
    params = tools["tools_params"]["ask_owner"]
    assert params["url"] == "https://suno.example/tools/ask_owner?token=w"
    assert params["headers"]["Content-Type"] == "application/json"
    assert params["param"]["call_sid"] == "%(call_sid)s"
    prompt = p["agent_prompts"]["task_1"]["system_prompt"]
    # Bolna only substitutes a lookup variable into tool params if the prompt mentions it.
    assert "{caller_number}" in prompt and "{screening}" in prompt


def test_ask_owner_params_only_use_variables_bolna_provides():
    """Bolna fails the whole tool call with KeyError on an unknown %(name)s (seen live: 'execution_id')."""
    from agent.config import ask_owner_tool

    tool, params = ask_owner_tool("https://x", "t")
    assert set(params["param"]) == {"who", "about", "call_sid", "caller_number", "execution_id"}
    # execution_id only resolves because the LLM passes it (Bolna doesn't fill it for custom functions).
    assert "execution_id" in tool["parameters"]["properties"]


def test_fallback_key_is_fresh_for_a_later_call():
    assert screen_key("", "", "+91", "R", now=0) != screen_key("", "", "+91", "R", now=601)
