from __future__ import annotations

from datetime import datetime
from typing import Dict, List, Literal, Tuple

from pydantic import BaseModel, Field, field_validator, model_validator

from app.time_utils import ensure_utc


class Tick(BaseModel):
    symbol: str
    instrument_token: int = Field(ge=0)
    ltp: float = Field(ge=0.0, allow_inf_nan=False)
    last_traded_quantity: int = Field(default=0, ge=0)
    volume: int = Field(default=0, ge=0)
    volume_delta: int | None = Field(default=None, ge=0)
    timestamp: datetime
    bid: float | None = Field(default=None, ge=0.0, allow_inf_nan=False)
    ask: float | None = Field(default=None, ge=0.0, allow_inf_nan=False)
    vwap: float | None = Field(default=None, ge=0.0, allow_inf_nan=False)
    oi: int | None = Field(default=None, ge=0)
    ohlc: Dict[str, float] | None = None
    lower_circuit: float | None = Field(default=None, ge=0.0, allow_inf_nan=False)
    upper_circuit: float | None = Field(default=None, ge=0.0, allow_inf_nan=False)
    depth: Dict[str, List[Tuple[float, int]]] = Field(default_factory=lambda: {"bids": [], "asks": []})
    depth_orders: Dict[str, List[int]] | None = None

    @field_validator("symbol")
    @classmethod
    def _normalize_symbol(cls, value: str) -> str:
        cleaned = value.strip().upper()
        if not cleaned:
            raise ValueError("symbol must be a non-empty string")
        return cleaned

    @field_validator("timestamp", mode="before")
    @classmethod
    def _normalize_timestamp(cls, value: datetime | str) -> datetime:
        return ensure_utc(value)

    @model_validator(mode="after")
    def _validate_book(self) -> "Tick":
        if (
            self.bid is not None
            and self.ask is not None
            and self.bid > 0.0
            and self.ask > 0.0
            and self.bid > self.ask
        ):
            raise ValueError("bid cannot exceed ask when both sides are quoted")
        return self


class TickIngest(Tick):
    """Strict HTTP ingestion contract requiring a strictly positive trade price."""

    ltp: float = Field(gt=0.0, allow_inf_nan=False)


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
