"""Agent-to-agent experiment: a Bolna *outbound* agent calls Pickup's number.

This is the situation Pickup exists for (an AI agent calling a person) and a situation Bolna's own
customers will hit more often (their outbound agents reaching an AI screener). See
docs/agent-to-agent.md for what to look for.

    python -m scripts.agent_to_agent create              # create the caller agent once
    python -m scripts.agent_to_agent call <caller_agent_id> <pickup_number> [scenario]
    python -m scripts.agent_to_agent report <execution_id_of_caller> <execution_id_of_pickup>

Each call is a real call and uses Bolna credit (roughly 2 x 6 cents a minute: both sides bill).
"""

import json
import sys

from agent.bolna import Bolna
from app.config import get_settings
from app.execution import parse_execution
from scripts.debug_call import report

SCENARIOS = {
    "clinic": "You are Maya, an AI assistant for Dr. Mehta's Dental Clinic. Confirm the patient's appointment on Friday at 11 AM. If someone other than the patient answers, leave a short message with the clinic's number +91 80000 00010.",
    "sales": "You are Arjun, an AI sales agent for SunBright Solar. Offer a free rooftop solar assessment. If declined, try once more, then end politely.",
}


def caller_payload(scenario: str, provider: str) -> dict:
    return {
        "agent_config": {
            "agent_name": f"A2A test caller ({scenario})",
            "agent_welcome_message": "Hello!",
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
                                "temperature": 0.3,
                            },
                        },
                        "transcriber": {
                            "provider": "deepgram",
                            "model": "nova-3",
                            "language": "en",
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
                                "language": "en",
                            },
                            "stream": True,
                            "buffer_size": 200,
                            "audio_format": "wav",
                        },
                        "input": {"provider": provider, "format": "wav"},
                        "output": {"provider": provider, "format": "wav"},
                    },
                    "toolchain": {"execution": "parallel", "pipelines": [["transcriber", "llm", "synthesizer"]]},
                    "task_config": {
                        "call_terminate": 150,
                        "hangup_after_silence": 10,
                        "hangup_after_LLMCall": True,
                        "voicemail": True,
                    },
                }
            ],
        },
        "agent_prompts": {"task_1": {"system_prompt": "{scenario_prompt}\nSpeak in short sentences."}},
    }


def main(argv: list[str]) -> int:
    if len(argv) < 2 or argv[1] not in ("create", "call", "report"):
        print(__doc__)
        return 1
    s = get_settings()
    bolna = Bolna(s.bolna_api_key, s.bolna_base_url)
    if len(argv) >= 2 and argv[1] == "create":
        res = bolna.create_agent(caller_payload("generic", s.telephony_provider))
        print(f"caller agent: {res.get('agent_id')}")
    elif len(argv) >= 4 and argv[1] == "call":
        scenario = argv[4] if len(argv) > 4 else "clinic"
        res = bolna.make_call(argv[2], argv[3], user_data={"scenario_prompt": SCENARIOS[scenario]})
        print(json.dumps(res, indent=2))
    elif len(argv) >= 4 and argv[1] == "report":
        for label, ex_id in (("CALLER (Bolna outbound agent)", argv[2]), ("PICKUP (screener)", argv[3])):
            ex = bolna.get_execution(ex_id)
            call = parse_execution(ex)
            print(f"\n=== {label} ===")
            print(
                f"answered_by_voice_mail={ex.get('answered_by_voice_mail')}  hangup_by={(ex.get('telephony_data') or {}).get('hangup_by')}  bucket={call.bucket or '-'}"
            )
            print(report(ex))
            print("\n" + (call.transcript or "(no transcript)"))
    else:
        print(__doc__)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
