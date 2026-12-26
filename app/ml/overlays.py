from __future__ import annotations

import logging
import math
from dataclasses import dataclass, replace
from datetime import datetime, time, timezone
from typing import Any, Mapping
from zoneinfo import ZoneInfo

from app.harness.events import FeatureSnapshot, MarketEvent, OrderIntent, PortfolioView, RegimeSnapshot
from app.storage import RedisStateStore
from app.time_utils import ensure_utc

logger = logging.getLogger(__name__)
IST = ZoneInfo("Asia/Kolkata")


def prior_redis_key(symbol: str) -> str:
    return f"harness:prior:{symbol.strip().upper()}"


def overlay_redis_key(symbol: str) -> str:
    return f"harness:overlay:{symbol.strip().upper()}"


def compute_prior_ttl_seconds(bar_interval_seconds: int) -> int:
    """Fail-open TTL policy for bar-close priors: ``max(ceil(2.5 * interval), 180s)``."""
    safe_interval = max(1, int(bar_interval_seconds))
    return max(int(math.ceil(2.5 * safe_interval)), 180)


def compute_filing_veto_ttl_seconds(
    published_ts_utc: datetime,
    as_of_ts_utc: datetime,
    *,
    default_intraday_ttl_seconds: int = 1800,
) -> int:
    """Compute veto TTL with pre-market ``08:30–09:00 IST`` hold through ``09:45 IST``.

    - Overnight/pre-market filings received before ``09:00 IST`` hold their veto through
      the ``09:15–09:45 IST`` opening imbalance window (minimum ``180s``).
    - Continuous-session intraday filings use ``default_intraday_ttl_seconds`` (``1800s`` / 30m).
    """
    pub_utc = ensure_utc(published_ts_utc)
    now_utc = ensure_utc(as_of_ts_utc)
    pub_ist = pub_utc.astimezone(IST)
    now_ist = now_utc.astimezone(IST)

    # Pre-market / overnight screening before 09:00 IST on the current IST trading day
    if now_ist.time() < time(9, 45) and (
        pub_ist.date() < now_ist.date() or pub_ist.time() < time(9, 0)
    ):
        hold_until_ist = datetime.combine(now_ist.date(), time(9, 45, 0), tzinfo=IST)
        remaining = int(math.ceil((hold_until_ist.astimezone(timezone.utc) - now_utc).total_seconds()))
        return max(180, remaining)

    return max(180, int(default_intraday_ttl_seconds))


def _parse_iso_utc(raw: Any) -> datetime:
    if isinstance(raw, datetime):
        return ensure_utc(raw)
    if not isinstance(raw, str):
        raise ValueError(f"Expected ISO UTC datetime string, got {type(raw).__name__}")
    dt = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    if dt.tzinfo is None:
        raise ValueError(f"Naive datetime rejected in overlay payload: {raw!r}")
    return dt.astimezone(timezone.utc)


@dataclass(frozen=True)
class BarClosePrior:
    """Async bar-close return & volatility prior written to ``harness:prior:{SYMBOL}``."""

    symbol: str
    timeframe: str
    as_of_ts: datetime
    expected_ret_bps: float
    pred_vol_bps: float
    direction_prob_up: float
    model_id: str
    expires_at: datetime

    def __post_init__(self) -> None:
        object.__setattr__(self, "symbol", self.symbol.strip().upper())
        object.__setattr__(self, "as_of_ts", ensure_utc(self.as_of_ts))
        object.__setattr__(self, "expires_at", ensure_utc(self.expires_at))
        if not (0.0 <= float(self.direction_prob_up) <= 1.0):
            raise ValueError(f"direction_prob_up must be within [0, 1], got {self.direction_prob_up}")
        if float(self.pred_vol_bps) < 0.0:
            raise ValueError(f"pred_vol_bps must be non-negative, got {self.pred_vol_bps}")

    def is_expired(self, now_utc: datetime) -> bool:
        return ensure_utc(now_utc) >= self.expires_at

    def to_dict(self) -> dict[str, Any]:
        return {
            "symbol": self.symbol,
            "timeframe": self.timeframe,
            "as_of_ts": self.as_of_ts.isoformat(),
            "expected_ret_bps": round(float(self.expected_ret_bps), 4),
            "pred_vol_bps": round(float(self.pred_vol_bps), 4),
            "direction_prob_up": round(float(self.direction_prob_up), 6),
            "model_id": self.model_id,
            "expires_at": self.expires_at.isoformat(),
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "BarClosePrior":
        return cls(
            symbol=str(data["symbol"]),
            timeframe=str(data["timeframe"]),
            as_of_ts=_parse_iso_utc(data["as_of_ts"]),
            expected_ret_bps=float(data["expected_ret_bps"]),
            pred_vol_bps=float(data["pred_vol_bps"]),
            direction_prob_up=float(data["direction_prob_up"]),
            model_id=str(data["model_id"]),
            expires_at=_parse_iso_utc(data["expires_at"]),
        )


@dataclass(frozen=True)
class FilingVetoOverlay:
    """Async corporate-filing veto written to ``harness:overlay:{SYMBOL}``."""

    symbol: str
    as_of_ts: datetime
    veto_active: bool
    risk_scale: float
    severity: str
    category: str
    headline_sha256: str
    sanitized_summary: str
    model_id: str
    expires_at: datetime

    def __post_init__(self) -> None:
        object.__setattr__(self, "symbol", self.symbol.strip().upper())
        object.__setattr__(self, "as_of_ts", ensure_utc(self.as_of_ts))
        object.__setattr__(self, "expires_at", ensure_utc(self.expires_at))
        scale = float(self.risk_scale)
        if not (0.0 <= scale <= 1.0):
            raise ValueError(f"risk_scale must be within [0, 1], got {self.risk_scale}")
        if self.veto_active:
            object.__setattr__(self, "risk_scale", 0.0)
        else:
            object.__setattr__(self, "risk_scale", scale)

    def is_expired(self, now_utc: datetime) -> bool:
        return ensure_utc(now_utc) >= self.expires_at

    def to_dict(self) -> dict[str, Any]:
        return {
            "symbol": self.symbol,
            "as_of_ts": self.as_of_ts.isoformat(),
            "veto_active": bool(self.veto_active),
            "risk_scale": round(float(self.risk_scale), 4),
            "severity": self.severity,
            "category": self.category,
            "headline_sha256": self.headline_sha256,
            "sanitized_summary": self.sanitized_summary,
            "model_id": self.model_id,
            "expires_at": self.expires_at.isoformat(),
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "FilingVetoOverlay":
        return cls(
            symbol=str(data["symbol"]),
            as_of_ts=_parse_iso_utc(data["as_of_ts"]),
            veto_active=bool(data["veto_active"]),
            risk_scale=float(data["risk_scale"]),
            severity=str(data["severity"]),
            category=str(data["category"]),
            headline_sha256=str(data["headline_sha256"]),
            sanitized_summary=str(data.get("sanitized_summary", "")),
            model_id=str(data["model_id"]),
            expires_at=_parse_iso_utc(data["expires_at"]),
        )


class OverlayStore:
    """Fail-open Redis read/write client for PR-8b async priors and filing vetoes."""

    def __init__(self, redis_store: RedisStateStore | Any) -> None:
        self.redis_store = redis_store

    def write_prior(self, prior: BarClosePrior, *, bar_interval_seconds: int = 300) -> bool:
        ttl = compute_prior_ttl_seconds(bar_interval_seconds)
        try:
            return bool(self.redis_store.set_state(prior_redis_key(prior.symbol), prior.to_dict(), ttl_seconds=ttl))
        except Exception as exc:
            logger.warning("OverlayStore.write_prior failed for %s: %s", prior.symbol, exc)
            return False

    def write_veto(self, overlay: FilingVetoOverlay, *, ttl_seconds: int | None = None) -> bool:
        ttl = max(180, int(ttl_seconds)) if ttl_seconds is not None else max(
            180,
            int(math.ceil((overlay.expires_at - overlay.as_of_ts).total_seconds())),
        )
        try:
            return bool(self.redis_store.set_state(overlay_redis_key(overlay.symbol), overlay.to_dict(), ttl_seconds=ttl))
        except Exception as exc:
            logger.warning("OverlayStore.write_veto failed for %s: %s", overlay.symbol, exc)
            return False

    def read_prior(self, symbol: str, *, now_utc: datetime | None = None) -> BarClosePrior | None:
        try:
            raw = self.redis_store.get_state(prior_redis_key(symbol))
            if not raw or not isinstance(raw, Mapping):
                return None
            prior = BarClosePrior.from_dict(raw)
        except Exception as exc:
            logger.debug("OverlayStore.read_prior fail-open for %s: %s", symbol, exc)
            return None
        if now_utc is not None and prior.is_expired(now_utc):
            return None
        return prior

    def read_veto(self, symbol: str, *, now_utc: datetime | None = None) -> FilingVetoOverlay | None:
        try:
            raw = self.redis_store.get_state(overlay_redis_key(symbol))
            if not raw or not isinstance(raw, Mapping):
                return None
            overlay = FilingVetoOverlay.from_dict(raw)
        except Exception as exc:
            logger.debug("OverlayStore.read_veto fail-open for %s: %s", symbol, exc)
            return None
        if now_utc is not None and overlay.is_expired(now_utc):
            return None
        return overlay


class AsyncOverlayPolicy:
    """Non-invasive Policy wrapper applying fail-open PR-8b priors and filing vetoes.

    Safety invariants:
    - Missing, expired, corrupt, or unreachable Redis state **fails open** cleanly.
    - Active vetoes (``veto_active=True`` / ``risk_scale == 0.0``) block **new BUY entries only**.
    - Defensive ``SELL`` exits are **never** blocked or downscaled.
    """

    def __init__(
        self,
        base_policy: Any,
        overlay_client: OverlayStore,
        *,
        min_prior_prob_up: float | None = None,
    ) -> None:
        if min_prior_prob_up is not None and not (0.0 <= min_prior_prob_up <= 1.0):
            raise ValueError(f"min_prior_prob_up must be within [0, 1], got {min_prior_prob_up}")
        self.base_policy = base_policy
        self.overlay_client = overlay_client
        self.min_prior_prob_up = min_prior_prob_up
        self.approved_entries = 0
        self.vetoed_entries = 0
        self.prior_filtered_entries = 0
        self.fail_open_reads = 0
        self.preserved_exits = 0

    def on_event(
        self,
        event: MarketEvent,
        features: FeatureSnapshot,
        portfolio: PortfolioView,
        regime: RegimeSnapshot | None,
    ) -> list[OrderIntent]:
        intents: list[OrderIntent] = self.base_policy.on_event(event, features, portfolio, regime)
        if not intents:
            return []

        now_ts = ensure_utc(event.ts)
        veto = self.overlay_client.read_veto(features.symbol, now_utc=now_ts)
        prior = self.overlay_client.read_prior(features.symbol, now_utc=now_ts)
        if veto is None and prior is None:
            self.fail_open_reads += 1

        out: list[OrderIntent] = []
        for intent in intents:
            if intent.side == "SELL":
                self.preserved_exits += 1
                out.append(intent)
                continue

            if veto is not None:
                if veto.veto_active or veto.risk_scale <= 0.0:
                    self.vetoed_entries += 1
                    continue
                if veto.risk_scale < 1.0:
                    scaled_qty = int(math.floor(intent.qty * veto.risk_scale))
                    if scaled_qty < 1:
                        self.vetoed_entries += 1
                        continue
                    intent = replace(intent, qty=scaled_qty)

            if (
                prior is not None
                and self.min_prior_prob_up is not None
                and prior.direction_prob_up < self.min_prior_prob_up
            ):
                self.prior_filtered_entries += 1
                continue

            self.approved_entries += 1
            out.append(intent)

        return out


__all__ = [
    "AsyncOverlayPolicy",
    "BarClosePrior",
    "FilingVetoOverlay",
    "OverlayStore",
    "compute_filing_veto_ttl_seconds",
    "compute_prior_ttl_seconds",
    "overlay_redis_key",
    "prior_redis_key",
]
