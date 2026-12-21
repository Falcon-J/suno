"""Broker pilot: the after-call lead card in the Suno app (brief, "Webhook contract", 18 Dec 2026).

The five calls from the brief's test script are replayed here as the webhooks Bolna would send for
them. What the agent says on the call can only be checked on a real call; these tests hold the card
side: which calls make a card, what it says, that it is pushed once, and that the buttons work.
"""

import json

from fastapi.testclient import TestClient

from agent.broker import LEAD_DISPOSITIONS, build_broker_payload, current_synthesizer
from agent.lint import check_tool_variables
from app.config import Settings
from app.db import make_sessionmaker
from app.leads import HINT, LeadCard, card_lines, format_number, parse_lead
from app.main import create_app
from app.push import Pusher
from tests.conftest import FakeNotifier
from tests.test_push import PHONE, FakeSend

AUTH = {"Authorization": "Bearer api-secret"}
HOOK = "/webhooks/bolna?token=hook-secret"
CALLER = "+919876543210"


def make(tmp_path, contacts):
    settings = Settings(
        _env_file=None,
        agent_mode="broker",
        owner_name="Omkar",
        webhook_token="hook-secret",
        api_token="api-secret",
        database_url=f"sqlite:///{tmp_path}/leads.db",
    )
    sessions = make_sessionmaker(settings.database_url)
    send = FakeSend()
    notifier = FakeNotifier()
    app = create_app(settings, notifier, contacts, sessions, pusher=Pusher(sessions, send=send))
    client = TestClient(app)
    client.post("/api/push/subscribe", headers=AUTH, json=PHONE)
    return client, send, notifier


def bolna(id_, lead=None, status="completed", duration=48, termination="", number=CALLER):
    """A Bolna execution payload, with the Lead extractions in Bolna's shape."""
    extracted = None
    if lead is not None:
        extracted = {
            "Lead": {
                k: ({"objective": v} if k in ("requirement", "card_outcome") else {"subjective": v})
                for k, v in lead.items()
            }
        }
    return {
        "id": id_,
        "status": status,
        "conversation_duration": duration,
        "termination_reason": termination,
        "transcript": "assistant: Namaste...",
        "telephony_data": {"from_number": number, "to_number": "+918000000000"},
        "extracted_data": extracted,
    }


def leads(client):
    return client.get("/api/leads", headers=AUTH).json()


def pushes(send):
    return [json.loads(c["data"]) for c in send.calls]


# ---------- the five test calls ----------


def test_call_1_clean_buy_lead(tmp_path, contacts):
    c, send, notifier = make(tmp_path, contacts)
    # Bolna posts call-disconnected first, with zeros. It must not make a card.
    c.post(HOOK, json=bolna("call-1", status="call-disconnected", duration=0))
    assert leads(c)["leads"] == [] and send.calls == []

    lead = {
        "caller_name": "Rakesh",
        "requirement": "Buy",
        "area": "Whitefield",
        "budget_or_price": "80 lakh - 1 crore",
        "callback_time": "aaj shaam 7 baje ke baad",
        "card_outcome": "Lead",
    }
    assert c.post(HOOK, json=bolna("call-1", lead)).json() == {"ok": True}

    card = leads(c)["leads"][0]
    assert card["title"] == "📞 Naya lead: Rakesh, Buy, Whitefield"
    assert card["lines"] == [
        "Naam: Rakesh",
        "Requirement: Buy",
        "Area: Whitefield",
        "Budget: 80 lakh - 1 crore",
        "Call back: aaj shaam 7 baje ke baad",
        "Number: +91 98765 43210",
    ]
    assert card["number"] == CALLER  # the caller's real number, from the payload, dialable from the card
    # Pushed to the phone straight away, first line as the notification title.
    msg = pushes(send)[0]
    assert msg == {"type": "lead", "id": "call-1", "title": card["title"], "body": "\n".join(card["lines"])}
    assert notifier.sent == []  # no Telegram in the pilot


def test_call_2_sell_labels_expected_price(tmp_path, contacts):
    c, _, _ = make(tmp_path, contacts)
    lead = {
        "caller_name": "",
        "requirement": "Sell",
        "area": "Sarjapur",
        "budget_or_price": "2 crore",
        "callback_time": "kal",
        "card_outcome": "Lead",
    }
    c.post(HOOK, json=bolna("call-2", lead))
    card = leads(c)["leads"][0]
    assert "Expected price: 2 crore" in card["lines"]
    assert not any(line.startswith("Budget") for line in card["lines"])
    assert "Requirement: Sell" in card["lines"] and "Naam: -" in card["lines"]


def test_call_3_spam_makes_no_card_and_one_log_row(tmp_path, contacts):
    c, send, _ = make(tmp_path, contacts)
    lead = {
        "caller_name": "",
        "requirement": "",
        "area": "",
        "budget_or_price": "",
        "callback_time": "",
        "card_outcome": "Spam",
    }
    c.post(HOOK, json=bolna("call-3", lead, duration=9))
    c.post(HOOK, json=bolna("call-3", lead, duration=9))  # Bolna's retry
    data = leads(c)
    assert data["leads"] == [] and send.calls == []
    assert data["no_card_24h"] == {"Spam": 1}


def test_call_4_machine_question_then_refusal(tmp_path, contacts):
    c, send, _ = make(tmp_path, contacts)
    lead = {
        "caller_name": "",
        "requirement": "",
        "area": "",
        "budget_or_price": "",
        "callback_time": "",
        "card_outcome": "Lead",
    }
    c.post(HOOK, json=bolna("call-4", lead, duration=20))
    card = leads(c)["leads"][0]
    assert card["title"] == "📞 Naya lead: -, -, -"
    assert card["lines"] == [
        "Naam: -",
        "Requirement: -",
        "Area: -",
        "Budget: -",
        "Call back: koi time nahi bataya",
        "Number: +91 98765 43210",
    ]
    assert len(send.calls) == 1


def test_call_5_co_broker(tmp_path, contacts):
    c, _, _ = make(tmp_path, contacts)
    lead = {
        "caller_name": "",
        "requirement": "Broker",
        "area": "Whitefield",
        "budget_or_price": "",
        "callback_time": "kal subah",
        "card_outcome": "Lead",
    }
    c.post(HOOK, json=bolna("call-5", lead))
    card = leads(c)["leads"][0]
    assert "Requirement: Broker" in card["lines"] and "Area: Whitefield" in card["lines"]
    assert "Call back: kal subah" in card["lines"] and "Budget: -" in card["lines"]


def test_five_calls_together_give_four_cards_and_never_two_for_one_call(tmp_path, contacts):
    """The brief's fail-all rules: one call never makes two cards, and the spam call makes none."""
    c, send, _ = make(tmp_path, contacts)
    empty = dict.fromkeys(("caller_name", "requirement", "area", "budget_or_price", "callback_time"), "")
    calls = {
        "call-1": {**empty, "caller_name": "Rakesh", "requirement": "Buy", "card_outcome": "Lead"},
        "call-2": {**empty, "requirement": "Sell", "card_outcome": "Lead"},
        "call-3": {**empty, "card_outcome": "Spam"},
        "call-4": {**empty, "card_outcome": "Lead"},
        "call-5": {**empty, "requirement": "Broker", "card_outcome": "Lead"},
    }
    for _ in range(3):  # every delivery retried
        for id_, lead in calls.items():
            c.post(HOOK, json=bolna(id_, lead))
    ids = [card["id"] for card in leads(c)["leads"]]
    assert sorted(ids) == ["call-1", "call-2", "call-4", "call-5"]
    assert sorted(m["id"] for m in pushes(send)) == sorted(ids)


# ---------- the rest of the webhook contract ----------


def test_unanswered_calls_make_no_card(tmp_path, contacts):
    c, send, _ = make(tmp_path, contacts)
    c.post(HOOK, json=bolna("a", {"card_outcome": "Lead"}, duration=0))
    c.post(HOOK, json=bolna("b", {"card_outcome": "Lead"}, termination="no-answer"))
    c.post(HOOK, json=bolna("c", {"caller_name": "", "card_outcome": "No conversation"}, duration=4))
    data = leads(c)
    assert data["leads"] == [] and send.calls == []
    assert data["no_card_24h"] == {"No conversation": 3}


def test_failed_extraction_still_sends_a_thin_card(tmp_path, contacts):
    c, send, _ = make(tmp_path, contacts)
    c.post(HOOK, json=bolna("x", None))
    card = leads(c)["leads"][0]
    assert card["title"] == "📞 Naya lead: -, -, -" and "Number: +91 98765 43210" in card["lines"]
    assert len(send.calls) == 1


def test_requirement_is_never_a_fifth_value(tmp_path, contacts):
    card = parse_lead(bolna("x", {"requirement": "Lease", "card_outcome": "Lead"}))
    assert card.requirement == ""
    assert parse_lead(bolna("x", {"requirement": "buy"})).requirement == "Buy"


def test_old_webhook_path_works_too(tmp_path, contacts):
    c, _, _ = make(tmp_path, contacts)
    c.post("/webhook?token=hook-secret", json=bolna("y", {"card_outcome": "Lead"}))
    assert len(leads(c)["leads"]) == 1


def test_webhook_needs_the_token(tmp_path, contacts):
    c, _, _ = make(tmp_path, contacts)
    assert c.post("/webhooks/bolna", json=bolna("z", {})).status_code == 401


# ---------- buttons ----------


def test_called_back_and_not_a_lead_in_the_app(tmp_path, contacts):
    c, _, _ = make(tmp_path, contacts)
    c.post(HOOK, json=bolna("call-1", {"caller_name": "Rakesh", "card_outcome": "Lead"}))
    r = c.post("/api/leads/call-1/cb", headers=AUTH)
    assert r.json()["status"] == "called_back"
    r = c.post("/api/leads/call-1/nl", headers=AUTH)  # a wrong tap can be fixed
    assert r.json()["status"] == "not_a_lead"
    assert leads(c)["leads"][0]["status"] == "not_a_lead"
    assert leads(c)["hint"] == HINT
    assert c.post("/api/leads/call-1/xx", headers=AUTH).status_code == 422
    assert c.post("/api/leads/nope/cb", headers=AUTH).status_code == 404
    assert c.post("/api/leads/call-1/cb").status_code == 401


def test_buttons_on_the_notification(tmp_path, contacts):
    c, _, _ = make(tmp_path, contacts)
    c.post(HOOK, json=bolna("call-1", {"card_outcome": "Lead"}))
    stranger = {"endpoint": "https://push.example.com/nope", "lead_id": "call-1", "action": "cb"}
    assert c.post("/push/lead", json=stranger).status_code == 401
    r = c.post("/push/lead", json={"endpoint": PHONE["endpoint"], "lead_id": "call-1", "action": "cb"})
    assert r.status_code == 200 and "Called back" in r.json()["toast"]
    assert leads(c)["leads"][0]["status"] == "called_back"


def test_spam_row_has_no_buttons(tmp_path, contacts):
    c, _, _ = make(tmp_path, contacts)
    c.post(HOOK, json=bolna("s", {"card_outcome": "Spam"}))
    assert c.post("/api/leads/s/cb", headers=AUTH).status_code == 404


def test_a_failed_push_is_retried_on_the_next_delivery(tmp_path, contacts):
    c, send, _ = make(tmp_path, contacts)
    send.fail_with = 500
    c.post(HOOK, json=bolna("r", {"card_outcome": "Lead"}))
    assert send.calls == [] and len(leads(c)["leads"]) == 1  # the card is in the app either way
    send.fail_with = 0
    c.post(HOOK, json=bolna("r", {"card_outcome": "Lead"}))
    assert len(send.calls) == 1


def test_settings_tell_the_app_it_is_the_broker_pilot(tmp_path, contacts):
    c, _, _ = make(tmp_path, contacts)
    assert c.get("/api/settings", headers=AUTH).json()["mode"] == "broker"


def test_screener_mode_is_unchanged(client, notifier):
    from tests.conftest import execution

    client.post("/webhook?token=hook-secret", json=execution())
    assert len(notifier.sent) == 1
    assert client.get("/api/leads", headers=AUTH).json()["leads"] == []


# ---------- card text ----------


def test_number_spacing():
    assert format_number("+919876543210") == "+91 98765 43210"
    assert format_number("9876543210") == "+91 98765 43210"
    assert format_number("+14155550100") == "+14155550100"
    assert format_number("XXXXXX3210") == "XXXXXX3210"  # masked: shown as the payload carries it
    assert format_number("") == "-"


def test_card_matches_the_brief_example():
    card = LeadCard(
        "e",
        "Lead",
        "+919876543210",
        "Rakesh Sharma",
        "Buy",
        "Whitefield",
        "80 lakh - 1 crore",
        "aaj shaam 7 baje ke baad",
    )
    assert card_lines(card) == [
        "📞 Naya lead: Rakesh Sharma, Buy, Whitefield",
        "Naam: Rakesh Sharma",
        "Requirement: Buy",
        "Area: Whitefield",
        "Budget: 80 lakh - 1 crore",
        "Call back: aaj shaam 7 baje ke baad",
        "Number: +91 98765 43210",
    ]


# ---------- agent ----------


def broker_payload(**kw):
    return build_broker_payload(broker_name="Omkar", public_base_url="https://suno.example/", webhook_token="w", **kw)


def test_broker_agent_follows_the_spec():
    p = broker_payload()
    cfg = p["agent_config"]
    assert cfg["webhook_url"] == "https://suno.example/webhooks/bolna?token=w"
    assert cfg["agent_welcome_message"].startswith("Namaste, main Suno hoon, Omkar sir ki assistant.")
    tc = cfg["tasks"][0]["task_config"]
    assert tc["call_terminate"] == 90 and tc["hangup_after_silence"] == 8
    assert tc["number_of_words_for_interruption"] == 1 and tc["trigger_user_online_message_after"] == 3
    assert tc["call_hangup_message"] == "Thank you."
    prompt = p["agent_prompts"]["task_1"]["system_prompt"]
    assert "{broker_name}" not in prompt and "Omkar sir" in prompt
    assert "bhej rahi hoon" in prompt  # female voice forms
    assert check_tool_variables(p) == []


def test_broker_update_keeps_the_current_voice():
    existing = {
        "agent_config": {
            "tasks": [
                {
                    "tools_config": {
                        "synthesizer": {"provider": "elevenlabs", "provider_config": {"voice_id": "female-1"}}
                    }
                }
            ]
        }
    }
    synth = broker_payload(synthesizer=current_synthesizer(existing))["agent_config"]["tasks"][0]["tools_config"][
        "synthesizer"
    ]
    assert synth["provider_config"]["voice_id"] == "female-1"
    assert current_synthesizer(None) is None


def test_lead_extractions_match_the_webhook():
    names = [d["name"] for d in LEAD_DISPOSITIONS]
    assert names == ["caller_name", "requirement", "area", "budget_or_price", "callback_time", "card_outcome"]
    assert {d["category"] for d in LEAD_DISPOSITIONS} == {"Lead"}
    req = next(d for d in LEAD_DISPOSITIONS if d["name"] == "requirement")
    assert [o["value"] for o in req["objective_options"]] == ["Buy", "Rent", "Sell", "Broker"]
