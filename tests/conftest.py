import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.contacts import Contact, ContactBook
from app.db import make_sessionmaker
from app.main import create_app


class FakeNotifier:
    def __init__(self, fail_times: int = 0):
        self.sent: list[tuple[str, bool]] = []
        self.fail_times = fail_times

        self.buttons: list = []
        self.callbacks: list[str] = []

    def send(self, text: str, silent: bool = False, buttons=None) -> bool:
        if self.fail_times > 0:
            self.fail_times -= 1
            return False
        self.sent.append((text, silent))
        self.buttons.append(buttons)
        return True

    def send_message(self, text: str, silent: bool = False, buttons=None) -> int | None:
        return len(self.sent) + 100 if self.send(text, silent, buttons) else None

    def edit_message(self, message_id: int, text: str, buttons=None) -> None:
        self.edits = getattr(self, "edits", [])
        self.edits.append((message_id, text, buttons))

    def answer_callback(self, callback_id: str, text: str) -> None:
        self.callbacks.append(text)


@pytest.fixture
def settings(tmp_path):
    return Settings(
        _env_file=None,
        owner_name="Omkar",
        lookup_token="lookup-secret",
        webhook_token="hook-secret",
        api_token="api-secret",
        database_url=f"sqlite:///{tmp_path}/test.db",
    )


@pytest.fixture
def contacts():
    return ContactBook(
        [
            Contact(name="Aai", number="+919800000001", relation="mother", vip=True),
            Contact(name="Karan", number="+919800000002", relation="friend", vip=False),
        ]
    )


@pytest.fixture
def notifier():
    return FakeNotifier()


@pytest.fixture
def client(settings, contacts, notifier):
    app = create_app(settings, notifier, contacts, make_sessionmaker(settings.database_url))
    return TestClient(app)


def execution(status="completed", id_="exec-1", **over):
    body = {
        "id": id_,
        "agent_id": "agent-1",
        "status": status,
        "conversation_duration": 42,
        "transcript": "assistant: Hi there...\nuser: I'm Riya from TalentHub...",
        "telephony_data": {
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
