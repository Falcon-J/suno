from app.execution import CallSummary
from app.notify import format_summary


def call(**kw):
    base = {"execution_id": "e", "status": "completed", "from_number": "+919900000044", "bucket": "message"}
    return CallSummary(**{**base, **kw})


def test_message_without_callback_number_falls_back_to_caller_number():
    """The caller said 'call me on this number', so the extraction is empty."""
    text = format_summary(call(caller_name="Omkar", reason="Wants to talk about the demo.", duration_s=74))
    assert "Call back: <code>+919900000044</code> (same number)" in text
    assert "💬 Wants to talk about the demo." in text and "⏱ 1:14" in text


def test_message_with_no_reason_says_so():
    assert "No reason given" in format_summary(call(caller_name="Omkar"))


def test_different_callback_number_is_shown_plainly():
    text = format_summary(call(callback_number="+919800000000"))
    assert "Call back: <code>+919800000000</code>" in text and "same number" not in text


def test_screened_out_call_has_no_callback_line():
    text = format_summary(call(bucket="ended", reason="Selling insurance"))
    assert "Call back" not in text and "Screened out" in text


def test_low_urgency_is_hidden_and_caller_text_is_escaped():
    text = format_summary(call(urgency="Low", reason="<b>hi</b>"))
    assert "Urgency" not in text and "&lt;b&gt;hi&lt;/b&gt;" in text
