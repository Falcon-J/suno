from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """All configuration comes from the environment (or a local .env file)."""

    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    owner_name: str = "Omkar"
    owner_phone: str = ""

    bolna_api_key: str = ""
    bolna_agent_id: str = ""
    bolna_base_url: str = "https://api.bolna.ai"
    telephony_provider: str = "plivo"

    public_base_url: str = "http://localhost:8000"
    lookup_token: str = ""
    webhook_token: str = ""
    api_token: str = ""
    database_url: str = "sqlite:///./pickup.db"
    contacts_file: str = "contacts.yaml"
    webhook_ip_allowlist: str = ""

    telegram_bot_token: str = ""
    telegram_chat_id: str = ""

    @property
    def allowed_webhook_ips(self) -> set[str]:
        return {ip.strip() for ip in self.webhook_ip_allowlist.split(",") if ip.strip()}


@lru_cache
def get_settings() -> Settings:
    return Settings()
