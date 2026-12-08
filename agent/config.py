"""Suno's Bolna agent, as code.

`build_agent_payload()` returns the body for `POST /v2/agent` (create) or `PUT /v2/agent/{id}`
(full update). Keeping it in the repo means every prompt or setting change is a reviewable diff,
and the eval harness can test the exact prompt that goes live.
"""

from pathlib import Path
from typing import Any

PROMPT_PATH = Path(__file__).with_name("prompt.md")

WELCOME = (
    "{greeting}, I'm {owner_name}'s AI assistant, answering for them right now. Who's calling, and what's it about?"
)


def render_prompt(owner_name: str, prompt: str | None = None) -> str:
    """Fill in the owner's name now. Caller variables ({caller_name}, {relation}, {is_vip})
    stay as placeholders; Bolna fills them per call from our /lookup response."""
    text = prompt if prompt is not None else PROMPT_PATH.read_text()
    return text.replace("{owner_name}", owner_name)


def transfer_tool(owner_phone: str) -> tuple[dict[str, Any], dict[str, Any]]:
    """Bolna's built-in transfer_call tool: the carrier bridges the caller to the owner's phone."""
    tool = {
        "key": "transfer_call",
        "name": "transfer_to_owner",
        "description": (
            "Transfer the call to the owner's real phone. Use ONLY when the caller is on the VIP "
            "list and wants to talk, or when there is a real, time-critical emergency (family or "
            "medical emergency, bank or card fraud alert, delivery at the door needing the owner "
            "now). Never for sales, recruiters, appointments or anything that can wait."
        ),
        "parameters": {
            "type": "object",
            "required": ["call_sid"],
            "properties": {"call_sid": {"type": "string", "description": "Unique call id"}},
        },
        "pre_call_message": "Putting you through now, one moment.",
    }
    params = {
        "url": None,
        "method": "POST",
        "headers": {},
        "param": {"call_sid": "%(call_sid)s", "call_transfer_number": owner_phone},
    }
    return tool, params


def ask_owner_tool(base_url: str, token: str) -> tuple[dict[str, Any], dict[str, Any]]:
    """Custom function: Suno asks the owner on Telegram, mid-call, what to do with this caller.

    Our backend answers within ~7 s with the owner's decision or "waiting" (Bolna tools must
    answer within ~10 s), so Suno keeps the caller company and asks again.
    call_sid is a Bolna system variable. execution_id is not filled into custom function params
    (Bolna raises KeyError 'execution_id'), so it is declared as an LLM parameter: the model copies
    it from the call information Bolna puts in the prompt, and Bolna overwrites a wrong value with
    the real one. Verified live on execution 072ba389. caller_number is one of our /lookup variables
    and is only substituted because the prompt mentions {caller_number}.
    """
    tool = {
        "key": "custom_task",
        "name": "ask_owner",
        "description": (
            "Ask the owner, live, what to do with this caller. Use it when screening is 'on', once you "
            "know who is calling and why, and the caller is not blocked and not obvious spam or sales. "
            "Returns owner_decision (put_through, message, decline, timeout or waiting) and an instruction "
            "to follow. If it says waiting, call it again."
        ),
        "pre_call_message": "One moment, let me check if they're free.",
        "parameters": {
            "type": "object",
            "required": ["who", "about"],
            "properties": {
                "who": {"type": "string", "description": "Caller's name and organisation, in English letters"},
                "about": {"type": "string", "description": "Why they are calling, one short English sentence"},
                "execution_id": {
                    "type": "string",
                    "description": "The execution_id from the call information. Copy it exactly.",
                },
            },
        },
    }
    params = {
        "method": "POST",
        "url": f"{base_url}/tools/ask_owner?token={token}",
        "api_token": None,
        "headers": {"Content-Type": "application/json"},
        "param": {
            "who": "%(who)s",
            "about": "%(about)s",
            "call_sid": "%(call_sid)s",
            "caller_number": "%(caller_number)s",
            "execution_id": "%(execution_id)s",
        },
    }
    return tool, params


def build_agent_payload(
    *,
    owner_name: str,
    owner_phone: str,
    public_base_url: str,
    lookup_token: str,
    webhook_token: str,
    telephony_provider: str = "plivo",
) -> dict[str, Any]:
    base = public_base_url.rstrip("/")
    tool, params = transfer_tool(owner_phone)
    ask, ask_params = ask_owner_tool(base, webhook_token)
    welcome = WELCOME.replace("{owner_name}", owner_name)

    return {
        "agent_config": {
            "agent_name": f"Suno for {owner_name}",
            "agent_welcome_message": welcome,
            "webhook_url": f"{base}/webhook?token={webhook_token}",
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
                        # Indian callers mix Hindi and English; nova-3 "multi-hi" handles code-switching.
                        "transcriber": {
                            "provider": "deepgram",
                            "model": "nova-3",
                            "language": "multi-hi",
                            "stream": True,
                            "encoding": "linear16",
                            "sampling_rate": 16000,
                            "endpointing": 400,
                        },
                        "synthesizer": {
                            "provider": "sarvam",
                            "provider_config": {
                                "model": "bulbul:v3",
                                "voice": "Ashutosh",
                                "voice_id": "ashutosh",
                                "language": "hi",
                            },
                            "stream": True,
                            "buffer_size": 200,
                            "audio_format": "wav",
                        },
                        "input": {"provider": telephony_provider, "format": "wav"},
                        "output": {"provider": telephony_provider, "format": "wav"},
                        "api_tools": {
                            "tools": [tool, ask],
                            "tools_params": {tool["name"]: params, ask["name"]: ask_params},
                        },
                    },
                    "toolchain": {"execution": "parallel", "pipelines": [["transcriber", "llm", "synthesizer"]]},
                    "task_config": {
                        "call_terminate": 150,  # a screening call should never run past 2.5 minutes
                        "hangup_after_silence": 10,
                        "number_of_words_for_interruption": 2,
                        "incremental_delay": 300,
                        "optimize_latency": True,
                        "hangup_after_LLMCall": True,
                        "call_cancellation_prompt": (
                            "End the call once the assistant has said its closing line "
                            '("I\'ll pass it on" or "Have a good day"), or the caller says goodbye.'
                        ),
                        "inbound_limit": -1,
                    },
                }
            ],
            # Bolna calls GET {source_url}?contact_number=...&agent_id=...&execution_id=...
            "ingest_source_config": {
                "source_type": "api",
                "source_url": f"{base}/lookup",
                "source_auth_token": lookup_token,
            },
        },
        "agent_prompts": {"task_1": {"system_prompt": render_prompt(owner_name)}},
    }
