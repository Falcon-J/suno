from fastapi.testclient import TestClient

from app.config import Settings
from app.db import make_sessionmaker
from app.main import create_app
from app.screening import Screener
from tests.conftest import FakeNotifier


def screener(tmp_path, **kw):
    sent = []
    sessions = make_sessionmaker(f"sqlite:///{tmp_path}/s.db")
    s = Screener(sessions, send=lambda t, b: sent.append((t, b)) or True, sleep=lambda _: None, **kw)
    return s, sent


def test_first_ask_sends_one_question_and_waits(tmp_path):
    s, sent = screener(tmp_path, wait_s=1.0, timeout_s=60)
    assert s.ask("sid-1", "Rahul, HDFC", "credit card", "+919800000007")["owner_decision"] == "waiting"
    assert s.ask("sid-1", "Rahul, HDFC", "credit card", "+919800000007")["owner_decision"] == "waiting"
    assert len(sent) == 1
    text, buttons = sent[0]
    assert "Rahul, HDFC" in text and "credit card" in text
    assert [b["callback_data"] for b in buttons[0]] == ["scr:p:1", "scr:m:1", "scr:d:1"]


def test_tap_decides_and_first_tap_wins(tmp_path):
    s, _ = screener(tmp_path, wait_s=0, timeout_s=60)
    s.ask("sid-1", "Aai", "dinner", "+919800000001")
    assert "Putting them through" in s.decide(1, "p")
    assert s.decide(1, "d") == "Already decided."
    answer = s.ask("sid-1", "Aai", "dinner", "+919800000001")
    assert answer["owner_decision"] == "put_through"
    assert "transfer_to_owner" in answer["instruction"]


def test_no_tap_times_out_to_a_message(tmp_path):
    s, _ = screener(tmp_path, wait_s=0, timeout_s=0)
    assert s.ask("sid-1", "Someone", "something", "")["owner_decision"] == "timeout"
    assert s.decide(1, "p").startswith("Too late")


def test_telegram_down_does_not_hold_the_caller(tmp_path):
    sessions = make_sessionmaker(f"sqlite:///{tmp_path}/s.db")
    s = Screener(sessions, send=lambda t, b: False, wait_s=5, timeout_s=60, sleep=lambda _: None)
    assert s.ask("sid-1", "X", "Y", "")["owner_decision"] == "timeout"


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
    notifier.mark_answered = lambda *a: None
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
    assert params["param"]["call_sid"] == "%(call_sid)s"
    assert params["param"]["caller_number"] == "%(caller_number)s"
    assert "{screening}" in p["agent_prompts"]["task_1"]["system_prompt"]
