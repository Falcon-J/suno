from app.execution import parse_execution
from tests.conftest import execution


def test_parses_grouped_extractions():
    c = parse_execution(execution())
    assert (c.bucket, c.caller_name, c.caller_org, c.urgency) == ("message", "Riya", "TalentHub", "Medium")
    assert c.duration_s == 42 and c.from_number == "+919900000044"


def test_flat_legacy_extractions():
    c = parse_execution(execution(extracted_data={"call_bucket": "Ended", "caller_name": "Bot"}))
    assert c.bucket == "ended" and c.caller_name == "Bot"


def test_unclear_bucket_is_kept_as_message():
    c = parse_execution(execution(extracted_data={"Pickup": {"call_bucket": {"objective": "Unclear"}}}))
    assert c.bucket == "message"


def test_failed_transfer_is_not_put_through():
    c = parse_execution(execution(transfer_call_data={"status": "failed"}))
    assert c.transferred is False and c.bucket == "message"


def test_missing_everything_does_not_crash():
    c = parse_execution({"id": 7, "status": "queued", "extracted_data": None, "telephony_data": None})
    assert c.execution_id == "7" and c.bucket == ""
