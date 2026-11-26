"""Static process configuration, read from environment variables (prefix ``JARVIS_``) and an optional ``.env``.

Runtime-tunable trading/risk parameters are *not* here: they live in the database (see ``core/settings_store.py``)
so they can be changed from the UI without a restart, and every change is audited.
"""
from __future__ import annotations

import base64
import hashlib
import os
import secrets
from functools import cached_property
from pathlib import Path
from typing import Literal

from pydantic import AliasChoices, Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from jarvis import __version__

DEFAULT_LLM_MODEL = "claude-opus-5-5"


class Config(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="JARVIS_", env_file=".env", extra="ignore", populate_by_name=True)

    env: Literal["development", "production", "test"] = "development"
    data_dir: Path = Path("./data")
    database_url: str | None = None
    secret_key: SecretStr | None = None

    host: str = "127.0.0.1"
    port: int = 8000
    public_url: str | None = None          # e.g. https://jarvis.example.com — used for origin checks and push
    cookie_secure: bool | None = None       # default: True when public_url is https
    session_ttl_hours: int = 72
    trusted_proxies: str = "127.0.0.1"     # comma list; X-Forwarded-For is honoured only from these
    allowed_origins: str = ""               # extra browser origins allowed to call the API (comma list)

    admin_username: str | None = None       # bootstrap the first admin on an empty database
    admin_password: SecretStr | None = None
    setup_token: SecretStr | None = None    # otherwise generated and written to <data_dir>/setup-token.txt

    timezone: str = "UTC"                   # display timezone sent to the UI
    log_level: str = "INFO"

    start_agents: bool = True               # run the 15-agent runtime in this process
    live_data: bool = True                  # connect to real market data on startup
    paper_starting_balance: float = 100_000.0
    base_currency: str = "USD"

    crypto_provider: Literal["coinbase", "kraken"] = "coinbase"
    crypto_fallback_provider: Literal["coinbase", "kraken", "none"] = "kraken"

    # --- Broker sandboxes / data with keys (standard names, no JARVIS_ prefix required) ---
    oanda_api_token: SecretStr | None = Field(None, validation_alias=AliasChoices("OANDA_API_TOKEN", "JARVIS_OANDA_API_TOKEN"))
    oanda_account_id: str | None = Field(None, validation_alias=AliasChoices("OANDA_ACCOUNT_ID", "JARVIS_OANDA_ACCOUNT_ID"))
    alpaca_api_key_id: str | None = Field(None, validation_alias=AliasChoices("ALPACA_API_KEY_ID", "APCA_API_KEY_ID", "JARVIS_ALPACA_API_KEY_ID"))
    alpaca_api_secret_key: SecretStr | None = Field(
        None, validation_alias=AliasChoices("ALPACA_API_SECRET_KEY", "APCA_API_SECRET_KEY", "JARVIS_ALPACA_API_SECRET_KEY"))
    alpaca_data_feed: Literal["iex", "sip"] = "iex"

    # --- Language model (optional; everything works without it in deterministic mode) ---
    anthropic_api_key: SecretStr | None = Field(None, validation_alias=AliasChoices("ANTHROPIC_API_KEY", "JARVIS_ANTHROPIC_API_KEY"))
    llm_enabled: bool = True
    llm_model: str = DEFAULT_LLM_MODEL
    llm_effort: Literal["low", "medium", "high", "xhigh", "max"] = "low"
    llm_timeout_seconds: float = 60.0

    # --- Intelligence sources ---
    sec_user_agent: str | None = None       # SEC EDGAR requires "Company/App contact@domain"; unset = SEC fundamentals off
    news_feeds: str | None = None           # override: "Name|url|category;Name|url|category"

    # --- Web push ---
    vapid_subject: str | None = None        # mailto: or https: contact for push services

    web_dist: Path | None = None            # built frontend; defaults to ./web/dist or the packaged copy

    @field_validator("data_dir", mode="before")
    @classmethod
    def _expand(cls, v):
        return Path(os.path.expanduser(str(v)))

    # ------------------------------------------------------------------ derived values
    @property
    def is_production(self) -> bool:
        return self.env == "production"

    @property
    def resolved_database_url(self) -> str:
        if self.database_url:
            url = self.database_url
            if url.startswith("postgres://"):
                url = "postgresql+asyncpg://" + url[len("postgres://"):]
            elif url.startswith("postgresql://"):
                url = "postgresql+asyncpg://" + url[len("postgresql://"):]
            return url
        self.data_dir.mkdir(parents=True, exist_ok=True)
        return f"sqlite+aiosqlite:///{(self.data_dir / 'jarvis.db').resolve()}"

    @property
    def secure_cookies(self) -> bool:
        if self.cookie_secure is not None:
            return self.cookie_secure
        return bool(self.public_url and self.public_url.startswith("https://"))

    @cached_property
    def secret(self) -> bytes:
        """Server secret: env in production (required), else generated once and kept in the data dir (0600)."""
        if self.secret_key is not None and self.secret_key.get_secret_value():
            return self.secret_key.get_secret_value().encode()
        if self.is_production:
            raise RuntimeError("JARVIS_SECRET_KEY must be set in production")
        self.data_dir.mkdir(parents=True, exist_ok=True)
        path = self.data_dir / "secret.key"
        if path.exists():
            return path.read_text().strip().encode()
        value = secrets.token_urlsafe(48)
        path.write_text(value)
        try:
            os.chmod(path, 0o600)
        except OSError:
            pass
        return value.encode()

    @cached_property
    def fernet_key(self) -> bytes:
        digest = hashlib.sha256(b"jarvis-fernet-v1:" + self.secret).digest()
        return base64.urlsafe_b64encode(digest)

    @property
    def oanda_configured(self) -> bool:
        return bool(self.oanda_api_token and self.oanda_api_token.get_secret_value() and self.oanda_account_id)

    @property
    def alpaca_configured(self) -> bool:
        return bool(self.alpaca_api_key_id and self.alpaca_api_secret_key and self.alpaca_api_secret_key.get_secret_value())

    @property
    def llm_available(self) -> bool:
        return bool(self.llm_enabled and self.anthropic_api_key and self.anthropic_api_key.get_secret_value())

    @property
    def user_agent(self) -> str:
        return f"JarvisTradingPlatform/{__version__}"

    @property
    def resolved_web_dist(self) -> Path | None:
        candidates = []
        if self.web_dist:
            candidates.append(self.web_dist)
        here = Path(__file__).resolve().parent
        candidates += [here / "web_dist", here.parent / "web" / "dist"]
        for c in candidates:
            if (c / "index.html").exists():
                return c
        return None

    @property
    def origin_allowlist(self) -> set[str]:
        out = {o.strip().rstrip("/") for o in self.allowed_origins.split(",") if o.strip()}
        if self.public_url:
            out.add(self.public_url.rstrip("/"))
        if not self.is_production:
            out |= {"http://localhost:5173", "http://127.0.0.1:5173"}
        return out

    def is_trusted_proxy(self, ip: str | None) -> bool:
        """X-Forwarded-* headers are honoured only from these peers ('*', exact IPs or CIDR networks)."""
        import ipaddress
        if not ip:
            return False
        for entry in (p.strip() for p in self.trusted_proxies.split(",")):
            if not entry:
                continue
            if entry == "*":
                return True
            try:
                if ipaddress.ip_address(ip) in ipaddress.ip_network(entry, strict=False):
                    return True
            except ValueError:
                if ip == entry:
                    return True
        return False

    def production_problems(self) -> list[str]:
        """Configuration mistakes that make a public deployment unsafe."""
        problems = []
        if not self.is_production:
            return problems
        secret = self.secret_key.get_secret_value() if self.secret_key else ""
        if not secret:
            problems.append("JARVIS_SECRET_KEY is not set")
        elif len(secret) < 32 or secret.lower().startswith("change"):
            problems.append("JARVIS_SECRET_KEY is too weak (use 32+ random characters)")
        if not self.public_url:
            problems.append("JARVIS_PUBLIC_URL is not set (needed for origin checks and push)")
        elif not self.public_url.startswith("https://"):
            problems.append("JARVIS_PUBLIC_URL must be https:// in production")
        if not self.secure_cookies:
            problems.append("cookies would be sent without the Secure flag")
        return problems


def load_config(**overrides) -> Config:
    return Config(**overrides)
