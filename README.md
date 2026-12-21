# Suno

*Bolna speaks for businesses. Suno listens for you.*

**A personal call screener built on [Bolna](https://www.bolna.ai).** "Suno" is Hindi for "listen". It answers the calls you don't want to spend time on (telecallers, sales reps, other people's AI agents, unknown numbers), finds out what they want, and only bothers you when it matters. Every call ends in a short Telegram summary, so nothing gets lost.

Agents that call *on your behalf* already exist. Suno is the other end of that call.

> 🎥 Demo video: _add link_

## Walkthrough in 5 minutes

1. **The problem** ([What it does](#what-it-does)). Businesses now call people with AI agents. Nobody built the agent on the receiving end.
2. **The demo** ([60-second demo](#60-second-demo)). Suno answers, asks you live on Telegram, and acts on your tap.
3. **The platform** ([How it works](#how-it-works)). Every piece is a Bolna feature: caller lookup, custom functions, transfer, extractions, webhooks, Hinglish voice.
4. **The feature gap** ([Why Bolna should ship this](#why-bolna-should-ship-this)). This could be a one-click template for individuals, a segment Bolna doesn't serve yet.
5. **The engineering** ([Engineering notes](#engineering-notes)). Covers human-in-the-loop inside a 10-second tool budget, idempotent webhooks, and debugging from raw execution logs.

## Status

Suno is complete apart from one missing setting: no phone number is attached to the agent yet. Everything that doesn't need a number works and was verified on live calls on Dec 8, 2026, using `/testcall`.

| Feature | Status | Notes |
|---|---|---|
| Answering a call, Hinglish voice | ✅ Works | Via `/testcall`, where Suno rings your phone |
| Live screening card on Telegram, with countdown | ✅ Works | The card updates live, and its buttons reach the call |
| **Take a message** and **Decline** | ✅ Works | Suno acts on your tap and ends the call politely |
| Post-call summary on Telegram | ✅ Works | Name, reason, callback number, urgency, duration, plus Recording, VIP and Block buttons |
| `/trace`, `/debug`, evals, idempotent webhooks | ✅ Works | |
| **Put through** and **🙋 Take it myself** | ⏸ Needs a number | Transferring a call needs a phone number attached to the agent |
| Real inbound calls (call forwarding) | ⏸ Needs a number | Indian numbers need business KYC (GST, COI or Udyam), so an individual can't buy one yet |

The two ⏸ rows are a missing setting, not a bug. Link a number with `/number` and set the forwarding codes under [Run it](#run-it). No code changes are needed.

One Bolna platform bug affects Suno: `%(execution_id)s` fails in a custom function unless the LLM passes it. Suno declares it as an LLM parameter so it works. The fix is proposed upstream in [bolna-ai/bolna#1315](https://github.com/bolna-ai/bolna/pull/1315).

## What it does

Every call lands in one of three buckets:

| Bucket | Who | What Suno does |
|---|---|---|
| **Put through** | Your VIP list, or a real time-critical reason (bank fraud alert, delivery at the door, family emergency) | Transfers the call to your real phone |
| **Take a message** | Real but not urgent: recruiters, a clinic's AI agent confirming an appointment, friends, new contacts | Gets name, organisation, reason and callback number, reads them back |
| **End politely** | Sales, loan and card offers, robocalls, AI agents pitching something | Declines and hangs up. Still logged, sent silently. |

```
Caller: Hi, I'm an assistant calling for Dr. Mehta's clinic to confirm Friday 11 AM.
Suno: Got it: Dr. Mehta's clinic, Friday 11 AM, reply on this number. I'll pass it on.

Telegram → 📩 New message
           👤 Dr. Mehta's Dental Clinic (AI agent)
           💬 Wants to confirm Friday 11 AM appointment.
           📞 Call back: +91 98… (same number)
           ⏱ 0:24
```

### Live screening: you decide, mid-call

With `/screen on` (the default), Suno doesn't guess. Once it knows who is calling and why, it says "one moment, let me check if they're free" and asks you on Telegram:

```
🔔 Call for you right now
Rahul, HDFC Bank
About: credit card limit increase
⏳ Suno takes a message in 20s
[📞 Take it myself]
[📩 Message] [🚫 Decline]
```

Tap a button and Suno does it: transfers the call, takes a message, or ends politely. The card counts down live and warns you in the last 5 seconds. No tap and Suno takes a message, but the card keeps a **🙋 Take it myself instead** button: Suno checks once more before hanging up, and puts the caller through if you tapped it. Blocked numbers, obvious spam and quiet hours are handled without asking.

Under the hood it's a Bolna custom function, `ask_owner`, that hits `POST /tools/ask_owner`. Bolna tool calls must answer within about 10 seconds, so the endpoint long-polls for up to 7 seconds and then answers `waiting`. Suno says "still checking" and calls it again. The first decision wins, so a late tap after the timeout can't override a message already being taken.

It speaks English, Hindi and Hinglish, says it's an AI in the first line, keeps calls under a minute, and never shares where you are or what you're doing.

## How it works

```mermaid
sequenceDiagram
    participant C as Caller
    participant B as Bolna agent
    participant P as Suno API (FastAPI)
    participant Y as You
    C->>B: call (forwarded from your SIM, or a browser call)
    B->>P: GET /lookup?contact_number=… (Bearer)
    P-->>B: {caller_name, relation, is_vip, greeting, quiet_hours, screening}
    B->>C: "Hi Aai, I'm Omkar's AI assistant…"
    opt live screening on
        B->>P: POST /tools/ask_owner {who, about}
        P->>Y: Telegram: Put through / Message / Decline
        Y-->>P: tap
        P-->>B: owner_decision
    end
    alt VIP, emergency or you tapped Put through
        B->>Y: transfer_call to your phone
    else message or spam
        B->>C: takes a message / declines
    end
    B->>P: POST /webhook (status updates, then completed + extractions)
    P->>Y: Telegram summary
```

Three parts:

1. **The Bolna agent, as code** ([`agent/`](agent)). Prompt in [`agent/prompt.md`](agent/prompt.md), config in [`agent/config.py`](agent/config.py), post-call extractions in [`agent/extractions.py`](agent/extractions.py). `python -m agent.setup_agent create` pushes it through Bolna's v2 agent API, so every prompt change is a reviewable diff.
2. **A small FastAPI app** ([`app/`](app)): `/lookup` at call start, `/tools/ask_owner` during the call, `/webhook` at call end, `/telegram` for the bot, `/calls` to read the log.
3. **Telegram** as the remote: live screening questions, call summaries and every setting.

### Bolna features used

| Feature | Used for |
|---|---|
| Agent API (`POST /v2/agent`, `PUT`) | Agent lives in the repo, not only in the dashboard |
| Inbound caller lookup (`ingest_source_config`, API source) | Personal greeting and VIP rules per caller |
| `transfer_call` tool | Putting VIPs and emergencies through to your phone |
| Custom function (`custom_task`, `%(call_sid)s` and lookup variables in `param`) | `ask_owner`: live screening on Telegram |
| Extractions (dispositions, bulk create, test endpoint) | `call_bucket`, `caller_name`, `caller_org`, `reason`, `callback_number`, `urgency`, `caller_is_ai` |
| Execution webhooks | Store the call and trigger the summary |
| Execution debug bundle (`/executions/{id}/debug`) | Per-turn latency report |
| `hangup_after_LLMCall` | Ending cleanly after the closing line |
| Deepgram nova-3 `multi-hi` + Sarvam Bulbul | Hinglish in and out |

## Why Bolna should ship this

Bolna already has every building block, and Suno uses nothing private. As a template, it would be one click: enter your phone number, connect Telegram or WhatsApp, link a number, and dial the two forwarding codes Bolna shows you. Bolna would host the small backend in this repo.

Building it on real calls also surfaced four platform gaps. The details are in [docs/pitch.md](docs/pitch.md):
1. `%(execution_id)s` fails custom functions with `KeyError` (found with `/trace`).
2. Lookup variables reach tool params only if the prompt mentions them, and nothing warns you.
3. There's no way to push an event into a live call, so a human's tap waits for the next tool call.
4. There's no "hold for an async answer" tool mode, so I built a 7-second long-poll with re-asks.
5. Indian inbound numbers need business KYC (GST, COI or Udyam), so an individual can't get one. Until Bolna adds a consumer path, the demo uses `/testcall`, and put-through stays off because it needs a number. Everything after the first ring is the same agent and card.

What Suno does about each one:

| Gap | Suno's fix today | What Bolna could ship |
|---|---|---|
| 1. `execution_id` KeyError | Declares `execution_id` as an LLM parameter; [`agent/lint.py`](agent/lint.py) blocks it otherwise | Fill it server-side: [bolna-ai/bolna#1315](https://github.com/bolna-ai/bolna/pull/1315) |
| 2. Unmentioned variables | The same check refuses to push a tool that uses a variable the prompt never mentions | Run this check when an agent is saved |
| 3. No live-call events | Suno checks again before hanging up, so a late "Take it myself" still counts | An "event into a live call" API |
| 4. 10-second tool limit | A 7-second long-poll, then "still checking" and ask again | A "hold for an answer" tool mode with a filler line |

## The web app

Open `https://<your-server>/app/#token=<API_TOKEN>` on your phone once. It signs you in, and the token stays on the phone. Add it to your home screen and tap **Turn on alerts** in Setup. **You don't need Telegram:** Suno rings your phone with a Web Push notification even when the app is closed.

| Tab | Does |
|---|---|
| **Live** | A card for each call waiting on you, with a countdown and **Take it myself**, **Message** and **Decline**. A tap here and a tap on Telegram share the same first-tap-wins logic, and **Take it myself instead** still works after a message. |
| **Calls** | The call log, filtered by Messages, Put through or Declined. Each call shows its summary, transcript and recording, plus Call back, Make VIP and Block buttons. |
| **Contacts** | Add a VIP, contact or blocked number, or remove one. Contacts from `contacts.yaml` show as read-only. |
| **Setup** | Your Suno number, plus the forwarding codes as tap-to-dial links. Also live screening on or off, quiet hours, phone alerts, a test call, a sign-in link for another phone, and a setup checklist. |

**Alerts:** a waiting call is a high-urgency push that lasts until the countdown ends. On Android it has **📞 Take it** and **📩 Message** buttons, so you can decide from the notification without opening the app. Message summaries arrive as normal pushes, and declined spam is logged without a buzz. On iPhone, Web Push works for apps added to the Home Screen (iOS 16.4 and later), without the buttons. The server creates its VAPID key on first use and keeps it in the database. Set `VAPID_PRIVATE_KEY` (a PEM) only if you want to manage it yourself.

It's plain HTML, CSS and JS in [`app/static/`](app/static), served by the same FastAPI app, so there's no build step and nothing else to deploy. The JSON API behind it is under `/api` and uses the same bearer token as `/calls`. A deployed server refuses `/api` until `API_TOKEN` is set. A notification button proves who it is with the phone's own push subscription, so the service worker never holds the token.

Telegram still works alongside the app if you set it up, and both can answer the same call.

## Broker pilot: the lead card

Set `AGENT_MODE=broker` for the 18 Dec 2026 pilot (Hinglish only, female voice, brokers first). The agent takes a lead in about a minute ([`agent/prompt_broker.md`](agent/prompt_broker.md)) and ends the call. When the call is over, Bolna's webhook (`POST /webhooks/bolna`, or the old `/webhook`) turns six `Lead` extractions into a card in the app's **Leads** tab and pushes it to the phone:

```
📞 Naya lead: Rakesh Sharma, Buy, Whitefield
Naam: Rakesh Sharma
Requirement: Buy
Area: Whitefield
Budget: 80 lakh - 1 crore
Call back: aaj shaam 7 baje ke baad
Number: +91 98765 43210
[📞 Called back]  [🚫 Not a lead]
```

- Only `completed` makes a card, once per execution id, however often Bolna retries.
- Spam, no conversation, a zero-length call or `no-answer`/`busy`/`failed` make no card; they are logged and counted at the top of the Leads tab.
- A failed extraction still sends a card with the number and a dash in every field.
- Called back and Not a lead work in the app and on the Android notification. Nothing goes to Telegram in this mode.

Agent: `python -m agent.setup_agent update` pushes the broker prompt and call limits and keeps the voice the agent already has. `python -m agent.setup_agent lead-extractions` attaches the six extractions. Logic is in [`app/leads.py`](app/leads.py), tests in [`tests/test_leads.py`](tests/test_leads.py).

## Control it from Telegram

No laptop needed after deploy. On startup the app registers its own Telegram webhook, command menu and bot description, and it only answers your chat ID. Every call summary has buttons: **▶️ Recording**, **⭐ Make VIP** and **🚫 Block**.

| Command | Does |
|---|---|
| `/status` | Checks settings, agent and database |
| `/setup` | Creates your Suno agent on Bolna with its 7 extractions |
| `/sync` | Pushes the latest prompt and settings to Bolna |
| `/vip +91 98… Name` | Saves a VIP: Suno puts them through |
| `/contact +91 98… Name` | Saves a known contact: Suno takes a message |
| `/block +91 98…` | Screen this number out every time |
| `/remove +91 98…` or `/remove Name`, `/contacts` | Manage contacts |
| `/screen on`, `/screen off` | Live screening: Suno asks you on Telegram before deciding |
| `/quiet 22:00-07:00`, `/quiet off` | Quiet hours: only real emergencies get through, even for VIPs |
| `/calls` | Last 5 calls with their execution IDs |
| `/debug <execution_id>` | Per-turn latency report for one call |
| `/trace [execution_id]` | Whether the live agent has its tools, and every tool call Bolna logged on the call (last call by default) |
| `/testcall [number]` | Suno rings you (or a friend) so you can play a caller. To see the transfer, test with a friend's number: on your own number you're already on the call. |
| `/number` | Links your Bolna number to Suno and shows the forwarding codes |

## 60-second demo

1. In Telegram, send `/screen on`, then `/testcall` (or `/testcall +91<friend>` to show the transfer).
2. Pick up and play a caller: "Hi, I'm Rahul from HDFC, calling about your credit card."
3. Suno says "One moment, let me check if they're free." A 🔔 card with a countdown appears in Telegram.
4. Tap **📩 Message**. Suno takes the message, and the card offers **🙋 Take it myself instead**.
5. Hang up. The summary arrives with the recording, plus ⭐ VIP and 🚫 Block buttons.
6. Send `/trace` to see every tool call Bolna made on that call.

## Engineering notes

The interesting parts are the edges, not the happy path:

- **Webhooks are retried and arrive out of order.** Every `(execution_id, status)` pair is stored once under a unique constraint; duplicates return `200` without reprocessing. A call never moves back from a final status to an earlier one, and a later payload never blanks a field an earlier one filled.
- **Exactly one Telegram message per call.** The sender claims the call with a conditional `UPDATE … WHERE notified_at IS NULL`. If Telegram fails, the claim is released so Bolna's next retry sends it. Covered by tests.
- **Reply fast, work later.** The webhook commits and returns, then sends the summary in a background task, so Bolna never times out waiting on Telegram.
- **The lookup has a hard latency budget.** Bolna falls back to no data if `/lookup` is slow, so it only reads an in-memory contact book, normalises Indian number formats (`98…`, `098…`, `+91 98…`), and returns explicit defaults for unknown callers instead of a 404, so the prompt never sees `NULL`.
- **Security.** Bearer tokens on `/lookup` and `/calls` (constant-time compare), a secret token on the webhook URL, optional allowlist of Bolna's webhook IPs (execution webhooks only; tool calls come from other IPs), HTML-escaping of everything a caller said before it goes to Telegram.
- **A human in the loop inside a 10-second tool budget.** `ask_owner` long-polls the database for up to 7 s, then answers `waiting` so Suno says "still checking" and asks again. After 25 s it times out to a message. Decisions are written with `UPDATE … WHERE decision = ''`, so the first answer wins and a late tap can't override a timeout. If Telegram is down the caller isn't held: it goes straight to a message.
- **Time rules are computed, not guessed.** `/lookup` returns `local_time` and `quiet_hours: yes/no` in India time, so the model never does clock arithmetic.
- **Unclear calls become messages.** If extraction can't decide, the call is kept as a message: losing a real call is worse than one extra line.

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

```bash
python -m scripts.debug_call <execution_id>
```

Prints outcome, time to first audio, and a per-turn STT / LLM / TTS table with slow turns flagged. See [docs/debugging.md](docs/debugging.md).

## Agent-to-agent

What happens when a Bolna outbound agent calls Suno? Both greet at once, the caller may decide it reached voicemail, both barge in, nobody hangs up. [docs/agent-to-agent.md](docs/agent-to-agent.md) lists the failure modes, what Suno does about them, suggestions for outbound agents, and a script that runs the experiment on real calls.

## Run it

```bash
cp .env.example .env              # fill in your details
cp contacts.example.yaml contacts.yaml
pip install -r requirements-dev.txt
pytest                            # 86 tests
uvicorn app.main:get_app --factory --reload
```

Then:

1. Deploy (free): [`render.yaml`](render.yaml) for Render, or `docker compose up` anywhere. Use a free Neon or Supabase Postgres via `DATABASE_URL` if the host's disk isn't persistent.
2. In Render → Environment add `BOLNA_API_KEY`, `OWNER_PHONE`, `TELEGRAM_BOT_TOKEN`, `TELEGRAM_CHAT_ID` (and a Postgres `DATABASE_URL` so contacts survive restarts). Then send `/setup` to your bot. (Or locally: `python -m agent.setup_agent create`.)
3. Keep it awake: Render's free tier sleeps after 15 minutes, and a sleeping app can't answer `/lookup` in time. Add a free [cron-job.org](https://cron-job.org) job that hits `/health` every 10 minutes.
4. Test: `/testcall` makes Suno ring your phone, or `/testcall +91<friend>` rings a friend (trial accounts need the number verified in Bolna). Save the friend with `/vip` first to test the put-through, and keep `/screen on` to get the live question on Telegram while they talk.
5. Optional: buy a number (`python -m agent.setup_agent numbers`, then `link <phone_number_id>`), and set call forwarding on your SIM for busy and unanswered calls (`**67*<number>#` and `**61*<number>#` on most Indian carriers).

**Choosing which calls Suno takes:** your phone still rings for every call. Pick up the ones you want; **decline or ignore the rest and Suno answers**. That's carrier call forwarding, set once: `**67*<Suno number>#` (busy or declined) and `**61*<Suno number>**15#` (unanswered after 15 s). For a focus block, `**21*<Suno number>#` forwards everything and `##21#` turns it off. If you want a decline to stay a real decline, set only the no-answer code: then only calls you ignore reach Suno.

With live screening on, nothing is decided behind your back: Suno answers, finds out who it is and why, and asks you on Telegram. Check on your first real forwarded call that the summary shows the caller's number and not yours; some carriers replace it when forwarding, and VIP matching depends on it.

**Cost:** everything runs on free tiers; see [docs/free-tier.md](docs/free-tier.md). Bolna's $5 signup credit covers about 80 minutes of calls. A phone number for real inbound calls is the only paid part ($5 a month; Indian numbers need KYC).

## Layout

```
agent/      Bolna agent as code: prompt, config, extractions, API client, setup CLI
app/        FastAPI: /lookup, /tools/ask_owner, /webhook, /calls, /telegram, /app + /api (web app), storage, Telegram bot, screening
evals/      golden calls, simulator, LLM judge, scoreboard
scripts/    debug_call (latency report), agent_to_agent (experiment)
docs/       pitch, debugging guide, agent-to-agent write-up, free tier
tests/      86 tests: lookup, live screening, webhook idempotency and ordering, parsing, config, evals, Telegram control, web app API, web push
```
