from __future__ import annotations

import json
from typing import Annotated, Any, List, Literal

from cryptography.fernet import Fernet
from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        populate_by_name=True,
    )

    app_env: Literal["dev", "test", "prod"] = "dev"
    redis_url: str = "redis://127.0.0.1:6379/0"
    postgres_url: str = "postgresql://tradingbot:tradingbot@127.0.0.1:5432/tradingbot"
    stale_threshold_seconds: int = Field(default=30, ge=1)
    kite_api_key: str = ""
    kite_api_secret: str = ""
    kite_redirect_url: str = "http://127.0.0.1:8000/auth/callback"
    allow_mock_auth: bool = False
    harness_admin_token: str = ""
    kite_session_enc_key: str = Field(default_factory=lambda: Fernet.generate_key().decode("ascii"))
    live_trading_enabled: bool = False
    live_capital_cap_inr: float = Field(default=0.0, ge=0.0)
    max_ops: int = Field(default=5, ge=1, le=20)
    api_rate_limit_per_sec: int = Field(default=20, ge=1)
    max_candles_per_series: int = Field(default=2000, ge=10)
    enable_stage2_llm: bool = False
    auto_migrate: bool = False
    instruments: Annotated[List[str], NoDecode] = Field(
        default_factory=lambda: [
            "RELIANCE",
            "HDFCBANK",
            "ICICIBANK",
            "INFY",
            "TCS",
            "SBIN",
            "ITC",
            "LT",
            "AXISBANK",
            "BHARTIARTL",
        ]
    )

    @field_validator("instruments", mode="before")
    @classmethod
    def _parse_instruments(cls, value: Any) -> List[str]:
        if isinstance(value, str):
            stripped = value.strip()
            if not stripped:
                return []
            if stripped.startswith("["):
                items = json.loads(stripped)
            else:
                items = stripped.split(",")
            return [str(item).strip().upper() for item in items if str(item).strip()]
        if isinstance(value, (list, tuple, set)):
            return [str(item).strip().upper() for item in value if str(item).strip()]
        raise ValueError("instruments must be a CSV string or sequence of symbols")

    @property
    def kite_session_enc_key_is_ephemeral(self) -> bool:
        """Return True when KITE_SESSION_ENC_KEY fell back to an ephemeral runtime key."""
        return "kite_session_enc_key" not in self.model_fields_set

    @classmethod
    def from_env(cls) -> "Settings":
        return cls()


settings = Settings.from_env()
