from enum import Enum
from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict


class AppMode(str, Enum):
    local = "local"
    cloud = "cloud"


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    app_mode: AppMode = AppMode.local
    database_url: str = "sqlite:///./data/uv_pizzeria.db"
    secret_key: str = "dev-insecure-key"
    host: str = "0.0.0.0"
    port: int = 8000
    debug: bool = False

    # ---- spojenie lokálny server ↔ cloud (Etapa 7) ----
    # spoločný tajný token – rovnaký na oboch stranách; prázdny = synchronizácia vypnutá
    sync_token: str = ""
    # len lokálny server: adresa cloudu, napr. http://127.0.0.1:9000 (prázdne = bez cloudu)
    cloud_url: str = ""
    sync_wait_s: int = 15
    # lokálny server: raz denne anonymizácia / mazanie osobných údajov (SPEC 10); testy ju vypínajú
    retention_task: bool = True
    # cloud: max. webových objednávok z jednej IP za 10 minút (záťažový test ho zvyšuje)
    order_rate_limit: int = 5
    # len cloud: z ktorých stránok smie web volať API (CORS), čiarkou oddelené / regulárny výraz
    cors_origins: str = ""
    cors_origin_regex: str = ""


@lru_cache
def get_settings() -> Settings:
    return Settings()
