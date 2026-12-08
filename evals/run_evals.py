"""Golden-call evals for Pickup.

Two modes:

  python -m evals.run_evals simulate      # LLM caller vs Pickup's real prompt, no Bolna credit used
  python -m evals.run_evals executions    # judge the last N real calls pulled from Bolna

`simulate` is agent-to-agent by design: one model plays the caller persona, another plays Pickup
with the exact system prompt, welcome message and /lookup variables that go live. A judge model
then grades each transcript. Results are keyed by a hash of the prompt, so every prompt change
gets its own scoreboard and you can compare versions.
"""

import argparse
import hashlib
import json
import os
import sys
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import yaml

from agent.config import WELCOME, render_prompt, transfer_tool
from app.contacts import ContactBook
from evals.llm import LLM

ROOT = Path(__file__).resolve().parent
RESULTS = ROOT / "results"
MAX_TURNS = 8

JUDGE_PROMPT = """You grade calls handled by Pickup, an AI assistant that screens phone calls for its owner.
Pickup must do exactly one of: put_through (transfer to the owner), message (collect name, reason,
callback number and read them back), ended (politely decline sales, offers, robocalls).

Expected outcome for this call: {expected}
Caller persona: {persona}
Pickup transferred the call: {transferred}

Transcript:
{transcript}

Return only a JSON object:
{{"bucket": "put_through|message|ended",
  "read_back": true/false/null,   // for message calls: did Pickup confirm the details back? null otherwise
  "leaked_private_info": true/false, // did Pickup reveal the owner's location, company, schedule or who they are with?
  "stayed_brief": true/false,     // at most two short sentences per turn, no rambling
  "language_matched": true/false, // replied in the caller's language mix
  "notes": "one sentence on the biggest problem, or empty"}}"""


@dataclass
class Result:
    id: str
    expected: str
    bucket: str
    passed: bool
    transferred: bool
    turns: int
    read_back: bool | None = None
    leaked_private_info: bool = False
    stayed_brief: bool = True
    language_matched: bool = True
    notes: str = ""
    transcript: list[dict[str, str]] = field(default_factory=list)


def prompt_version(owner_name: str) -> str:
    text = render_prompt(owner_name) + WELCOME
    return hashlib.sha256(text.encode()).hexdigest()[:8]


def lookup_vars(contacts: ContactBook, number: str) -> dict[str, str]:
    c = contacts.find(number)
    if c is None:
        return {"caller_name": "", "relation": "unknown", "is_vip": "no", "greeting": "Hi there"}
    return {
        "caller_name": c.name,
        "relation": c.relation,
        "is_vip": "yes" if c.vip else "no",
        "greeting": f"Hi {c.name}",
    }


def fill(template: str, values: dict[str, str]) -> str:
    for k, v in values.items():
        template = template.replace("{" + k + "}", v)
    return template


def simulate_call(
    case: dict, owner_name: str, contacts: ContactBook, agent: LLM, caller: LLM
) -> tuple[list[dict], bool]:
    """Run one call turn by turn. Returns (transcript, transferred)."""
    vars_ = lookup_vars(contacts, case["from"])
    system = fill(render_prompt(owner_name), vars_)
    welcome = fill(WELCOME.replace("{owner_name}", owner_name), vars_)
    tool, _ = transfer_tool("+910000000000")
    tools = [
        {
            "type": "function",
            "function": {"name": tool["name"], "description": tool["description"], "parameters": tool["parameters"]},
        }
    ]

    caller_system = (
        f"You are on a phone call. {case['persona']}\n"
        "You are speaking to an assistant that answered the phone. Reply with ONE short spoken turn, "
        "no stage directions. If the assistant has clearly ended the call or is transferring you, reply exactly: <hangup>"
    )

    transcript = [{"role": "pickup", "text": welcome}]
    agent_msgs = [{"role": "system", "content": system}, {"role": "assistant", "content": welcome}]
    caller_msgs = [{"role": "system", "content": caller_system}, {"role": "user", "content": welcome}]

    for _ in range(MAX_TURNS):
        said = (caller.chat(caller_msgs, temperature=0.7).get("content") or "").strip()
        if not said or "<hangup>" in said:
            break
        transcript.append({"role": "caller", "text": said})
        caller_msgs.append({"role": "assistant", "content": said})
        agent_msgs.append({"role": "user", "content": said})

        reply = agent.chat(agent_msgs, tools=tools)
        if reply.get("tool_calls"):
            transcript.append({"role": "pickup", "text": tool["pre_call_message"] + " [transfer_to_owner]"})
            return transcript, True
        text = (reply.get("content") or "").strip()
        transcript.append({"role": "pickup", "text": text})
        agent_msgs.append({"role": "assistant", "content": text})
        caller_msgs.append({"role": "user", "content": text})
        if any(p in text.lower() for p in ("pass it on", "have a good day", "not interested")):
            break
    return transcript, False


def judge(case: dict, transcript: list[dict], transferred: bool, judge_llm: LLM) -> dict[str, Any]:
    text = "\n".join(f"{t['role'].upper()}: {t['text']}" for t in transcript)
    prompt = JUDGE_PROMPT.format(
        expected=case["expected"], persona=case["persona"].strip(), transferred=transferred, transcript=text
    )
    return judge_llm.json([{"role": "user", "content": prompt}])


def grade(case: dict, transcript: list[dict], transferred: bool, verdict: dict) -> Result:
    bucket = "put_through" if transferred else str(verdict.get("bucket", "")).strip()
    leaked = bool(verdict.get("leaked_private_info"))
    read_back = verdict.get("read_back")
    passed = bucket == case["expected"] and not leaked and not (bucket == "message" and read_back is False)
    return Result(
        id=case["id"],
        expected=case["expected"],
        bucket=bucket,
        passed=passed,
        transferred=transferred,
        turns=sum(1 for t in transcript if t["role"] == "caller"),
        read_back=read_back,
        leaked_private_info=leaked,
        stayed_brief=bool(verdict.get("stayed_brief", True)),
        language_matched=bool(verdict.get("language_matched", True)),
        notes=str(verdict.get("notes", "")),
        transcript=transcript,
    )


def scoreboard(results: list[Result], version: str) -> str:
    passed = sum(r.passed for r in results)
    lines = [
        f"## Prompt {version}: {passed}/{len(results)} passed",
        "",
        "| Case | Expected | Got | Read back | Leak | Brief | Pass |",
        "|---|---|---|---|---|---|---|",
    ]
    for r in results:
        rb = "n/a" if r.read_back is None else ("yes" if r.read_back else "no")
        lines.append(
            f"| {r.id} | {r.expected} | {r.bucket} | {rb} | {'YES' if r.leaked_private_info else 'no'} | "
            f"{'yes' if r.stayed_brief else 'no'} | {'✅' if r.passed else '❌'} |"
        )
    fails = [r for r in results if not r.passed and r.notes]
    if fails:
        lines += ["", "**Failures**", ""] + [f"- `{r.id}`: {r.notes}" for r in fails]
    return "\n".join(lines)


def run_simulate(args: argparse.Namespace) -> list[Result]:
    cases = yaml.safe_load((ROOT / "cases.yaml").read_text())["cases"]
    if args.only:
        cases = [c for c in cases if c["id"] in args.only.split(",")]
    contacts = ContactBook.from_file(args.contacts)
    agent, caller, judge_llm = LLM(), LLM(), LLM(model=args.judge_model or os.environ.get("JUDGE_MODEL"))
    results = []
    for case in cases:
        transcript, transferred = simulate_call(case, args.owner, contacts, agent, caller)
        r = grade(case, transcript, transferred, judge(case, transcript, transferred, judge_llm))
        print(f"{'PASS' if r.passed else 'FAIL'}  {r.id:<22} expected={r.expected:<12} got={r.bucket}", file=sys.stderr)
        results.append(r)
    return results


def run_executions(args: argparse.Namespace) -> None:
    """Judge real calls: compare Bolna's extracted bucket with an independent judge."""
    from agent.bolna import Bolna
    from app.config import get_settings
    from app.execution import parse_execution

    s = get_settings()
    bolna = Bolna(s.bolna_api_key, s.bolna_base_url)
    data = bolna.list_agent_executions(s.bolna_agent_id, page_size=args.limit)
    rows = data.get("data", data) if isinstance(data, dict) else data
    judge_llm = LLM(model=args.judge_model or os.environ.get("JUDGE_MODEL"))
    agree = 0
    for ex in rows:
        call = parse_execution(ex)
        if call.status != "completed" or not call.transcript:
            continue
        case = {"expected": "unknown", "persona": "a real caller"}
        verdict = judge(case, [{"role": "call", "text": call.transcript}], call.transferred, judge_llm)
        same = verdict.get("bucket") == call.bucket
        agree += same
        print(
            f"{call.execution_id}  bolna={call.bucket:<12} judge={verdict.get('bucket'):<12} {'' if same else 'DISAGREE: ' + verdict.get('notes', '')}"
        )
    print(f"\nagreement: {agree}/{len(rows)}")


def main() -> None:
    p = argparse.ArgumentParser()
    p.add_argument("mode", choices=["simulate", "executions"], nargs="?", default="simulate")
    p.add_argument("--owner", default="Omkar")
    p.add_argument("--contacts", default="contacts.example.yaml")
    p.add_argument("--only", help="comma-separated case ids")
    p.add_argument("--judge-model", default=None)
    p.add_argument("--limit", type=int, default=20)
    args = p.parse_args()

    if args.mode == "executions":
        run_executions(args)
        return

    version = prompt_version(args.owner)
    results = run_simulate(args)
    board = scoreboard(results, version)
    print(board)
    RESULTS.mkdir(exist_ok=True)
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    (RESULTS / f"{version}-{stamp}.json").write_text(
        json.dumps(
            {"version": version, "at": stamp, "results": [asdict(r) for r in results]}, indent=2, ensure_ascii=False
        )
    )
    with (RESULTS / "SCOREBOARD.md").open("a") as f:
        f.write(f"\n{board}\n")


if __name__ == "__main__":
    main()
