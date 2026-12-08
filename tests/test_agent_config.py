from agent.config import build_agent_payload
from agent.extractions import DISPOSITIONS


def payload():
    return build_agent_payload(
        owner_name="Omkar",
        owner_phone="+919800000000",
        public_base_url="https://suno.example.com/",
        lookup_token="lt",
        webhook_token="wt",
    )


def test_pipeline_is_array_of_arrays():
    task = payload()["agent_config"]["tasks"][0]
    assert task["toolchain"]["pipelines"] == [["transcriber", "llm", "synthesizer"]]


def test_transfer_tool_wired_to_owner_phone():
    tools = payload()["agent_config"]["tasks"][0]["tools_config"]["api_tools"]
    tool = next(t for t in tools["tools"] if t["key"] == "transfer_call")
    assert tool["key"] == "transfer_call"
    assert tools["tools_params"][tool["name"]]["param"]["call_transfer_number"] == "+919800000000"


def test_lookup_and_webhook_urls():
    cfg = payload()["agent_config"]
    assert cfg["ingest_source_config"] == {
        "source_type": "api",
        "source_url": "https://suno.example.com/lookup",
        "source_auth_token": "lt",
    }
    assert cfg["webhook_url"] == "https://suno.example.com/webhook?token=wt"


def test_prompt_has_owner_and_caller_variables():
    p = payload()
    prompt = p["agent_prompts"]["task_1"]["system_prompt"]
    assert "{owner_name}" not in prompt and "Omkar" in prompt
    for var in ("{caller_name}", "{relation}", "{is_vip}"):
        assert var in prompt
    assert p["agent_config"]["agent_welcome_message"].startswith("{greeting}, I'm Omkar's AI assistant")


def test_dispositions_are_valid():
    names = {d["name"] for d in DISPOSITIONS}
    assert {"call_bucket", "caller_name", "reason", "callback_number", "urgency", "caller_is_ai"} <= names
    for d in DISPOSITIONS:
        assert d["is_objective"] or d["is_subjective"]
        if d["is_objective"]:
            assert len(d["objective_options"]) >= 2
