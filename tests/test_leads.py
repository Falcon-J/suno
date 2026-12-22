"""Property leads: the after-call card (brief, "Webhook contract", 18 Dec 2026).

The five calls from the brief's test script are replayed here as the webhooks Bolna would send for
them. What the agent says on the call can only be checked on a real call; these tests hold the card
side: which calls make a card, what it says, that it is pushed once, and that the buttons work.
"""

import pytest

from agent.broker import LEAD_DISPOSITIONS, build_broker_payload, current_synthesizer
from agent.lint import check_tool_variables
from app.leads import LeadCard, card_lines, format_number, parse_lead
from tests.conftest import OPERATOR, PHONE, World

HOOK = "/webhooks/bolna?token=hook-secret"
CALLER = "+919876543210"
EMPTY = dict.fromkeys(("caller_name", "requirement", "area", "budget_or_price", "callback_time"), "")


@pytest.fixture
def broker(tmp_path):
    w = World(f"sqlite:///{tmp_path}/leads.db", agent_mode="broker")
    w.do("/push/subscribe", PHONE)
    return w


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
        "telephony_data": {"call_type": "inbound", "from_number": number, "to_number": "+918000000000"},
        "extracted_data": extracted,
    }


# ---------- the five test calls ----------


def test_call_1_clean_buy_lead(broker):
    # Bolna posts call-disconnected first, with zeros. It must not make a card.
    broker.client.post(HOOK, json=bolna("call-1", status="call-disconnected", duration=0))
    assert broker.get("/inbox")["calls"] == [] and broker.push.sent == []
    lead = {
        "caller_name": "Rakesh",
        "requirement": "Buy",
        "area": "Whitefield",
        "budget_or_price": "80 lakh - 1 crore",
        "callback_time": "aaj shaam 7 baje ke baad",
        "card_outcome": "Lead",
    }
    assert broker.client.post(HOOK, json=bolna("call-1", lead)).json() == {"ok": True}

    # The push is the brief's card, word for word, with the first line as the title.
    (sent,) = broker.push.sent
    assert (sent["type"], sent["id"], sent["title"]) == ("lead", "call-1", "📞 Naya lead: Rakesh, Buy, Whitefield")
    assert sent["body"].split("\n") == [
        "Naam: Rakesh",
        "Requirement: Buy",
        "Area: Whitefield",
        "Budget: 80 lakh - 1 crore",
        "Call back: aaj shaam 7 baje ke baad",
        "Number: +91 98765 43210",
    ]
    (row,) = broker.get("/inbox")["calls"]
    assert (row["who"], row["label"], row["todo"], row["call_back"]) == ("Rakesh", "Lead", True, CALLER)
    assert row["line"] == "Buy, Whitefield, 80 lakh - 1 crore. Call back aaj shaam 7 baje ke baad."
    assert ["Budget", "80 lakh - 1 crore"] in broker.get("/calls/call-1")["facts"]


def test_call_2_sell_labels_expected_price(broker):
    lead = {**EMPTY, "requirement": "Sell", "area": "Sarjapur", "budget_or_price": "2 crore", "card_outcome": "Lead"}
    broker.client.post(HOOK, json=bolna("call-2", lead))
    body = broker.push.sent[0]["body"]
    assert "Expected price: 2 crore" in body and "Budget" not in body and "Naam: -" in body


def test_call_3_spam_makes_no_card_and_is_counted_once(broker):
    for _ in range(2):  # Bolna's retry
        broker.client.post(HOOK, json=bolna("call-3", {**EMPTY, "card_outcome": "Spam"}, duration=9))
    box = broker.get("/inbox")
    assert box["calls"] == [] and broker.push.sent == [] and box["no_card_24h"] == {"Spam": 1}


def test_call_4_machine_question_then_refusal(broker):
    broker.client.post(HOOK, json=bolna("call-4", {**EMPTY, "card_outcome": "Lead"}, duration=20))
    (sent,) = broker.push.sent
    assert sent["title"] == "📞 Naya lead: -, -, -" and "Call back: koi time nahi bataya" in sent["body"]
    assert broker.get("/inbox")["calls"][0]["who"] == "+91 98765 43210"


def test_call_5_co_broker(broker):
    lead = {
        **EMPTY,
        "requirement": "Broker",
        "area": "Whitefield",
        "callback_time": "kal subah",
        "card_outcome": "Lead",
    }
    broker.client.post(HOOK, json=bolna("call-5", lead))
    body = broker.push.sent[0]["body"]
    assert "Requirement: Broker" in body and "Call back: kal subah" in body and "Budget: -" in body


def test_five_calls_together_give_four_cards_and_never_two_for_one_call(broker):
    """The brief's fail-all rules: one call never makes two cards, and the spam call makes none."""
    outcomes = {"call-1": "Lead", "call-2": "Lead", "call-3": "Spam", "call-4": "Lead", "call-5": "Lead"}
    for _ in range(3):  # every delivery retried
        for id_, outcome in outcomes.items():
            broker.client.post(HOOK, json=bolna(id_, {**EMPTY, "card_outcome": outcome}))
    ids = ["call-1", "call-2", "call-4", "call-5"]
    assert sorted(c["id"] for c in broker.get("/inbox")["calls"]) == ids
    assert sorted(m["id"] for m in broker.push.sent) == ids


# ---------- the rest of the webhook contract ----------


def test_unanswered_calls_make_no_card(broker):
    broker.client.post(HOOK, json=bolna("a", {"card_outcome": "Lead"}, duration=0))
    broker.client.post(HOOK, json=bolna("b", {"card_outcome": "Lead"}, termination="no-answer"))
    broker.client.post(HOOK, json=bolna("c", {"card_outcome": "No conversation"}, duration=4))
    box = broker.get("/inbox")
    assert box["calls"] == [] and broker.push.sent == [] and box["no_card_24h"] == {"No conversation": 3}


def test_failed_extraction_still_sends_a_thin_card(broker):
    broker.client.post(HOOK, json=bolna("x", None))
    assert "Number: +91 98765 43210" in broker.push.sent[0]["body"]


def test_requirement_is_never_a_fifth_value():
    assert parse_lead(bolna("x", {"requirement": "Lease", "card_outcome": "Lead"})).requirement == ""
    assert parse_lead(bolna("x", {"requirement": "buy"})).requirement == "Buy"


def test_called_back_and_not_a_lead(broker):
    broker.client.post(HOOK, json=bolna("call-1", {"caller_name": "Rakesh", "card_outcome": "Lead"}))
    broker.do("/calls/call-1/called_back")
    r = broker.client.post(
        "/push/handled", json={"endpoint": PHONE["endpoint"], "id": "call-1", "action": "not_a_lead"}
    )  # a wrong tap can be fixed, from the notification too
    assert r.status_code == 200
    (row,) = broker.get("/inbox")["calls"]
    assert (row["label"], row["todo"]) == ("Not a lead", False)


def test_each_person_picks_their_own_kind(broker):
    """Leads for the operator, live screening for Asha, on one server."""
    asha = broker.sign_up(kind="screener")
    assert broker.get("/me", OPERATOR)["kind"] == "broker" and broker.get("/me", asha)["kind"] == "screener"


def test_number_spacing_and_dashes():
    assert format_number("9876543210") == format_number(CALLER) == "+91 98765 43210"
    assert format_number("") == "-" and format_number("+14155550123") == "+14155550123"
    assert card_lines(LeadCard("x", "Lead"))[0] == "📞 Naya lead: -, -, -"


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
