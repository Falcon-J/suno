"""A thin Bolna REST client: only the calls Suno needs."""

from typing import Any

import httpx


class BolnaError(RuntimeError):
    def __init__(self, message: str, status: int = 0):
        super().__init__(message)
        self.status = status  # 0 when Bolna couldn't be reached


class Bolna:
    def __init__(self, api_key: str, base_url: str = "https://api.bolna.ai", client: httpx.Client | None = None):
        if not api_key:
            raise BolnaError("BOLNA_API_KEY is not set")
        self.client = client or httpx.Client(
            base_url=base_url,
            headers={"Authorization": f"Bearer {api_key}"},
            timeout=30,
        )

    def _req(self, method: str, path: str, **kw: Any) -> Any:
        try:
            r = self.client.request(method, path, **kw)
        except httpx.HTTPError as err:
            raise BolnaError(f"{method} {path}: {type(err).__name__}") from err
        if r.status_code >= 400:
            raise BolnaError(f"{method} {path} -> {r.status_code}: {r.text[:500]}", r.status_code)
        if not r.content:
            return None
        try:
            return r.json()
        except ValueError:  # some endpoints answer 200 with plain text
            return r.text

    # agents
    def create_agent(self, payload: dict) -> dict:
        return self._req("POST", "/v2/agent", json=payload)  # 201, returns agent_id + state

    def list_agents(self) -> list[dict]:
        data = self._req("GET", "/v2/agent/all")
        return data.get("data", data) if isinstance(data, dict) else data

    def update_agent(self, agent_id: str, payload: dict) -> dict:
        return self._req("PUT", f"/v2/agent/{agent_id}", json=payload)

    def get_agent(self, agent_id: str) -> dict:
        return self._req("GET", f"/v2/agent/{agent_id}")

    def delete_agent(self, agent_id: str) -> Any:
        return self._req("DELETE", f"/v2/agent/{agent_id}")

    # extractions
    def bulk_create_dispositions(self, agent_id: str, dispositions: list[dict]) -> Any:
        return self._req("POST", "/dispositions/bulk", json={"agent_id": agent_id, "dispositions": dispositions})

    def test_dispositions(self, agent_id: str, transcript: str) -> dict:
        """Run the agent's extractions on a transcript without placing a call."""
        return self._req("POST", f"/v2/agent/{agent_id}/dispositions/test", json={"transcript": transcript})

    def delete_disposition(self, disposition_id: str) -> Any:
        return self._req("DELETE", f"/dispositions/{disposition_id}")

    def list_dispositions(self, agent_id: str) -> Any:
        return self._req("GET", "/dispositions/", params={"agent_id": agent_id})

    # telephony
    def list_phone_numbers(self) -> Any:
        return self._req("GET", "/phone-numbers/all")

    def set_inbound_agent(self, agent_id: str, phone_number_id: str) -> Any:
        return self._req("POST", "/inbound/setup", json={"agent_id": agent_id, "phone_number_id": phone_number_id})

    def unlink_inbound(self, phone_number_id: str) -> Any:
        return self._req("POST", "/inbound/unlink", json={"phone_number_id": phone_number_id})

    # calls
    def make_call(self, agent_id: str, to: str, from_number: str | None = None, user_data: dict | None = None) -> dict:
        body: dict = {"agent_id": agent_id, "recipient_phone_number": to}
        if from_number:
            body["from_phone_number"] = from_number
        if user_data:
            body["user_data"] = user_data
        return self._req("POST", "/call", json=body)

    # executions
    def get_execution(self, execution_id: str) -> dict:
        return self._req("GET", f"/executions/{execution_id}")

    def get_execution_log(self, execution_id: str) -> Any:
        """Raw per-component log: every LLM response and every tool request/response."""
        return self._req("GET", f"/executions/{execution_id}/log")

    def get_execution_debug(self, execution_id: str) -> dict:
        return self._req("GET", f"/executions/{execution_id}/debug")

    def list_agent_executions(self, agent_id: str, page_size: int = 20) -> Any:
        return self._req("GET", f"/v2/agent/{agent_id}/executions", params={"page_size": page_size})
