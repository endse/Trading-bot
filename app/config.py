from __future__ import annotations

from dataclasses import dataclass, field
from typing import List, Optional


@dataclass
class Settings:
    redis_url: str = "redis://localhost:6379/0"
    postgres_url: str = "postgresql://tradingbot:tradingbot@localhost:5432/tradingbot"
    stale_threshold_seconds: int = 30
    kite_api_key: str = ""
    kite_api_secret: str = ""
    kite_redirect_url: str = "http://localhost:8000/auth/callback"
    instruments: List[str] = field(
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


settings = Settings()
