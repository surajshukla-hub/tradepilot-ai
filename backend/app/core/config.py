"""Runtime configuration. All values come from the environment; invalid combinations fail at startup."""
from __future__ import annotations

import os
import re
from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import Field, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

SECRET_REF = re.compile(r"^TP_SECRET_[A-Z0-9_]{1,60}$")


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="TP_", extra="ignore")

    # demo: fixtures only, no network. research: live search/AI allowed, mail hard-disabled.
    # live: authorized operations; still needs LIVE_SENDING_ENABLED plus the in-app switch.
    app_mode: Literal["demo", "research", "live"] = "demo"
    database_url: str = "postgresql+psycopg://tradepilot:tradepilot@localhost:5432/tradepilot"
    secret_key: str = ""
    public_base_url: str = "http://localhost:8080"
    allowed_hosts: str = "localhost,127.0.0.1"
    cookie_secure: bool = False
    session_hours: int = Field(12, ge=1, le=168)
    storage_dir: Path = Path("/data/files")
    static_dir: Path | None = None
    log_level: str = "INFO"

    bootstrap_owner_email: str = ""
    bootstrap_owner_password: str = ""
    demo_password: str = ""

    live_sending_enabled: bool = False
    allow_private_mail_hosts: bool = False

    fetch_user_agent: str = "TradePilotAI/1.0 (private research tool)"
    fetch_timeout_seconds: float = Field(10, gt=0, le=60)
    fetch_max_bytes: int = Field(2_000_000, ge=1024, le=20_000_000)
    fetch_max_redirects: int = Field(4, ge=0, le=10)
    fetch_host_delay_seconds: float = Field(1.0, ge=0, le=60)
    fetch_respect_robots: bool = True

    max_upload_bytes: int = Field(10_000_000, ge=1024, le=50_000_000)
    # Server-enforced ceilings. Project limits are clamped to these.
    max_leads: int = 200
    max_queries: int = 40
    max_pages: int = 150
    max_ai_requests: int = 300
    max_ai_tokens: int = 1_000_000

    search_cache_ttl_hours: int = 72
    worker_poll_seconds: float = 1.0
    worker_lease_seconds: int = Field(60, ge=5)
    scheduler_tick_seconds: float = 5.0
    default_timezone: str = "Europe/Budapest"

    @field_validator("static_dir", mode="before")
    @classmethod
    def _blank_path(cls, v):
        return v or None

    @model_validator(mode="after")
    def _check(self):
        if len(self.secret_key) < 32:
            raise ValueError("TP_SECRET_KEY must be set to at least 32 random characters (run the setup script)")
        if self.live_sending_enabled and self.app_mode != "live":
            raise ValueError("TP_LIVE_SENDING_ENABLED=true is only valid with TP_APP_MODE=live")
        if self.app_mode != "demo" and self.demo_password:
            raise ValueError("TP_DEMO_PASSWORD must be empty outside demo mode")
        if not self.public_base_url.startswith(("http://localhost", "http://127.0.0.1")):
            if not self.public_base_url.startswith("https://"):
                raise ValueError("TP_PUBLIC_BASE_URL must be https:// unless it is localhost")
            if not self.cookie_secure:
                raise ValueError("TP_COOKIE_SECURE=true is required for a remote (https) deployment")
        return self

    @property
    def is_demo(self) -> bool:
        return self.app_mode == "demo"

    @property
    def host_list(self) -> list[str]:
        return [h.strip() for h in self.allowed_hosts.split(",") if h.strip()]


@lru_cache
def get_settings() -> Settings:
    return Settings()


def resolve_secret(ref: str | None) -> str | None:
    """Secrets are never stored in the database: only the NAME of a TP_SECRET_* variable is.

    The prefix stops an administrator form from reading unrelated variables such as the database URL.
    NAME_FILE is honoured for Docker secret mounts.
    """
    if not ref or not SECRET_REF.match(ref):
        return None
    path = os.environ.get(ref + "_FILE")
    if path:
        try:
            return Path(path).read_text().strip() or None
        except OSError:
            return None
    return os.environ.get(ref) or None
