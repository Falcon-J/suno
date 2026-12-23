import json
from collections.abc import Iterator

import pytest
from fastapi.testclient import TestClient
from pywebpush import WebPushException

from agent.bolna import BolnaError
from app.accounts import Vault
from app.config import Settings
from app.db import make_sessionmaker
from app.main import create_app
from app.numbers import Numbers
from app.push import Pusher

OPERATOR = {"Authorization": "Bearer api-secret"}
HOOK = "/webhook?token=hook-secret"
ASK = "/tools/ask_owner?token=hook-secret"
PHONE = {"endpoint": "https://push.example.com/abc", "keys": {"p256dh": "BPk", "auth": "au"}}


class FakeBolna:
    """One Bolna account: numbers, agents and extractions, kept in memory."""

    def __init__(self, *numbers: str):
        self.numbers = [
            {"id": f"id-{n}", "phone_number": n, "agent_id": None, "telephony_provider": "vobiz"} for n in numbers
        ]
        self.agents: dict[str, dict] = {}
        self.dispositions: dict[str, list[dict]] = {}
        self.calls: list[tuple] = []
        self.live: dict[str, dict] = {}  # calls still going, for get_execution
        self.fail: dict[str, int] = {}  # method name -> HTTP status to fail with

    def _check(self, method: str) -> None:
        if method in self.fail:
            raise BolnaError(f"{method} failed", self.fail[method])

    def list_phone_numbers(self):
        self._check("list_phone_numbers")
        return self.numbers

    def get_agent(self, agent_id):
        if agent_id not in self.agents:
            raise BolnaError("no agent", 404)
        return self.agents[agent_id]

    def create_agent(self, payload):
        self._check("create_agent")
        agent_id = f"agent-{id(self)}-{len(self.agents) + 1}"
        self.agents[agent_id] = payload
        return {"agent_id": agent_id}

    def update_agent(self, agent_id, payload):
        self._check("update_agent")
        self.agents[agent_id] = payload

    def delete_agent(self, agent_id):
        del self.agents[agent_id]

    def list_dispositions(self, agent_id):
        return list(self.dispositions.get(agent_id, []))

    def bulk_create_dispositions(self, agent_id, rows):
        self._check("bulk_create_dispositions")
        have = self.dispositions.setdefault(agent_id, [])
        have += [{**r, "id": f"d{len(have) + i}-{r['category']}"} for i, r in enumerate(rows)]

    def delete_disposition(self, disposition_id):
        for agent_id, rows in self.dispositions.items():
            self.dispositions[agent_id] = [r for r in rows if r["id"] != disposition_id]

    def set_inbound_agent(self, agent_id, number_id):
        self._check("set_inbound_agent")
        self._number(number_id)["agent_id"] = agent_id

    def unlink_inbound(self, number_id):
        self._check("unlink_inbound")
        self._number(number_id)["agent_id"] = None

    def make_call(self, agent_id, to, from_number=None, user_data=None):
        self._check("make_call")
        self.calls.append((agent_id, to))
        self.user_data = user_data
        return {"execution_id": f"test-{len(self.calls)}"}

    def get_execution(self, execution_id):
        return self.live.get(execution_id)

    def _number(self, number_id):
        return next(n for n in self.numbers if n["id"] == number_id)


class FakePush:
    """Stands in for the browser vendors' push servers."""

    def __init__(self):
        self.sent: list[dict] = []
        self.fail_with = 0

    def __call__(self, **kw):
        if self.fail_with:
            raise WebPushException("no", response=type("R", (), {"status_code": self.fail_with})())
        self.sent.append({"to": kw["subscription_info"]["endpoint"], "ttl": kw["ttl"], **json.loads(kw["data"])})


class World:
    """A running Suno, with a pretend Bolna account per key and a pretend push service."""

    def __init__(self, url: str, **settings):
        self.settings = Settings(
            _env_file=None,
            **{
                "owner_name": "Omkar",
                "owner_phone": "+919800000000",
                "api_token": "api-secret",
                "webhook_token": "hook-secret",
                "lookup_token": "lookup-secret",
                "bolna_api_key": "pool-key",
                "public_base_url": "https://suno.example.com",
                "database_url": url,
                "screen_wait_s": 0,
                "screen_timeout_s": 60,
                **settings,
            },
        )
        self.pool = FakeBolna("+918045550123", "+918045550124")
        self.accounts = {"pool-key": self.pool}
        self.push = FakePush()
        self.sessions = make_sessionmaker(url)
        numbers = Numbers(self.settings, Vault(self.settings.secret), bolna=self._bolna)
        app = create_app(self.settings, self.sessions, Pusher(self.sessions, send=self.push), numbers)
        self.client = TestClient(app, follow_redirects=False)

    def _bolna(self, key: str) -> FakeBolna:
        return self.accounts.get(key) or self._refuse()

    @staticmethod
    def _refuse():
        bad = FakeBolna()
        bad.fail["list_phone_numbers"] = 401
        return bad

    def sign_up(self, name="Asha", phone="98765 00001", **over) -> dict[str, str]:
        r = self.client.post("/api/signup", json={"name": name, "phone": phone, **over})
        assert r.status_code == 200, r.text
        return {"Authorization": "Bearer " + r.json()["token"]}

    def invite(self) -> str:
        return self.client.post("/api/invites", headers=OPERATOR).json()["code"]

    def get(self, path: str, who=OPERATOR) -> dict:
        r = self.client.get("/api" + path, headers=who)
        assert r.status_code == 200, r.text
        return r.json()

    def do(self, path: str, body=None, who=OPERATOR, method="POST"):
        return self.client.request(method, "/api" + path, headers=who, json=body or {})


@pytest.fixture
def world(tmp_path) -> Iterator[World]:
    yield World(f"sqlite:///{tmp_path}/test.db")


@pytest.fixture
def client(world):
    return world.client


def execution(status="completed", id_="exec-1", **over):
    body = {
        "id": id_,
        "agent_id": "agent-1",
        "status": status,
        "conversation_duration": 42,
        "transcript": "assistant: Hi there...\nuser: I'm Riya from TalentHub...",
        "telephony_data": {
            "call_type": "inbound",
            "from_number": "+919900000044",
            "to_number": "+918000000000",
            "recording_url": "https://example.com/rec.wav",
        },
        "extracted_data": {
            "Suno": {
                "call_bucket": {"objective": "Message", "subjective": ""},
                "caller_name": {"subjective": "Riya"},
                "caller_org": {"subjective": "TalentHub"},
                "reason": {"subjective": "Backend role, wants a 15 minute call before Friday."},
                "callback_number": {"subjective": "+919900000044"},
                "urgency": {"objective": "Medium"},
                "caller_is_ai": {"objective": "No"},
            }
        },
    }
    body.update(over)
    return body
