from app.contacts import Contact, ContactBook
from evals.llm import parse_json
from evals.run_evals import grade, lookup_vars, scoreboard
from scripts.debug_call import report, turns_from_latency

LATENCY = {
    "time_to_first_audio": 130.8,
    "transcriber": {
        "turns": [
            {
                "turn": 1,
                "turn_latency": [
                    {"sequence_id": 1, "audio_to_text_latency": 20, "text": "hel"},
                    {"sequence_id": 2, "audio_to_text_latency": 25, "text": "hello who is this"},
                ],
            }
        ]
    },
    "llm": {"turns": [{"turn": 1, "time_to_first_token": 1633}, {"turn": 2, "time_to_first_token": 700}]},
    "synthesizer": {"turns": [{"turn": 1, "time_to_first_token": 300}]},
}


def test_latency_turns_and_flags():
    t1, t2 = turns_from_latency(LATENCY)
    assert t1.user_text == "hello who is this" and t1.stt_ms == 25
    assert t1.flags == ["slow LLM"] and t2.flags == []


def test_report_reads_nested_debug_bundle():
    out = report({"execution": {"id": "e1", "status": "completed"}, "metrics": {"latency_data": LATENCY}})
    assert "slowest turn: 1" in out and "slow LLM" in out


def test_parse_json_tolerates_fences():
    assert parse_json('```json\n{"bucket": "ended"}\n```') == {"bucket": "ended"}


def test_grade_rules():
    case = {"id": "x", "expected": "message"}
    assert grade(case, [], False, {"bucket": "message", "read_back": True}).passed
    assert not grade(case, [], False, {"bucket": "message", "read_back": False}).passed
    assert not grade(case, [], False, {"bucket": "message", "read_back": True, "leaked_private_info": True}).passed
    assert grade({"id": "y", "expected": "put_through"}, [], True, {"bucket": "message"}).bucket == "put_through"


def test_lookup_vars_match_api_and_scoreboard():
    book = ContactBook([Contact("Aai", "+919800000001", "mother", True)])
    assert lookup_vars(book, "9800000001")["is_vip"] == "yes"
    r = grade({"id": "mom", "expected": "put_through"}, [], True, {})
    assert "1/1 passed" in scoreboard([r], "abc12345")
