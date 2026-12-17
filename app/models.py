from __future__ import annotations

from datetime import datetime
from typing import Any, Dict, List, Optional, Tuple

from pydantic import BaseModel, Field


class Tick(BaseModel):
    symbol: str
    instrument_token: int
    ltp: float
    last_traded_quantity: int = 0
    volume: int = 0
    timestamp: datetime
    bid: float | None = None
    ask: float | None = None
    depth: Dict[str, List[Tuple[float, int]]] = Field(default_factory=lambda: {"bids": [], "asks": []})


class MarketState(BaseModel):
    symbol: str
    instrument_token: int
    ltp: float = 0.0
    volume: int = 0
    timestamp: datetime | None = None
    bid: float = 0.0
    ask: float = 0.0
    spread: float = 0.0
    depth: Dict[str, List[Tuple[float, int]]] = Field(default_factory=lambda: {"bids": [], "asks": []})
    market_data_status: str = "FRESH"


class Candle(BaseModel):
    symbol: str
    instrument_token: int
    timeframe: str
    ts: datetime
    open: float
    high: float
    low: float
    close: float
    volume: int
    source: str = "broker"
    created_at: datetime | None = None
