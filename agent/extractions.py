"""Post-call extractions (Bolna dispositions). They run on every finished call and arrive in
`extracted_data` on the webhook, which is what the call in the app is built from."""

CATEGORY = "Suno"

DISPOSITIONS = [
    {
        "name": "call_bucket",
        "category": CATEGORY,
        "question": (
            "You are scanning a call where an AI assistant screened a call for its owner. "
            "Use the whole conversation, but decide from what the assistant actually did at the end. "
            "Classify as Put_Through, Message or Ended. Put_Through: the assistant transferred the "
            "call or said it was putting the caller through. Message: the assistant collected "
            "details to pass on. Ended: the assistant declined (sales, offers, robocall) and closed. "
            "Do not infer from the caller's wishes, only from the assistant's action. If the call "
            "dropped before any action, choose Message."
        ),
        "is_objective": True,
        "is_subjective": False,
        "objective_options": [
            {
                "value": "Put_Through",
                "condition": "Yield this value if the assistant transferred the call, said it is connecting or putting the caller through, or used the transfer tool.",
            },
            {
                "value": "Message",
                "condition": "Yield this value if the assistant took or confirmed a message, read back details, said it will pass it on, or the call ended before a decision.",
            },
            {
                "value": "Ended",
                "condition": "Yield this value if the assistant said the owner isn't interested, declined a sales pitch, loan, card, insurance or survey, or ended a robocall.",
            },
        ],
    },
    {
        "name": "caller_name",
        "category": CATEGORY,
        "question": "What name did the caller give for themselves? Return only the name. If they gave none, return an empty string. Always write names in English letters (transliterate Hindi or other scripts, e.g. 'समीर' -> 'Sameer').",
        "is_objective": False,
        "is_subjective": True,
        "subjective_type": "text",
    },
    {
        "name": "caller_org",
        "category": CATEGORY,
        "question": "Which company, clinic, bank or person is the caller calling from or on behalf of? Return only that name. If none was said, return an empty string. Always write names in English letters (transliterate Hindi or other scripts, e.g. 'समीर' -> 'Sameer').",
        "is_objective": False,
        "is_subjective": True,
        "subjective_type": "text",
    },
    {
        "name": "reason",
        "category": CATEGORY,
        "question": "In one short sentence (under 15 words), why did the caller call? Write it for the owner, e.g. 'Wants to confirm Friday 11 AM dental appointment.' If unclear, return an empty string. Write it in English, even if the call was in Hindi.",
        "is_objective": False,
        "is_subjective": True,
        "subjective_type": "text",
    },
    {
        "name": "details",
        "category": CATEGORY,
        "question": "What else did the caller say that the owner should know before calling back: answers to the assistant's questions, and when to call? One short sentence (under 20 words) in English, e.g. 'Whitefield, up to 35,000. Call after 7 pm.' Don't repeat the reason. If nothing else was said, return an empty string.",
        "is_objective": False,
        "is_subjective": True,
        "subjective_type": "text",
    },
    {
        "name": "unsure",
        "category": CATEGORY,
        "question": "Is there one important detail (a name, amount, date, place or number) that the transcript suggests was misheard, garbled or contradictory? If so, say it in one short sentence as the assistant, e.g. 'Not sure I caught the budget. It sounded like 35,000.' If everything important was clear, return an empty string. Most calls are clear.",
        "is_objective": False,
        "is_subjective": True,
        "subjective_type": "text",
    },
    {
        "name": "callback_number",
        "category": CATEGORY,
        "question": "What callback number did the caller give, in E.164 if possible? If they said 'this number' or gave none, return an empty string.",
        "is_objective": False,
        "is_subjective": True,
        "subjective_type": "text",
    },
    {
        "name": "urgency",
        "category": CATEGORY,
        "question": (
            "How urgent is the caller's matter for the owner? Base it on the caller's stated reason "
            "and deadline, not on their tone. Classify as High, Medium, Low or Unclear. Most callers are Low."
        ),
        "is_objective": True,
        "is_subjective": False,
        "objective_options": [
            {
                "value": "High",
                "condition": "Yield this value if the caller describes an emergency, fraud alert, accident, health issue, or something that must happen within the hour.",
            },
            {
                "value": "Medium",
                "condition": "Yield this value if the caller has a deadline today or tomorrow, a job opportunity with a near deadline, or an appointment needing confirmation.",
            },
            {
                "value": "Low",
                "condition": "Yield this value if the matter can wait days, is social, informational, or a sales pitch.",
            },
            {"value": "Unclear", "condition": "Yield this value if the reason was never stated or the call dropped."},
        ],
    },
    {
        "name": "caller_is_ai",
        "category": CATEGORY,
        "question": (
            "Was the caller an AI or automated agent rather than a person? Look for self-identification "
            "('I'm an AI assistant', 'automated call', 'calling on behalf of'), robotic menu prompts, or "
            "recorded messages. Classify as Yes, No or Unclear. Do not infer from accent or politeness."
        ),
        "is_objective": True,
        "is_subjective": False,
        "objective_options": [
            {
                "value": "Yes",
                "condition": "Yield this value if the caller said it is an AI, virtual or automated assistant, played a recording, or offered press-a-key menus.",
            },
            {
                "value": "No",
                "condition": "Yield this value if the caller is clearly a person: names themselves without saying they are automated and converses naturally.",
            },
            {"value": "Unclear", "condition": "Yield this value if there is not enough evidence either way."},
        ],
    },
]
