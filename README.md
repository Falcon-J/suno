# Suno

*Bolna speaks for businesses. Suno listens for you.*

**An AI that answers the calls you miss, built on [Bolna](https://www.bolna.ai).** "Suno" is Hindi for "listen". It finds out who is calling and why, asks you on your phone if you want the call, and leaves you a short summary. It speaks English, Hindi and Hinglish.

## Use it

Open the app on your phone and say hello. It is one chat, and Suno sets itself up in it:

1. **Your name and mobile.** No password: the phone you sign up on stays signed in.
2. **Suno's number.** Use an invite and get one, or [bring your own](#bring-your-own-number).
3. **One code to dial.** It forwards the calls you miss. Your phone still rings first.
4. **A check.** Suno rings you, you leave it, and that missed call reaching Suno proves the forwarding works.

**The forwarding code** is `**004*<Suno's number>#`. It covers busy or declined, unanswered and unreachable, on Airtel, Jio, Vi and BSNL. `##004#` turns it off. On Android the app opens the dialer with it filled in. iPhones block links with forwarding codes, so there you copy and paste it.

After that, every call Suno answers is a note in the chat, with **Call back** and **WhatsApp**. When a caller is waiting, the card comes to you with a countdown. You can type to Suno too:

| Say | What happens |
|---|---|
| "ask which area they want" | Suno asks callers that from the next call, up to five questions |
| "block Rakesh", "Aai is important" | Blocked callers are turned away. Important ones always reach you live, except in quiet hours |
| "quiet from 10 pm to 7 am" | Messages without ringing you |
| "pause", "resume" | Nobody answers Suno's number until you resume. The number stays yours |
| "who called?", "I called Rakesh" | Who is waiting, and marking them done |

Every change has **Undo**. These are plain rules in [`app/chat.py`](app/chat.py), not a model, so Suno says when it didn't understand. Tap Suno's picture for the same things as switches and lists, plus dark mode, colour, alerts and your account.

Add another phone with a one-time code from Suno's page. If you lose your only phone, whoever runs the server can't sign you back in yet.

### Bring your own number

Sign in at [Bolna](https://platform.bolna.ai), create an API key and paste it under **Use my own number**. Suno lists the numbers it can use:

- numbers you bought on Bolna
- numbers from a Plivo, Exotel, Twilio or Vobiz account you connected to Bolna

Pick one. Suno creates its agent on your Bolna account and links the number. You pay Bolna for the calls. If another agent answers that number now, Suno asks before replacing it. Numbers on a SIP trunk are not listed.

## What Suno does with a call

**Normally**, Suno gets the name and reason, says "one moment", and your phone shows a card for 25 seconds: **Take it**, **Get a message** or **Decline**. No tap means it takes a message. Blocked numbers, obvious spam and quiet hours are handled without asking. The note afterwards says what Suno isn't sure it heard.

If you tap **Take it** and don't pick up, your phone forwards that call back to Suno. Suno notices, and takes a message instead of ringing you again.

**With "Take property leads" on**, Suno asks for name, requirement, area, budget and when to call back, in Hinglish, in about a minute. After the call you get a lead card with **Called back** and **Not a lead**.

## Status

| | |
|---|---|
| Hinglish call, live card, take a message, decline | Worked on real calls on 8 Dec 2026, with the earlier Telegram version |
| Chat, sign-up, own number, invites, forwarding check, app | Automated tests and a phone-sized browser run against a fake Bolna |
| Linking a real number, a real forwarded call, the forwarding check, a transfer that comes back, words while a call is going, caller ID on Jio, Airtel and Vi, alerts on real phones | **Not tested yet** |

Check on your first forwarded call that the summary shows the caller's number and not yours. Recognising people depends on it, and some carriers may replace it. Suno's number page says so when that happens.

## Run a server

```bash
cp .env.example .env
pip install -r requirements-dev.txt
pytest
uvicorn app.main:get_app --factory --reload
```

To put it online for free:

1. Deploy with [`render.yaml`](render.yaml) on Render, or `docker compose up` anywhere.
2. Set `DATABASE_URL` to a free Neon or Supabase Postgres. On Render's free disk, accounts vanish on every restart.
3. Have [cron-job.org](https://cron-job.org) call `/health` every 10 minutes. A sleeping server can't answer Bolna in time.
4. Open `/app/#token=<API_TOKEN>` once on your phone. That is your operator account.

**To give people numbers:** set `BOLNA_API_KEY`, buy numbers on that Bolna account, and create invites on Suno's page. Each invite gives one person one free number. You pay for the number and their calls. Invites shows the minutes each person used, but nothing caps them. A number someone gives back is held for 30 days, because their SIM may still forward to it.

**Upgrading from the single-user version:** the first start turns your old setup (name, phone, agent, number, saved contacts, tokens) into the operator account. Leave the old variables set for that start. Contacts that were only in `contacts.yaml` are not imported.

Keep `SECRET_KEY` the same. It encrypts people's Bolna keys, and changing it means they have to connect again. More in [docs/free-tier.md](docs/free-tier.md).

## How it works

```mermaid
sequenceDiagram
    participant C as Caller
    participant B as Bolna agent
    participant S as Suno server
    participant Y as Your phone
    C->>B: call you missed, forwarded
    B->>S: GET /lookup (this person's token)
    S-->>B: name, important or not, your questions
    B->>C: "Hi, I'm Asha's AI assistant…"
    B->>S: POST /tools/ask_owner (who, why)
    S->>Y: push: Take it / Get a message / Decline
    Y-->>S: tap
    S-->>B: decision
    B->>C: transfers, takes a message or declines
    B->>S: POST /webhook (summary, transcript, recording)
    S->>Y: push: the message
```

- **One agent per person.** Suno builds it from [`agent/`](agent) and keeps it up to date when settings change. Its lookup token and webhook URL are unique, so a call can only reach its owner's account.
- **First decision wins.** `ask_owner` must answer Bolna within about 10 seconds, so it waits 7, says "waiting", and gets asked again. Decisions are conditional updates, so a late tap can't undo a timeout.
- **Webhooks can repeat or arrive out of order.** Each `(execution_id, status)` is stored once, and a call never moves back from a final status.
- **What is stored how.** Device tokens and sign-in codes are hashed. Bolna keys are encrypted and never sent back to the phone.
- **No build step.** The app is plain HTML, CSS and JS in [`app/static/`](app/static).

## Why Bolna should ship this

Bolna already has every building block, and Suno uses nothing private. As a template, it would be one click: enter your phone number, turn on alerts, link a number, and dial the forwarding code. Bolna would host the small backend in this repo.

Building it on real calls also surfaced five platform gaps. The details are in [docs/pitch.md](docs/pitch.md):
1. `%(execution_id)s` fails custom functions with `KeyError` (found in the raw call log).
2. Lookup variables reach tool params only if the prompt mentions them, and nothing warns you.
3. There's no way to push an event into a live call, so a human's tap waits for the next tool call.
4. There's no "hold for an async answer" tool mode, so I built a 7-second long-poll with re-asks.
5. Indian inbound numbers need business KYC (GST, COI or Udyam), except the ones Bolna sells through Vobiz, which take individual KYC (PAN and Aadhaar).

What Suno does about each one:

| Gap | Suno's fix today | What Bolna could ship |
|---|---|---|
| 1. `execution_id` KeyError | Declares `execution_id` as an LLM parameter; [`agent/lint.py`](agent/lint.py) blocks it otherwise | Fill it server-side: [bolna-ai/bolna#1315](https://github.com/bolna-ai/bolna/pull/1315) |
| 2. Unmentioned variables | The same check refuses to push a tool that uses a variable the prompt never mentions | Run this check when an agent is saved |
| 3. No live-call events | Suno checks again before hanging up, so a late "Take it myself" still counts | An "event into a live call" API |
| 4. 10-second tool limit | A 7-second long-poll, then "still checking" and ask again | A "hold for an answer" tool mode with a filler line |

## Evals

Two modes, in [`evals/`](evals):

```bash
python -m evals.run_evals simulate      # 11 golden calls, no Bolna credit used
python -m evals.run_evals executions    # judge your last 20 real calls
```

**`simulate` is agent-to-agent.** One LLM plays the caller persona from [`evals/cases.yaml`](evals/cases.yaml) (Mom in Hinglish, a pushy card telecaller, a clinic's AI agent, a solar AI sales agent, a recruiter, a bank fraud alert, someone fishing for your location…). Another plays Suno with the *exact* prompt, welcome line, transfer tool and `/lookup` variables that go live. A judge grades the bucket, read-back, privacy leaks, brevity and language match. Results are stored per prompt hash in `evals/results/`, so every prompt change gets its own row on the scoreboard.

**`executions`** compares Bolna's `call_bucket` extraction on real calls with an independent judge and prints disagreements.

Works with any OpenAI-compatible endpoint (`LLM_BASE_URL`, `LLM_API_KEY`, `LLM_MODEL`), including free tiers.

## Debugging a call

`python -m scripts.debug_call <execution_id>` prints the outcome and a per-turn latency table. See [docs/debugging.md](docs/debugging.md).

## Agent-to-agent

What happens when a Bolna outbound agent calls Suno? Both greet at once, the caller may decide it reached voicemail, both barge in, nobody hangs up. [docs/agent-to-agent.md](docs/agent-to-agent.md) lists the failure modes, what Suno does about them, suggestions for outbound agents, and a script that runs the experiment on real calls.

## Layout

```
agent/      the Bolna agent as code: prompts, tools, extractions, API client, build.py
app/        the server: accounts, numbers, screening, leads, push, web API, and the app in static/
evals/      golden calls, simulator, LLM judge, scoreboard
scripts/    debug_call (latency report), agent_to_agent (experiment)
docs/       pitch, debugging, agent-to-agent, running for free
tests/      run with pytest
```
