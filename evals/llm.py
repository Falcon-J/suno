"""Minimal OpenAI-compatible chat client, so evals run on OpenAI, Gemini, Groq or OpenRouter."""

import json
import os
import re
from typing import Any

import httpx


class LLM:
    def __init__(
        self,
        model: str | None = None,
        base_url: str | None = None,
        api_key: str | None = None,
        client: httpx.Client | None = None,
    ):
        self.model = model or os.environ.get("LLM_MODEL", "gpt-4.1-mini")
        base = (base_url or os.environ.get("LLM_BASE_URL", "https://api.openai.com/v1")).rstrip("/")
        key = api_key or os.environ.get("LLM_API_KEY", "")
        self.client = client or httpx.Client(base_url=base, headers={"Authorization": f"Bearer {key}"}, timeout=60)

    def chat(self, messages: list[dict], tools: list[dict] | None = None, temperature: float = 0.2) -> dict[str, Any]:
        body: dict[str, Any] = {"model": self.model, "messages": messages, "temperature": temperature}
        if tools:
            body["tools"] = tools
        r = self.client.post("/chat/completions", json=body)
        r.raise_for_status()
        return r.json()["choices"][0]["message"]

    def json(self, messages: list[dict]) -> dict[str, Any]:
        """Ask for a JSON object and parse it, tolerating code fences."""
        msg = self.chat(messages, temperature=0)
        return parse_json(msg.get("content") or "")


def parse_json(text: str) -> dict[str, Any]:
    m = re.search(r"\{.*\}", text, re.S)
    if not m:
        raise ValueError(f"no JSON object in: {text[:200]}")
    return json.loads(m.group(0))
