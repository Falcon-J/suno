"""Turn a Bolna execution payload (webhook body or GET /executions/{id}) into a flat call summary.

The webhook and the executions API share one schema. Extraction results land in
`extracted_data`, grouped by category, each value shaped like
`{"objective": "...", "subjective": "...", "confidence": 0.9}`. We read it defensively, because
older agents and the dashboard's legacy extraction send flatter shapes.
"""

from dataclasses import dataclass, field
from typing import Any

TERMINAL_STATUSES = {
    "completed",
    "no-answer",
    "busy",
    "failed",
    "canceled",
    "stopped",
    "error",
    "balance-low",
}

BUCKETS = ("put_through", "message", "ended")


@dataclass
class CallSummary:
    execution_id: str
    status: str
    direction: str = ""  # inbound | outbound (a test call: Suno rang them)
    from_number: str = ""  # whoever Suno was talking to
    caller_name: str = ""
    caller_org: str = ""
    bucket: str = ""
    reason: str = ""
    details: str = ""
    unsure: str = ""
    urgency: str = ""
    callback_number: str = ""
    caller_is_ai: str = ""
    transferred: bool = False
    duration_s: int = 0
    transcript: str = ""
    recording_url: str = ""
    termination_reason: str = ""
    extras: dict[str, Any] = field(default_factory=dict)


def _flatten_extractions(data: Any) -> dict[str, Any]:
    """Collect {extraction_name: value} from any nesting of categories."""
    out: dict[str, Any] = {}
    if not isinstance(data, dict):
        return out
    for key, value in data.items():
        if isinstance(value, dict) and ({"objective", "subjective"} & value.keys()):
            out[key] = value
        elif isinstance(value, dict):
            out.update(_flatten_extractions(value))
        else:
            out[key] = value
    return out


def _value(raw: Any, prefer: str = "objective") -> str:
    if raw is None:
        return ""
    if isinstance(raw, dict):
        other = "subjective" if prefer == "objective" else "objective"
        for k in (prefer, other, "value", "answer"):
            v = raw.get(k)
            if v not in (None, ""):
                return str(v).strip()
        return ""
    return str(raw).strip()


def _normalize_bucket(raw: str, transferred: bool) -> str:
    if transferred:
        return "put_through"
    r = raw.lower().replace(" ", "_")
    if r.startswith("put") or "transfer" in r:
        return "put_through"
    if r.startswith("message") or "callback" in r:
        return "message"
    if r.startswith("end") or "spam" in r or "sales" in r:
        return "ended"
    return "message" if r else ""  # unclear calls are kept as messages so nothing gets lost


def parse_execution(payload: dict[str, Any]) -> CallSummary:
    tel = payload.get("telephony_data") or {}
    transfer = payload.get("transfer_call_data") or {}
    ex = _flatten_extractions(payload.get("extracted_data"))
    transferred = bool(transfer) and transfer.get("status") not in (None, "", "failed")

    try:
        duration = int(float(payload.get("conversation_duration") or tel.get("duration") or 0))
    except (TypeError, ValueError):
        duration = 0

    direction = str(tel.get("call_type") or "").lower()
    if direction not in ("inbound", "outbound"):
        direction = ""
    from_number = str(tel.get("from_number") or payload.get("user_number") or "")
    if direction == "outbound":
        from_number = str(tel.get("to_number") or payload.get("user_number") or "")

    return CallSummary(
        execution_id=str(payload.get("id") or payload.get("execution_id") or ""),
        status=str(payload.get("status") or ""),
        direction=direction,
        from_number=from_number,
        caller_name=_value(ex.get("caller_name"), "subjective"),
        caller_org=_value(ex.get("caller_org"), "subjective"),
        bucket=_normalize_bucket(_value(ex.get("call_bucket")), transferred),
        reason=_value(ex.get("reason"), "subjective"),
        details=_value(ex.get("details"), "subjective"),
        unsure=_value(ex.get("unsure"), "subjective"),
        urgency=_value(ex.get("urgency")),
        callback_number=_value(ex.get("callback_number"), "subjective"),
        caller_is_ai=_value(ex.get("caller_is_ai")),
        transferred=transferred,
        duration_s=duration,
        transcript=str(payload.get("transcript") or ""),
        recording_url=str(tel.get("recording_url") or ""),
        termination_reason=str(payload.get("termination_reason") or ""),
        extras={
            k: v
            for k, v in ex.items()
            if k
            not in {
                "caller_name",
                "caller_org",
                "call_bucket",
                "reason",
                "details",
                "unsure",
                "urgency",
                "callback_number",
                "caller_is_ai",
            }
        },
    )
