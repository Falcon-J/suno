"""Talking to Suno in the app: what it does, that it can be undone, and that it asks instead of guessing."""

import pytest

from app.chat import Known, understand
from tests.conftest import HOOK, execution

LOOKUP = {"Authorization": "Bearer lookup-secret"}
PEOPLE = [
    Known("Rakesh Kumar", "+919876555510", "", "c1"),
    Known("Aai", "+919800055501", "vip"),
    Known("Card Shop", "+911400055577", "blocked"),
]


def said(text, people=PEOPLE, questions=(), waiting=()):
    return understand(text, people=people, questions=list(questions), waiting=list(waiting))


@pytest.mark.parametrize(
    "text,change",
    [
        ("Ask which floor?", {"set": {"questions": ["which floor?"]}}),
        ("please ask callers if they need a {loan}", {"set": {"questions": ["if they need a loan"]}}),
        ("block rakesh", {"person": {"number": "+919876555510", "name": "Rakesh Kumar", "kind": "blocked"}}),
        ("Block 98765 00001", {"person": {"number": "+919876500001", "name": "", "kind": "blocked"}}),
        ("unblock card shop", {"person": {"number": "+911400055577", "kind": ""}}),
        ("Rakesh is important", {"person": {"number": "+919876555510", "name": "Rakesh Kumar", "kind": "vip"}}),
        ("aai is not important", {"person": {"number": "+919800055501", "kind": ""}}),
        ("quiet hours on", {"set": {"quiet_hours": "22:00-07:00"}}),
        ("quiet from 11:30 pm to 6 am", {"set": {"quiet_hours": "23:30-06:00"}}),
        ("quiet hours off", {"set": {"quiet_hours": ""}}),
        ("Pause", {"paused": True}),
        ("resume", {"paused": False}),
        ("I called Rakesh back", {"handled": {"id": "c1", "to": "called_back"}}),
    ],
)
def test_what_it_understands(text, change):
    assert said(text).change == change


@pytest.mark.parametrize(
    "text,words",
    [
        ("block Suresh", "don't know who"),
        ("block", "don't know who"),
        ("quiet from 10 to 7", "didn't get the times"),
        ("quiet from 25:00 to 07:00", "didn't get the times"),
        ("unblock Aai", "isn't blocked"),
        ("stop calls from Rakesh", "waiting"),  # not a pause
        ("make me a sandwich", "I can ask callers"),
        ("ask {}", "I can ask callers"),
        ("<b>hi</b>", "I can ask callers"),
    ],
)
def test_when_unsure_it_says_so_and_changes_nothing(text, words):
    r = said(text)
    assert words in r.text and not r.change


def test_two_people_with_one_name_are_told_apart_by_number():
    two = [Known("Rakesh", "+919876555510"), Known("Rakesh", "+919876555511")]
    r = said("block Rakesh", two)
    assert "+919876555510 or +919876555511" in r.text and not r.change


def test_questions_have_a_limit_and_no_repeats():
    assert "already" in said("ask which floor", questions=["Which floor"]).text
    assert "at most" in said("ask six", questions=list("12345")).text
    assert said("don't ask which floor", questions=["Which floor?", "budget"]).change == {
        "set": {"questions": ["budget"]}
    }


def test_who_called():
    assert said("who called?").text == "Nobody is waiting for a call back."
    assert said("who called?", waiting=["Rakesh", "Meena"]).text == "Rakesh and Meena are waiting for a call back."


def test_a_question_reaches_the_next_call_and_can_be_undone(world):
    r = world.do("/chat", {"text": "Ask which area they want"}).json()
    assert r == {"reply": "Done. I'll ask that from the next call.", "changed": True}
    assert world.client.get("/lookup", headers=LOOKUP).json()["questions"] == "which area they want"
    you, suno = world.get("/inbox")["chat"]
    assert (you["role"], suno["role"], suno["undo"]) == ("you", "suno", True)
    assert world.do(f"/chat/{suno['id']}/undo").status_code == 200
    assert world.get("/me")["questions"] == []
    assert world.get("/inbox")["chat"][1]["text"].endswith("Undone.")
    assert world.do(f"/chat/{suno['id']}/undo").status_code == 404


def test_block_from_the_chat_and_undo_puts_back_what_was_there(world):
    world.do("/people", {"number": "9900000044", "name": "Riya T", "kind": "vip"})
    world.do("/chat", {"text": "block riya t"})
    assert world.get("/people")[0]["kind"] == "blocked"
    world.do(f"/chat/{world.get('/inbox')['chat'][-1]['id']}/undo")
    assert world.get("/people") == [{"number": "+919900000044", "name": "Riya T", "kind": "vip"}]


def test_marking_a_call_can_be_undone_and_reopened(world):
    world.client.post(HOOK, json=execution())
    world.do("/calls/exec-1/messaged")
    inbox = world.get("/inbox")
    assert inbox["calls"][0]["label"] == "Messaged" and inbox["chat"][-1]["undo"]
    world.do(f"/chat/{inbox['chat'][-1]['id']}/undo")
    assert world.get("/inbox")["calls"][0]["todo"] is True
    world.do("/chat", {"text": "I called Riya"})
    assert world.get("/inbox")["calls"][0]["label"] == "Called back"
    world.do("/calls/exec-1/reopen")
    assert world.get("/inbox")["calls"][0]["todo"] is True


def test_suggests_a_repeat_caller_once(world):
    world.client.post(HOOK, json=execution())
    assert world.get("/inbox")["offer"] is None
    world.client.post(HOOK, json=execution(id_="exec-2"))
    offer = world.get("/inbox")["offer"]
    assert "Riya has called 2 times" in offer["text"]
    world.do("/offer", {"number": offer["number"], "yes": False})
    assert world.get("/inbox")["offer"] is None and world.get("/people") == []


def test_saying_yes_to_the_suggestion_marks_them_important(world):
    for i in "ab":
        world.client.post(HOOK, json=execution(id_=i))
    world.do("/offer", {"number": world.get("/inbox")["offer"]["number"], "yes": True})
    assert world.get("/people") == [{"number": "+919900000044", "name": "Riya", "kind": "vip"}]
    assert world.get("/inbox")["offer"] is None


def test_answers_and_doubts_are_on_the_note(world):
    body = execution()
    body["extracted_data"]["Suno"] |= {
        "details": {"subjective": "Call after 5 pm."},
        "unsure": {"subjective": "Not sure I caught the company."},
    }
    world.client.post(HOOK, json=body)
    (call,) = world.get("/inbox")["calls"]
    assert call["line"].endswith("before Friday. Call after 5 pm.") and call["unsure"].startswith("Not sure")


def test_a_call_in_progress_shows_and_its_words_can_be_read(world):
    world.client.post(HOOK, json=execution("in-progress"))
    assert world.get("/inbox")["on_call"] == {"id": "exec-1"}
    world.pool.live["exec-1"] = {"transcript": "user: hello"}
    assert world.get("/calls/exec-1/words") == {"transcript": "user: hello"}
    world.client.post(HOOK, json=execution())
    assert world.get("/inbox")["on_call"] is None


def test_the_chat_belongs_to_one_person(world):
    world.do("/chat", {"text": "ask which floor"})
    line = world.get("/inbox")["chat"][-1]
    asha = world.sign_up()
    assert world.get("/inbox", asha)["chat"] == []
    assert world.do(f"/chat/{line['id']}/undo", who=asha).status_code == 404
