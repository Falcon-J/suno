# Debugging a call

The order follows Bolna's debugging runbook: outcome, then transcript, then latency, then tools and data.

```bash
python -m scripts.debug_call <execution_id>
```

It pulls `GET /executions/{id}/debug` (falls back to `GET /executions/{id}`) and prints a per-turn table. Illustrative output:

```
execution 4f1c…  status=completed  termination=hangup_after_llm_call
time to first audio: 812 ms

turn     STT     LLM     TTS   total  flags / caller said
   1      24     690     310    1024   'hi this is riya from talenthub'
   2      31    1480     290    1801  slow LLM 'yeah after five works'
   3      22     640     280     942   'thanks bye'

slowest turn: 2 (1801 ms) slow LLM
```

Thresholds (from Bolna's latency guide): STT final transcript over 100 ms, LLM first token over 1000 ms, TTS first audio over 500 ms.

## Checklist for a bad call

1. **Outcome.** `status`, `termination_reason`, `telephony_data.hangup_by`. Did the call end on our closing line or on a timeout?
2. **Transcript.** Where did it go off course? Repeated caller lines mean the agent didn't hear them (endpointing, noise). A missing "putting you through" means the transfer tool wasn't picked.
3. **Latency.** Which component dominates the slowest turns? LLM: shorter prompt or a faster model. STT: check language setting (`multi-hi` for Hinglish). TTS: buffer size or voice.
4. **Tools.** `transfer_call_data.status`: did the transfer connect? If not, the owner didn't pick up and Pickup should have taken a message.
5. **Data.** `extracted_data`: does `call_bucket` match what happened? Run `python -m evals.run_evals executions` to compare Bolna's extraction with an independent judge on the last 20 calls.
6. **Our side.** `GET /calls` shows whether we stored the call and sent the summary (`notified`). App logs show `/lookup` hits per call.

## Findings log

> Fill in from real calls. One line each: symptom, evidence, fix, result.

| Date | Symptom | Evidence | Fix | Result |
|---|---|---|---|---|
| | | | | |
