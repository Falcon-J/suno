# When an AI agent calls an AI screener

Agents that call on a person's behalf are becoming normal: Wajo's Fo books and pays for things by phone, clinics run reminder bots, and Bolna's own customers run outbound agents at scale. The other end of those calls will increasingly be an AI too. Pickup is one. This note is about what breaks when two voice agents meet, and what each side should do about it.

It's written from both sides on purpose. Pickup is the receiver. A Bolna customer's outbound agent is the caller.

## What goes wrong (hypotheses to test)

| # | Problem | Why it happens | What to watch in the data |
|---|---|---|---|
| 1 | **Both greet at once.** | Each agent speaks its welcome message as soon as audio connects, so the first five seconds overlap and both transcribers pick up the other's TTS. | Turn 1 transcripts on both executions; a caller turn that is Pickup's own greeting. |
| 2 | **Caller thinks Pickup is voicemail.** | Voicemail detection looks for a long monologue right after answer. Pickup's greeting is a few seconds of uninterrupted speech. | `answered_by_voice_mail` on the caller's execution; `termination_reason`. |
| 3 | **Barge-in ping-pong.** | Both agents interrupt on 1-2 words, so each cuts the other off and neither finishes a sentence. | Very short turns, repeated phrases, high turn count for little content. |
| 4 | **Politeness loops.** | "Thank you!" / "You're welcome, have a great day!" / "You too!" Neither agent owns the hang-up. | Last 3-4 turns of the transcript; `hangup_by`; calls that hit `call_terminate`. |
| 5 | **Menus that don't exist.** | Outbound agents built for IVRs say "press 1" or wait for a menu. | Caller turns with DTMF-style instructions. |
| 6 | **Nobody captures the message.** | The caller delivers its message once, fast, while Pickup is still asking "who's calling?". | Pickup's `reason` extraction empty although the caller transcript has it. |

## What Pickup does about them

- **Short, complete sentences** and two sentences a turn at most, so a machine on the other end can parse each turn on its own (problems 3 and 6).
- **One closing line, then hang up.** `hangup_after_LLMCall` with a cancellation prompt that ends the call right after "I'll pass it on" or "Have a good day" (problem 4).
- **Explicit rule for menus:** "If they ask you to press a key or navigate a menu, say you can't and offer to take a message" (problem 5).
- **The `caller_is_ai` extraction** tags every call, so the Telegram summary says "(AI agent)" and we can measure how often this happens.
- **Read-back:** for messages, Pickup repeats the details in one sentence. A caller agent that missed something gets a second chance to correct it (problem 6).

## What a calling agent (a Bolna customer's) could do

These are product suggestions for outbound agents, not things Pickup controls:

1. **Detect a screener, not just voicemail.** "This is X's AI assistant" in the first turn should switch the agent into a "leave a structured message" mode instead of its sales or reminder script: name, organisation, reason, callback number, in that order, once.
2. **Wait for the greeting.** A short listen-first window on answered calls avoids problem 1 almost entirely, at the cost of ~1 s.
3. **Treat the screener's read-back as a confirmation step.** If the read-back is wrong, correct it; if right, close.
4. **Report it.** A `reached_ai_screener` outcome next to `answered_by_voice_mail` would let customers see how often their calls now land on assistants, which will matter for connect-rate metrics.

## How to run the experiment

`scripts/agent_to_agent.py` creates a Bolna outbound agent and has it call Pickup's number with a scenario (`clinic` or `sales`). Then `report` prints both executions side by side: voicemail flag, who hung up, Pickup's bucket, per-turn latency and both transcripts.

```bash
python -m scripts.agent_to_agent create
python -m scripts.agent_to_agent call <caller_agent_id> <pickup_number> clinic
python -m scripts.agent_to_agent report <caller_execution_id> <pickup_execution_id>
```

## Results

> To fill in after running the experiment on live calls. Each run costs roughly 12¢ a minute (both sides bill).

| Run | Scenario | Pickup bucket | Correct? | Caller saw voicemail? | Who hung up | Turns | Notes |
|---|---|---|---|---|---|---|---|
| 1 | clinic | | | | | | |
| 2 | sales | | | | | | |
| 3 | clinic, after fix | | | | | | |
