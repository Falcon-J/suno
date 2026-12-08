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

    def list_dispositions(self, agent_id):
        return []

    def list_phone_numbers(self):
        return getattr(self, "numbers", [])

    def set_inbound_agent(self, agent_id, phone_number_id):
        self.linked = (agent_id, phone_number_id)
        for n in getattr(self, "numbers", []):
            if n["id"] == phone_number_id:
                n["agent_id"] = agent_id

    def get_agent(self, agent_id):
        return self.created[-1] if self.created else {}

    def get_execution_log(self, execution_id):
        return {
            "data": [
                {"component": "llm", "type": "response", "data": "Hello, who is calling?"},
                {"component": "tool", "type": "request", "tool_name": "ask_owner", "data": '{"call_sid": "abc"}'},
            ]
        }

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


def test_quiet_hours_window():
    from datetime import datetime

    from app.caller_vars import TZ, caller_vars

    night = datetime(2026, 12, 8, 23, 30, tzinfo=TZ)
    day = datetime(2026, 12, 8, 15, 0, tzinfo=TZ)
    assert caller_vars(None, "22:00-07:00", night)["quiet_hours"] == "yes"
    assert caller_vars(None, "22:00-07:00", day)["quiet_hours"] == "no"
    assert caller_vars(None, "13:00-17:00", day)["quiet_hours"] == "yes"
    assert caller_vars(None, "garbage", night)["quiet_hours"] == "no"
    assert caller_vars(None, "", night)["quiet_hours"] == "no"


def test_quiet_command(tmp_path):
    _, _, cmds, _ = make(tmp_path)
    assert "off" in cmds.handle("/quiet")
    assert "22:00-07:00" in cmds.handle("/quiet 22:00-07:00")
    assert cmds.quiet_window() == "22:00-07:00"
    assert "24-hour" in cmds.handle("/quiet late")
    cmds.handle("/quiet off")
    assert cmds.quiet_window() == ""


def test_block_and_remove_by_name(tmp_path):
    _, _, cmds, _ = make(tmp_path)
    assert "Blocked saved" in cmds.handle("/block +91 14000 00001")
    assert "🚫" in cmds.handle("/contacts")
    cmds.handle("/vip +91 98000 00001 Omkar")
    assert "Removed Omkar" in cmds.handle("/remove omkar")


def test_sync_replaces_our_dispositions(tmp_path):
    class B(FakeBolna):
        deleted = []

        def list_dispositions(self, agent_id):
            return [{"id": "d1", "name": "caller_name"}, {"id": "d2", "name": "someone_elses"}]

        def delete_disposition(self, did):
            self.deleted.append(did)

    bolna = B()
    _, _, cmds, _ = make(tmp_path, bolna)
    cmds.handle("/setup")
    assert "7 extractions" in cmds.handle("/sync")
    assert bolna.deleted == ["d1"]


def test_summary_buttons_make_vip(tmp_path):
    from tests.conftest import execution

    settings, sessions, cmds, _ = make(tmp_path)
    notifier = FakeNotifier()
    from app.contacts import ContactBook

    client = TestClient(create_app(settings, notifier, ContactBook([]), sessions, cmds))
    client.post("/webhook?token=wt", json=execution())
    (row,) = notifier.buttons[0]
    assert [b["text"] for b in row] == ["▶️ Recording", "⭐ Make VIP", "🚫 Block"]

    hdr = {"X-Telegram-Bot-Api-Secret-Token": settings.telegram_secret}
    cb = {"callback_query": {"id": "c1", "from": {"id": 42}, "data": "vip:exec-1"}}
    client.post("/telegram", json=cb, headers=hdr)
    assert notifier.callbacks == ["⭐ Riya is now a VIP"]
    r = client.get("/lookup", params={"contact_number": "+919900000044"}, headers={"Authorization": "Bearer lt"})
    assert r.json()["is_vip"] == "yes"


def test_testcall_to_saved_vip_passes_their_details(tmp_path):
    _, _, cmds, bolna = make(tmp_path)
    cmds.handle("/setup")
    cmds.handle("/vip +91 98000 00007 Rahul")
    reply = cmds.handle("/testcall +919800000007")
    assert "Rahul" in reply and "VIP" in reply
    vars_ = bolna.calls[0][2]
    assert vars_["caller_name"] == "Rahul" and vars_["is_vip"] == "yes"


def test_screen_toggle_reaches_call_variables(tmp_path):
    _, _, cmds, bolna = make(tmp_path)
    cmds.handle("/setup")
    assert "on" in cmds.handle("/screen")
    assert "off" in cmds.handle("/screen off")
    cmds.handle("/testcall +919800000007")
    assert bolna.calls[0][2]["screening"] == "off"
    assert bolna.calls[0][2]["caller_number"] == "+919800000007"


def test_trace_shows_agent_tools_and_tool_calls(tmp_path):
    _, _, cmds, _ = make(tmp_path)
    cmds.handle("/setup")
    out = cmds.handle("/trace ex-1")
    assert "ask_owner ✅" in out
    assert "tool request ask_owner" in out and "abc" in out


def test_sync_always_replies_even_if_extractions_fail(tmp_path):
    class Flaky(FakeBolna):
        def list_dispositions(self, agent_id):
            raise ValueError("boom")

    _, _, cmds, _ = make(tmp_path, bolna=Flaky())
    cmds.handle("/setup")
    out = cmds.handle("/sync")
    assert "Synced" in out and "Extractions not updated" in out


def test_unexpected_error_is_reported_not_swallowed(tmp_path):
    class Broken(FakeBolna):
        def update_agent(self, agent_id, payload):
            raise TimeoutError("read timed out")

    _, _, cmds, _ = make(tmp_path, bolna=Broken())
    cmds.handle("/setup")
    assert "TimeoutError" in cmds.handle("/sync")


def test_number_links_the_only_number_and_shows_forwarding_codes(tmp_path):
    _, _, cmds, bolna = make(tmp_path)
    cmds.handle("/setup")
    assert "No phone number" in cmds.handle("/number")
    bolna.numbers = [{"id": "pn-1", "phone_number": "+912240001234", "agent_id": None}]
    out = cmds.handle("/number")
    assert bolna.linked == ("agent-123", "pn-1")
    assert "**61*+912240001234**15#" in out and "##67#" in out
    assert "already linked" in cmds.handle("/number")


def test_sync_refuses_a_payload_that_would_break_calls(tmp_path, monkeypatch):
    import app.telegram_bot as tb

    _, _, cmds, bolna = make(tmp_path)
    cmds.handle("/setup")
    monkeypatch.setattr(tb, "check_tool_variables", lambda p: ["ask_owner: %(execution_id)s will fail"])
    out = cmds.handle("/sync")
    assert "Not synced" in out and not bolna.updated
