from __future__ import annotations

from datetime import datetime
from typing import Dict, List, Literal, Tuple

from pydantic import BaseModel, Field, field_validator

from app.time_utils import ensure_utc


class Tick(BaseModel):
    symbol: str
    instrument_token: int
    ltp: float
    last_traded_quantity: int = 0
    volume: int = 0
    volume_delta: int | None = None
    timestamp: datetime
    bid: float | None = None
    ask: float | None = None
    vwap: float | None = None
    oi: int | None = None
    ohlc: Dict[str, float] | None = None
    lower_circuit: float | None = None
    upper_circuit: float | None = None
    depth: Dict[str, List[Tuple[float, int]]] = Field(default_factory=lambda: {"bids": [], "asks": []})
    depth_orders: Dict[str, List[int]] | None = None

    @field_validator("symbol")
    @classmethod
    def _normalize_symbol(cls, value: str) -> str:
        return value.strip().upper()

    @field_validator("timestamp", mode="before")
    @classmethod
    def _normalize_timestamp(cls, value: datetime | str) -> datetime:
        return ensure_utc(value)


class MarketState(BaseModel):
    symbol: str
    instrument_token: int
    ltp: float = 0.0
    volume: int = 0
    volume_delta: int = 0
    timestamp: datetime | None = None
    bid: float = 0.0
    ask: float = 0.0
    spread: float = 0.0
    is_circuit_locked: bool = False
    lower_circuit: float | None = None
    upper_circuit: float | None = None
    depth: Dict[str, List[Tuple[float, int]]] = Field(default_factory=lambda: {"bids": [], "asks": []})
    market_data_status: str = "FRESH"

    @field_validator("symbol")
    @classmethod
    def _normalize_symbol(cls, value: str) -> str:
        return value.strip().upper()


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
    price_basis: Literal["RAW", "ADJUSTED"] = "ADJUSTED"
    volume_basis: Literal["DELTA", "CUMULATIVE"] = "DELTA"
    is_closed: bool = False
    source: str = "broker"
    created_at: datetime | None = None

    @field_validator("symbol")
    @classmethod
    def _normalize_symbol(cls, value: str) -> str:
        return value.strip().upper()

    @field_validator("ts", mode="before")
    @classmethod
    def _normalize_ts(cls, value: datetime | str) -> datetime:
        return ensure_utc(value)
