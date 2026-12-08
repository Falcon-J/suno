"""Read one call the way you'd debug it: outcome, then latency per turn, then the transcript.

    python -m scripts.debug_call <execution_id>
    python -m scripts.debug_call --file saved_execution.json

Uses Bolna's GET /executions/{id}/debug bundle when available, falling back to GET /executions/{id}.
Thresholds follow Bolna's latency guide: LLM first token > 1000 ms and TTS first audio > 500 ms are slow.
"""

import argparse
import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

LLM_SLOW_MS = 1000
TTS_SLOW_MS = 500
STT_SLOW_MS = 100


@dataclass
class Turn:
    turn: int
    stt_ms: float | None
    llm_ttft_ms: float | None
    tts_ttfb_ms: float | None
    user_text: str

    @property
    def total_ms(self) -> float:
        return sum(x for x in (self.stt_ms, self.llm_ttft_ms, self.tts_ttfb_ms) if x)

    @property
    def flags(self) -> list[str]:
        out = []
        if self.stt_ms and self.stt_ms > STT_SLOW_MS:
            out.append("slow STT")
        if self.llm_ttft_ms and self.llm_ttft_ms > LLM_SLOW_MS:
            out.append("slow LLM")
        if self.tts_ttfb_ms and self.tts_ttfb_ms > TTS_SLOW_MS:
            out.append("slow TTS")
        return out


def _by_turn(rows: list[dict] | None) -> dict[int, dict]:
    return {int(r.get("turn", i + 1)): r for i, r in enumerate(rows or [])}


def turns_from_latency(latency: dict[str, Any]) -> list[Turn]:
    stt = _by_turn((latency.get("transcriber") or {}).get("turns"))
    llm = _by_turn((latency.get("llm") or {}).get("turns"))
    tts = _by_turn((latency.get("synthesizer") or {}).get("turns"))
    out = []
    for n in sorted(set(stt) | set(llm) | set(tts)):
        seqs = (stt.get(n) or {}).get("turn_latency") or []
        final = seqs[-1] if seqs else {}
        out.append(
            Turn(
                turn=n,
                stt_ms=final.get("audio_to_text_latency"),
                llm_ttft_ms=(llm.get(n) or {}).get("time_to_first_token"),
                tts_ttfb_ms=(tts.get(n) or {}).get("time_to_first_token"),
                user_text=str(final.get("text", "")),
            )
        )
    return out


def find_latency(bundle: dict[str, Any]) -> dict[str, Any]:
    """The debug bundle nests the execution; the plain execution has latency_data at the top."""
    for key in ("latency_data", "latency"):
        if isinstance(bundle.get(key), dict):
            return bundle[key]
    for value in bundle.values():
        if isinstance(value, dict):
            found = find_latency(value)
            if found:
                return found
    return {}


def report(bundle: dict[str, Any]) -> str:
    ex = bundle.get("execution", bundle)
    latency = find_latency(bundle)
    turns = turns_from_latency(latency)
    lines = [
        f"execution {ex.get('id')}  status={ex.get('status')}  termination={ex.get('termination_reason')}",
        f"time to first audio: {latency.get('time_to_first_audio', 'n/a')} ms",
        "",
        f"{'turn':>4} {'STT':>7} {'LLM':>7} {'TTS':>7} {'total':>7}  flags / caller said",
    ]
    for t in turns:
        fmt = lambda v: f"{v:7.0f}" if isinstance(v, (int, float)) else "      -"  # noqa: E731
        lines.append(
            f"{t.turn:>4} {fmt(t.stt_ms)} {fmt(t.llm_ttft_ms)} {fmt(t.tts_ttfb_ms)} {fmt(t.total_ms)}  {', '.join(t.flags) or ''} {t.user_text[:50]!r}"
        )
    if turns:
        worst = max(turns, key=lambda t: t.total_ms)
        lines += ["", f"slowest turn: {worst.turn} ({worst.total_ms:.0f} ms) {', '.join(worst.flags)}"]
    return "\n".join(lines)


def main() -> None:
    p = argparse.ArgumentParser()
    p.add_argument("execution_id", nargs="?")
    p.add_argument("--file")
    args = p.parse_args()
    if args.file:
        bundle = json.loads(Path(args.file).read_text())
    else:
        from agent.bolna import Bolna, BolnaError
        from app.config import get_settings

        s = get_settings()
        bolna = Bolna(s.bolna_api_key, s.bolna_base_url)
        try:
            bundle = bolna.get_execution_debug(args.execution_id)
        except BolnaError:
            bundle = bolna.get_execution(args.execution_id)
    print(report(bundle))


if __name__ == "__main__":
    main()
