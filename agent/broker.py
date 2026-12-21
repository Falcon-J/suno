"""The broker pilot agent (brief, "Bolna agent spec", 18 Dec 2026): a lead-taking Hinglish agent.

No live tools, no transfer and no caller lookup: the agent asks five questions, ends the call, and
the six "Lead" extractions below become the card in the Suno app (app/leads.py).

The pilot keeps the voice the agent already has on Bolna. `setup_agent update` in broker mode reads
the agent's current synthesizer and keeps it, so a push from this repo never changes the voice.
"""

import copy
from pathlib import Path
from typing import Any

PROMPT_PATH = Path(__file__).with_name("prompt_broker.md")
CATEGORY = "Lead"

WELCOME = (
    "Namaste, main Suno hoon, {broker_name} sir ki assistant. Sir abhi busy hain, phone nahi utha paaye. "
    "Aapki details le leti hoon, sir baad mein khud call karenge."
)

# Only used when creating a new agent with no voice set. Set TTS_* in .env to the pilot's female voice.
DEFAULT_SYNTHESIZER: dict[str, Any] = {
    "provider": "sarvam",
    "provider_config": {"model": "bulbul:v3", "voice": "Ashutosh", "voice_id": "ashutosh", "language": "hi"},
    "stream": True,
    "buffer_size": 200,
    "audio_format": "wav",
}

LEAD_DISPOSITIONS: list[dict[str, Any]] = [
    {
        "name": "caller_name",
        "category": CATEGORY,
        "question": (
            "The caller's name as they said it, in Latin script (transliterate Hindi, e.g. 'राकेश' -> 'Rakesh'). "
            "If they never gave one, return an empty string."
        ),
        "is_objective": False,
        "is_subjective": True,
        "subjective_type": "text",
    },
    {
        "name": "requirement",
        "category": CATEGORY,
        "question": (
            "What does the caller want? Buy if they want to buy, Rent if they want to rent, Sell if they want to "
            "sell a property of their own, Broker if they say they are a broker or a co-broker. Only pick Broker if "
            "they said so. If the call never got that far, return an empty string."
        ),
        "is_objective": True,
        "is_subjective": False,
        "objective_options": [
            {"value": "Buy", "condition": "Yield this value if the caller wants to buy a property."},
            {"value": "Rent", "condition": "Yield this value if the caller wants to rent a property."},
            {"value": "Sell", "condition": "Yield this value if the caller wants to sell a property of their own."},
            {
                "value": "Broker",
                "condition": "Yield this value if the caller said they are a broker or are calling about a co-broking deal.",
            },
        ],
    },
    {
        "name": "area",
        "category": CATEGORY,
        "question": (
            "The locality the caller named, as they said it, with no expansion or correction. Whitefield stays "
            "Whitefield, and Whitefield main road stays that. If none, return an empty string."
        ),
        "is_objective": False,
        "is_subjective": True,
        "subjective_type": "text",
    },
    {
        "name": "budget_or_price",
        "category": CATEGORY,
        "question": (
            "The budget for Buy and Rent, or the expected price for Sell. Keep the caller's own words and units: "
            "80 lakh, 1 crore, 80 lakh se 1 crore. Never convert, never round, never fill a range the caller did "
            "not give. If none, return an empty string."
        ),
        "is_objective": False,
        "is_subjective": True,
        "subjective_type": "text",
    },
    {
        "name": "callback_time",
        "category": CATEGORY,
        "question": (
            "The time the caller named for a callback, in their words: aaj shaam 7 baje ke baad, kal subah, Monday. "
            "If they named no time, return an empty string. Do not write a time the agent suggested but the caller "
            "did not accept."
        ),
        "is_objective": False,
        "is_subjective": True,
        "subjective_type": "text",
    },
    {
        "name": "card_outcome",
        "category": CATEGORY,
        "question": "Should this call become a lead card for the broker? Classify as Lead, Spam or No conversation.",
        "is_objective": True,
        "is_subjective": False,
        "objective_options": [
            {
                "value": "Lead",
                "condition": "Yield this value if a person gave a requirement or any detail, or asked to be called back.",
            },
            {"value": "Spam", "condition": "Yield this value if the caller was selling something to the broker."},
            {
                "value": "No conversation",
                "condition": "Yield this value if the caller never spoke or the call ended before the questions.",
            },
        ],
    },
]


def render_prompt(broker_name: str) -> str:
    return PROMPT_PATH.read_text().replace("{broker_name}", broker_name)


def current_synthesizer(agent: dict[str, Any] | None) -> dict[str, Any] | None:
    """The synthesizer block of an agent as Bolna returns it (GET /v2/agent/{id}), if it has one."""
    if not isinstance(agent, dict):
        return None
    cfg = agent.get("agent_config", agent)
    for task in cfg.get("tasks") or []:
        synth = (task.get("tools_config") or {}).get("synthesizer")
        if isinstance(synth, dict) and synth.get("provider"):
            return synth
    return None


def build_broker_payload(
    *,
    broker_name: str,
    public_base_url: str,
    webhook_token: str,
    telephony_provider: str = "plivo",
    synthesizer: dict[str, Any] | None = None,
) -> dict[str, Any]:
    base = public_base_url.rstrip("/")
    return {
        "agent_config": {
            "agent_name": f"Suno for {broker_name} (broker pilot)",
            "agent_welcome_message": WELCOME.replace("{broker_name}", broker_name),
            "webhook_url": f"{base}/webhooks/bolna?token={webhook_token}",
            "agent_type": "other",
            "tasks": [
                {
                    "task_type": "conversation",
                    "tools_config": {
                        "llm_agent": {
                            "agent_type": "simple_llm_agent",
                            "agent_flow_type": "streaming",
                            "llm_config": {
                                "provider": "openai",
                                "family": "openai",
                                "model": "gpt-4.1-mini",
                                "max_tokens": 120,
                                "temperature": 0.2,
                            },
                        },
                        "transcriber": {
                            "provider": "deepgram",
                            "model": "nova-3",
                            "language": "multi-hi",
                            "stream": True,
                            "encoding": "linear16",
                            "sampling_rate": 16000,
                            "endpointing": 400,
                        },
                        "synthesizer": copy.deepcopy(synthesizer or DEFAULT_SYNTHESIZER),
                        "input": {"provider": telephony_provider, "format": "wav"},
                        "output": {"provider": telephony_provider, "format": "wav"},
                        "api_tools": None,
                    },
                    "toolchain": {"execution": "parallel", "pipelines": [["transcriber", "llm", "synthesizer"]]},
                    # The brief's call limits, word for word.
                    "task_config": {
                        "call_terminate": 90,
                        "hangup_after_silence": 8,
                        "check_if_user_online": True,
                        "trigger_user_online_message_after": 3,
                        "number_of_words_for_interruption": 1,
                        "incremental_delay": 400,
                        "interruptible_hangup_message": False,
                        "call_hangup_message": "Thank you.",
                        "optimize_latency": True,
                        "hangup_after_LLMCall": True,
                        "call_cancellation_prompt": (
                            "End the call once the assistant has said its closing line (it ends with "
                            '"Thank you."), or the caller says goodbye.'
                        ),
                        "inbound_limit": -1,
                    },
                }
            ],
        },
        "agent_prompts": {"task_1": {"system_prompt": render_prompt(broker_name)}},
    }
