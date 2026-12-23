from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Server settings, from the environment or a local .env file.

    Only things about the server live here. Everything about a person (name, phone, number, how Suno
    answers) is on their account and set in the app.
    """

    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    # The operator's token: signs whoever runs this server in to their own account.
    api_token: str = ""
    secret_key: str = ""  # encrypts people's Bolna keys; defaults to api_token
    # The operator's Bolna account. Numbers on it that nobody uses are what invited people get.
    bolna_api_key: str = ""
    bolna_base_url: str = "https://api.bolna.ai"
    telephony_provider: str = "plivo"

    public_base_url: str = ""
    render_external_url: str = ""  # set automatically by Render
    database_url: str = "sqlite:///./suno.db"
    webhook_ip_allowlist: str = ""

    # Live screening: each ask_owner tool call waits this long for a tap (Bolna tools must answer
    # within ~10 s), and after screen_timeout_s in total Suno stops waiting and takes a message.
    screen_wait_s: float = 7.0
    screen_timeout_s: float = 25.0

    # Web Push. Optional: without a key, Suno makes one on first use and keeps it in the database.
    vapid_private_key: str = ""  # PEM
    vapid_subject: str = ""  # mailto: or https: contact for push services; defaults to the server URL

    # From the single-user version. Read once, to turn that setup into the operator's account.
    owner_name: str = ""
    owner_phone: str = ""
    agent_mode: str = "screener"
    bolna_agent_id: str = ""
    lookup_token: str = ""
    webhook_token: str = ""

    @property
    def base_url(self) -> str:
        return (self.public_base_url or self.render_external_url or "http://localhost:8000").rstrip("/")

    @property
    def local(self) -> bool:
        return self.base_url.startswith("http://localhost")

    @property
    def operator_token(self) -> str:
        return self.api_token or ("dev" if self.local else "")

    @property
    def secret(self) -> str:
        return self.secret_key or self.operator_token

    @property
    def allowed_webhook_ips(self) -> set[str]:
        return {ip.strip() for ip in self.webhook_ip_allowlist.split(",") if ip.strip()}


@lru_cache
def get_settings() -> Settings:
    return Settings()
