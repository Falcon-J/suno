from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """All configuration comes from the environment (or a local .env file)."""

    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    owner_name: str = "Omkar"
    owner_phone: str = ""

    # "screener": the original live screener (ask the owner mid-call, Telegram summary).
    # "broker": the 18 Dec pilot. Lead-taking agent, and an after-call lead card in the Suno app only.
    agent_mode: str = "screener"

    bolna_api_key: str = ""
    bolna_agent_id: str = ""
    bolna_base_url: str = "https://api.bolna.ai"
    telephony_provider: str = "plivo"

    public_base_url: str = ""
    render_external_url: str = ""  # set automatically by Render
    lookup_token: str = ""
    webhook_token: str = ""
    api_token: str = ""
    database_url: str = "sqlite:///./suno.db"
    contacts_file: str = "contacts.yaml"
    webhook_ip_allowlist: str = ""
    quiet_hours: str = ""  # default quiet window, e.g. "22:00-07:00"; /quiet in Telegram overrides it

    # Live screening: each ask_owner tool call waits this long for a tap (Bolna tools must answer
    # within ~10 s), and after screen_timeout_s in total Suno stops waiting and takes a message.
    screen_wait_s: float = 7.0
    screen_timeout_s: float = 25.0

    # Web Push for the web app. Optional: without a key, Suno makes one on first use and keeps it in the database.
    vapid_private_key: str = ""  # PEM
    vapid_subject: str = ""  # mailto: or https: contact for push services; defaults to the server URL

    telegram_bot_token: str = ""
    telegram_chat_id: str = ""

    @property
    def base_url(self) -> str:
        return (self.public_base_url or self.render_external_url or "http://localhost:8000").rstrip("/")

    @property
    def broker_mode(self) -> bool:
        return self.agent_mode.strip().lower() == "broker"

    @property
    def telegram_secret(self) -> str:
        """Secret Telegram echoes back in a header, so only Telegram can post bot updates to us."""
        import hashlib

        seed = f"{self.webhook_token}:{self.telegram_bot_token}"
        return hashlib.sha256(seed.encode()).hexdigest()[:32]

    @property
    def allowed_webhook_ips(self) -> set[str]:
        return {ip.strip() for ip in self.webhook_ip_allowlist.split(",") if ip.strip()}


@lru_cache
def get_settings() -> Settings:
    return Settings()
