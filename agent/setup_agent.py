"""Create or update the Suno agent on Bolna from the config in this repo.

python -m agent.setup_agent show                 # print the payload, no API calls
python -m agent.setup_agent create               # POST /v2/agent + attach extractions
python -m agent.setup_agent update               # PUT /v2/agent/{BOLNA_AGENT_ID}
python -m agent.setup_agent numbers              # list your Bolna phone numbers
python -m agent.setup_agent link <phone_number_id>   # answer that number with Suno
python -m agent.setup_agent lead-extractions     # broker pilot: add the Lead extractions to BOLNA_AGENT_ID

With AGENT_MODE=broker in .env, these build the broker pilot agent (agent/broker.py) instead, with the
"Lead" extractions. `update` keeps the voice the agent already has on Bolna.
"""

import json
import sys

from agent.bolna import Bolna
from agent.broker import LEAD_DISPOSITIONS, build_broker_payload, current_synthesizer
from agent.config import build_agent_payload
from agent.extractions import DISPOSITIONS
from app.config import get_settings


def payload(existing_agent: dict | None = None) -> dict:
    s = get_settings()
    if s.broker_mode:
        return build_broker_payload(
            broker_name=s.owner_name,
            public_base_url=s.base_url,
            webhook_token=s.webhook_token,
            telephony_provider=s.telephony_provider,
            synthesizer=current_synthesizer(existing_agent),
        )
    missing = [n for n in ("owner_phone", "lookup_token", "webhook_token") if not getattr(s, n)]
    if missing:
        print(f"warning: {', '.join(m.upper() for m in missing)} not set in .env", file=sys.stderr)
    return build_agent_payload(
        owner_name=s.owner_name,
        owner_phone=s.owner_phone,
        public_base_url=s.base_url,
        lookup_token=s.lookup_token,
        webhook_token=s.webhook_token,
        telephony_provider=s.telephony_provider,
    )


def main(argv: list[str]) -> int:
    cmd = argv[1] if len(argv) > 1 else "show"
    s = get_settings()
    if cmd == "show":
        print(json.dumps(payload(), indent=2, ensure_ascii=False))
        return 0

    bolna = Bolna(s.bolna_api_key, s.bolna_base_url)
    if cmd == "create":
        res = bolna.create_agent(payload())
        agent_id = res.get("agent_id")
        print(f"created agent {agent_id} (state: {res.get('state')})")
        extractions = LEAD_DISPOSITIONS if s.broker_mode else DISPOSITIONS
        bolna.bulk_create_dispositions(agent_id, extractions)
        print(f"attached {len(extractions)} extractions")
        if s.broker_mode:
            print("note: set the pilot's female voice on this agent in Bolna; `update` keeps it from then on")
        print(f"\nAdd this to .env:\nBOLNA_AGENT_ID={agent_id}")
    elif cmd == "update":
        if not s.bolna_agent_id:
            print("BOLNA_AGENT_ID is not set", file=sys.stderr)
            return 1
        existing = bolna.get_agent(s.bolna_agent_id) if s.broker_mode else None
        bolna.update_agent(s.bolna_agent_id, payload(existing))
        print(f"updated agent {s.bolna_agent_id}")
    elif cmd == "lead-extractions":
        # Broker pilot: attach the six "Lead" extractions to an existing agent.
        bolna.bulk_create_dispositions(s.bolna_agent_id, LEAD_DISPOSITIONS)
        print(f"attached {len(LEAD_DISPOSITIONS)} Lead extractions to {s.bolna_agent_id}")
    elif cmd == "numbers":
        print(json.dumps(bolna.list_phone_numbers(), indent=2))
    elif cmd == "link" and len(argv) > 2:
        print(json.dumps(bolna.set_inbound_agent(s.bolna_agent_id, argv[2]), indent=2))
    else:
        print(__doc__)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
