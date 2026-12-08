import copy

from agent.config import build_agent_payload
from agent.lint import check_tool_variables


def payload():
    return build_agent_payload(
        owner_name="Omkar",
        owner_phone="+919800000000",
        public_base_url="https://suno.example",
        lookup_token="l",
        webhook_token="w",
    )


def ask_params(p):
    return p["agent_config"]["tasks"][0]["tools_config"]["api_tools"]["tools_params"]["ask_owner"]["param"]


def test_suno_payload_is_clean():
    assert check_tool_variables(payload()) == []


def ask_tool(p):
    tools = p["agent_config"]["tasks"][0]["tools_config"]["api_tools"]["tools"]
    return next(t for t in tools if t["name"] == "ask_owner")


def test_catches_execution_id_the_llm_does_not_pass():
    p = payload()
    del ask_tool(p)["parameters"]["properties"]["execution_id"]
    (problem,) = check_tool_variables(p)
    assert "execution_id" in problem and "KeyError" in problem


def test_catches_variable_the_prompt_never_mentions():
    p = payload()
    prompts = p["agent_prompts"]["task_1"]
    prompts["system_prompt"] = prompts["system_prompt"].replace("{caller_number}", "the caller")
    (problem,) = check_tool_variables(p)
    assert "%(caller_number)s is never filled" in problem


def test_llm_and_system_variables_are_fine():
    p = copy.deepcopy(payload())
    ask_params(p)["to"] = "%(to_number)s"
    assert check_tool_variables(p) == []
