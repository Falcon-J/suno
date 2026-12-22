# Suno as a Bolna template: "Personal call screener"

*Bolna speaks for businesses. Suno listens for you.*

## The idea

Every company is now putting voice agents on outbound calls: sales, collections, reminders, recruiters. All those calls land on a person's phone. Nobody builds the agent on the **receiving** end.

Suno is that agent. Calls you don't take are forwarded to it. It finds out who is calling and why, then asks you in the app, live: **Take it myself / Message / Decline**. You tap, and it acts. If you don't tap, it takes a message. Every call ends in a short summary, so nothing gets lost.

## Why it fits Bolna as a one-click template

Everything Suno needs already exists on Bolna. I built it only from public APIs:

| Suno needs | Bolna already has |
|---|---|
| Know the caller before saying hello | Inbound caller lookup (`ingest_source_config`) |
| Ask the owner mid-call | Custom functions (`custom_task`) |
| Put the call through | `transfer_call` |
| Structured summary | Extractions (dispositions) |
| Notify after the call | Execution webhooks |
| Hinglish | Deepgram nova-3 `multi-hi` + Sarvam Bulbul |
| Inbound line | `$5/month` numbers + `/inbound/setup` |

As a template, a user would:

1. Click **Use template: Personal call screener**.
2. Enter their phone number and turn on alerts.
3. Buy or link a number. Bolna shows the forwarding code to dial.

The only new piece on Bolna's side is a hosted version of the small backend in this repo: caller lookup, the `ask_owner` endpoint and the web app.

This opens a new segment for Bolna: individuals and small-business owners (doctors, brokers, founders) who get more calls than they can take. Each one is a recurring number rental plus minutes. It also works as a demo of the platform: "call my number and hear Bolna screen you" sells itself.

## What I learned building it (product feedback)

These came from real calls, found with `/executions/{id}/log`:

1. **`%(execution_id)s` fails custom functions.** The skills docs list `execution_id` as an auto-injected variable, but a custom function using it fails the whole tool call with `KeyError 'execution_id'`. `call_sid` works. Either fix the variable or the docs.
2. **Lookup variables only reach tool params if the prompt mentions them.** This is documented, but easy to miss. A warning on save ("param uses `%(x)s` but `{x}` isn't in the prompt") would prevent silent failures.
3. **No way to push a signal into a live call.** The owner's "take it myself" tap can only be honoured when the agent next calls a tool. A mid-call event API (`POST /executions/{id}/event` that the LLM sees as a message) would make human-in-the-loop agents first-class.
4. **Tool calls must answer within about 10 s.** That's fine, but a human decision takes longer. I used a 7 s long-poll, then "waiting", and the agent re-asks. A built-in "hold for async result" tool mode, with hold music or a filler line, would make this one setting.

5. **Few ways for an individual to get an Indian inbound number.** Plivo needs business documents. Vobiz numbers bought on Bolna accept an individual's PAN and Aadhaar, but every user still rents their own number. A pooled forwarding number would remove that step, and Bolna already owns the telephony relationships.

Suno already ships its side of 1 and 2: [`agent/lint.py`](../agent/lint.py) checks every tool variable before an agent is pushed, and in CI. That's the check I'd add to Bolna's save button.

## Engineering in this repo

- Agent as code: prompt, config, tools and extractions are pushed with the v2 API, so every change is a diff.
- Live screening inside the tool budget. The first decision wins (conditional `UPDATE`), a tap can't override a timeout, and "take it myself" can still override a message.
- Idempotent webhooks: dedupe on `(execution_id, status)`, safe when statuses arrive out of order, and one summary per call.
- Self-serve: people sign up on their phone, pick a number (one from the server, or one on their own Bolna account) and Suno builds and links their agent.
- Agent-to-agent evals: an LLM caller plays 11 personas against the real prompt, and an LLM judge grades each call.
- CI on every push, deployed on Render's free tier.

## Status

Verified on real phone calls on 8 Dec 2026, with the earlier Telegram version: Hinglish conversation, caller variables, the live card and the summaries. The self-serve app has not taken a real forwarded call yet. Live screening was debugged from a real call's raw log (bug 1 above).
