from functools import lru_cache
from zoneinfo import ZoneInfo

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    app_version: str = "dev"
    base_url: str = "http://localhost:8000"
    secret_key: str = "dev-secret-change-me"
    database_url: str = "sqlite:////data/agenda.db"
    tz: str = "Europe/Rome"

    vapid_public_key: str = ""
    vapid_private_key: str = ""
    vapid_subject: str = "mailto:admin@example.it"

    eink_key: str = ""
    # Chiave per l'API JSON completa (Home Assistant); vuota = solo con login admin
    api_key: str = ""

    backup_dir: str = "/data/backups"
    backup_keep: int = 14  # quanti backup giornalieri tenere

    # Disattivabile nei test e per lanciare comandi senza far partire le notifiche
    scheduler_enabled: bool = True

    # Minuti minimi tra due compiti della stessa persona in luoghi diversi
    conflict_minutes: int = 20

    @property
    def zone(self) -> ZoneInfo:
        return ZoneInfo(self.tz)


@lru_cache
def get_settings() -> Settings:
    return Settings()
