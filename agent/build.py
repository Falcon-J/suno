"""Builds the Bolna agent for one person, and pushes it to their Bolna account.

    python -m agent.build screener      # print the payload for a made-up person, no API calls
    python -m agent.build broker

The prompts live in prompt.md and prompt_broker.md, so every change is a reviewable diff.
"""

import json
import sys
from typing import Any

from agent.bolna import Bolna, BolnaError
from agent.broker import LEAD_DISPOSITIONS, build_broker_payload, current_synthesizer
from agent.config import build_agent_payload
from agent.extractions import DISPOSITIONS
from agent.lint import check_tool_variables

# Raise this when a prompt, tool or extraction changes. Agents made with an older one are updated
# the next time their owner changes a setting, or the server starts using their number.
AGENT_REV = 2

EXTRACTIONS = {"screener": DISPOSITIONS, "broker": LEAD_DISPOSITIONS}
OUR_NAMES = {d["name"] for group in EXTRACTIONS.values() for d in group}
OUR_CATEGORIES = {None, "", *(d["category"] for group in EXTRACTIONS.values() for d in group)}


def build_payload(
    *,
    kind: str,
    name: str,
    phone: str,
    base_url: str,
    hook_token: str,
    lookup_token: str,
    telephony_provider: str,
    synthesizer: dict[str, Any] | None = None,
) -> dict[str, Any]:
    if kind == "broker":
        return build_broker_payload(
            broker_name=name,
            public_base_url=base_url,
            webhook_token=hook_token,
            telephony_provider=telephony_provider,
            synthesizer=synthesizer,
        )
    payload = build_agent_payload(
        owner_name=name,
        owner_phone=phone,
        public_base_url=base_url,
        lookup_token=lookup_token,
        webhook_token=hook_token,
        telephony_provider=telephony_provider,
    )
    if synthesizer:
        payload["agent_config"]["tasks"][0]["tools_config"]["synthesizer"] = synthesizer
    problems = check_tool_variables(payload)
    if problems:  # would fail on a live call, so never push it
        raise ValueError("; ".join(problems))
    return payload


def push_agent(bolna: Bolna, agent_id: str, *, keep_voice: bool = True, **person: Any) -> str:
    """Create the agent, or update the one we have. Returns its id.

    `keep_voice` keeps whatever voice the agent has on Bolna, so a voice picked there survives.
    """
    existing = None
    if agent_id:
        try:
            existing = bolna.get_agent(agent_id)
        except BolnaError as err:
            if err.status != 404:
                raise
    if existing is None:
        return str(bolna.create_agent(build_payload(**person)).get("agent_id") or "")
    voice = current_synthesizer(existing) if keep_voice else None
    bolna.update_agent(agent_id, build_payload(**person, synthesizer=voice))
    return agent_id


def push_extractions(bolna: Bolna, agent_id: str, kind: str) -> None:
    """Swap our extractions for this kind's. Any others on the agent are left alone."""
    data = bolna.list_dispositions(agent_id) or []
    rows = data.get("data", data) if isinstance(data, dict) else data
    old = [
        r
        for r in rows
        if isinstance(r, dict) and r.get("id") and r.get("name") in OUR_NAMES and r.get("category") in OUR_CATEGORIES
    ]
    bolna.bulk_create_dispositions(agent_id, EXTRACTIONS[kind])
    for row in old:  # after the new ones are in, so a failure can't leave the agent with none
        bolna.delete_disposition(row["id"])


if __name__ == "__main__":
    demo = build_payload(
        kind=sys.argv[1] if len(sys.argv) > 1 else "screener",
        name="Asha",
        phone="+919800000000",
        base_url="https://suno.example.com",
        hook_token="hook",
        lookup_token="lookup",
        telephony_provider="plivo",
    )
    print(json.dumps(demo, indent=2, ensure_ascii=False))
