from fastapi.testclient import TestClient

from app.config import Settings
from app.db import make_sessionmaker
from app.main import create_app
from app.telegram_bot import TelegramCommands
from tests.conftest import FakeNotifier


class FakeBolna:
    def __init__(self, agents=None):
        self.agents = agents or []
        self.created = []
        self.updated = []
        self.dispositions = []
        self.calls = []

    def list_agents(self):
        return self.agents

    def create_agent(self, payload):
        self.created.append(payload)
        return {"agent_id": "agent-123", "state": "created"}

    def bulk_create_dispositions(self, agent_id, items):
        self.dispositions.append((agent_id, len(items)))

    def update_agent(self, agent_id, payload):
        self.updated.append(agent_id)

    def make_call(self, agent_id, to, from_number=None, user_data=None):
        self.calls.append((agent_id, to, user_data))
        return {"execution_id": "ex-9"}


def make(tmp_path, bolna=None, **over):
    base = dict(
        _env_file=None,
        owner_name="Omkar",
        owner_phone="+919800000000",
        bolna_api_key="k",
        lookup_token="lt",
        webhook_token="wt",
        telegram_bot_token="bot",
        telegram_chat_id="42",
        public_base_url="https://suno.example.com",
        database_url=f"sqlite:///{tmp_path}/t.db",
    )
    base.update(over)
    settings = Settings(**base)
    sessions = make_sessionmaker(settings.database_url)
    bolna = bolna or FakeBolna()
    from app.contacts import ContactBook

    cmds = TelegramCommands(settings, sessions, ContactBook([]), bolna_factory=lambda: bolna)
    return settings, sessions, cmds, bolna


def test_setup_creates_agent_once(tmp_path):
    _, _, cmds, bolna = make(tmp_path)
    out = cmds.handle("/setup")
    assert "Created" in out and "agent-123" in out
    assert bolna.dispositions == [("agent-123", 7)]
    cfg = bolna.created[0]["agent_config"]
    assert cfg["ingest_source_config"]["source_url"] == "https://suno.example.com/lookup"
    assert "already exists" in cmds.handle("/setup")
    assert len(bolna.created) == 1


def test_agent_found_by_name_after_database_reset(tmp_path):
    bolna = FakeBolna(agents=[{"id": "old-1", "agent_name": "Suno for Omkar"}])
    _, _, cmds, _ = make(tmp_path, bolna)
    assert "already exists" in cmds.handle("/setup")
    assert "old-1" in cmds.handle("/sync") and bolna.updated == ["old-1"]


def test_setup_needs_api_key(tmp_path):
    _, _, cmds, _ = make(tmp_path, bolna_api_key="")
    assert "BOLNA_API_KEY" in cmds.handle("/setup")


def test_contacts_commands(tmp_path):
    _, _, cmds, _ = make(tmp_path)
    assert "VIP saved: Aai" in cmds.handle("/vip 98000 00001 Aai")
    assert "Usage" in cmds.handle("/vip")
    assert "+919800000001" in cmds.handle("/contacts")
    assert "Removed" in cmds.handle("/remove 98000 00001")
    assert "No saved contacts" in cmds.handle("/contacts")


def test_testcall_uses_owner_phone_by_default(tmp_path):
    _, _, cmds, bolna = make(tmp_path)
    cmds.handle("/setup")
    assert "Calling +919800000000" in cmds.handle("/testcall")
    assert bolna.calls[0][2]["greeting"] == "Hi there"


def test_unknown_command_and_escaping(tmp_path):
    _, _, cmds, _ = make(tmp_path)
    assert "Unknown command" in cmds.handle("/nope")
    assert "<script>" not in cmds.handle("/vip +919800000009 <script>x</script>")


def test_telegram_endpoint_auth_and_owner_only(tmp_path):
    settings, sessions, cmds, _ = make(tmp_path)
    notifier = FakeNotifier()
    from app.contacts import ContactBook

    client = TestClient(create_app(settings, notifier, ContactBook([]), sessions, cmds))
    body = {"message": {"chat": {"id": 42}, "text": "/vip +919800000001 Aai"}}
    assert client.post("/telegram", json=body).status_code == 401
    hdr = {"X-Telegram-Bot-Api-Secret-Token": settings.telegram_secret}
    client.post("/telegram", json={"message": {"chat": {"id": 7}, "text": "/contacts"}}, headers=hdr)
    assert notifier.sent == []  # stranger ignored
    client.post("/telegram", json=body, headers=hdr)
    assert "VIP saved" in notifier.sent[0][0]

    # a contact saved from Telegram is used by /lookup
    r = client.get("/lookup", params={"contact_number": "9800000001"}, headers={"Authorization": "Bearer lt"})
    assert r.json()["is_vip"] == "yes" and r.json()["caller_name"] == "Aai"


def test_trial_account_error_is_explained(tmp_path):
    from agent.bolna import BolnaError

    class TrialBolna(FakeBolna):
        def make_call(self, *a, **k):
            raise BolnaError(
                'POST /call -> 400: {"message":"Trial accounts can only make calls to verified phone numbers."}'
            )

    _, _, cmds, _ = make(tmp_path, TrialBolna())
    cmds.handle("/setup")
    assert "verify your number" in cmds.handle("/testcall").lower()
