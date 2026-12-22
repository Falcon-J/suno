"""Check an agent payload before pushing it to Bolna.

Bolna fills custom-function params with Python %-formatting against the call's context.
Two ways that silently breaks a live call, both seen on real Suno calls:

1. A variable Bolna doesn't provide to custom functions (e.g. `execution_id`) raises
   KeyError and fails the whole tool call, unless the tool also declares it as an LLM
   parameter so the model passes it.
2. A lookup/user_data variable only reaches tool params if the prompt mentions `{name}`;
   otherwise the placeholder is never filled.

This is the check I'd like Bolna to run on save. Until then, agent/build.py runs it before every push.
"""

import re
from typing import Any

PLACEHOLDER = re.compile(r"%\((\w+)\)[sif]")

# Filled by Bolna for every custom function.
SYSTEM_VARS = {"call_sid", "from_number", "to_number", "agent_id"}

# Documented but fail at runtime in custom functions (KeyError seen in execution logs).
BROKEN_VARS = {
    "execution_id": (
        "Bolna raises KeyError 'execution_id' in custom functions unless the LLM passes it; "
        "declare execution_id in the tool's parameters or use call_sid"
    )
}


def check_tool_variables(payload: dict[str, Any]) -> list[str]:
    """Return a list of problems; empty means safe to push."""
    problems: list[str] = []
    cfg = payload.get("agent_config", payload)
    prompts = payload.get("agent_prompts", {})
    prompt_text = " ".join(str(p.get("system_prompt", "")) for p in prompts.values() if isinstance(p, dict))
    prompt_vars = set(re.findall(r"\{(\w+)\}", prompt_text))

    for task in cfg.get("tasks", []):
        api = (task.get("tools_config") or {}).get("api_tools") or {}
        tools = {t.get("name"): t for t in api.get("tools", [])}
        for name, params in (api.get("tools_params") or {}).items():
            tool = tools.get(name, {})
            llm_args = set(((tool.get("parameters") or {}).get("properties") or {}).keys())
            text = " ".join(str(v) for v in (params.get("param") or {}).values()) + " " + str(params.get("url") or "")
            for var in sorted(set(PLACEHOLDER.findall(text))):
                if var in llm_args or var in SYSTEM_VARS:
                    continue
                elif var in BROKEN_VARS:
                    problems.append(f"{name}: %({var})s will fail the call. {BROKEN_VARS[var]}.")
                elif var not in prompt_vars:
                    problems.append(
                        f"{name}: %({var})s is never filled. Mention {{{var}}} in the prompt "
                        f"or add it to the tool's parameters."
                    )
    return problems
