from __future__ import annotations

from datetime import date, datetime, timezone
from decimal import Decimal
from typing import Any, Dict
from uuid import UUID
from zoneinfo import ZoneInfo

from app.harness.events import DecimalMarketState, PositionState
from app.harness.feeds import KiteLiveFeed
from app.harness.ledger import _EntryLot
from app.harness.runner import HarnessRunner
from app.service import MarketDataService
from app.sim.session_fsm import SessionFSM
from app.storage import RedisStateStore
from app.time_utils import ensure_utc

IST = ZoneInfo("Asia/Kolkata")


class ShadowSessionRunner:
    """Mode 3 ephemeral live-tick shadow runner with EOD tick purge & checkpoint recovery.

    - Drains live ticks from ``KiteLiveFeed`` into ``HarnessRunner``.
    - Marks symbols ``STALE`` when tick age exceeds ``stale_threshold_seconds`` so Layer 2
      ``SESSION_OR_STALE`` blocks new entries without crashing during disconnects.
    - Automatically purges ephemeral raw ticks once per IST trading date upon entering
      ``CLOSED_POST`` (>= 15:45 IST) per ADR-003.
    - Persists/restores exact ``PortfolioLedger`` state in Redis so mid-session restarts
      recover open positions, stop-losses, HWM, and reservations bit-for-bit.
    """

    def __init__(
        self,
        *,
        runner: HarnessRunner,
        live_feed: KiteLiveFeed,
        market_data_service: MarketDataService,
        redis_store: RedisStateStore | None = None,
        session_fsm: SessionFSM | None = None,
        stale_threshold_seconds: int = 30,
    ) -> None:
        self.runner = runner
        self.live_feed = live_feed
        self.market_data_service = market_data_service
        self.redis_store = redis_store
        self.session_fsm = session_fsm or runner.session_fsm
        self.stale_threshold_seconds = max(1, stale_threshold_seconds)
        self._last_purged_date: date | None = None
        self.stale_symbols: set[str] = set()

    @property
    def checkpoint_key(self) -> str:
        return f"harness:shadow:{self.runner.config.run_id}:{self.runner.config.bot_id}:checkpoint"

    def _refresh_staleness(self, now_utc: datetime) -> None:
        self.stale_symbols.clear()
        for sym, m_state in list(self.runner._last_market.items()):
            if m_state.ts is None:
                continue
            age = (now_utc - ensure_utc(m_state.ts)).total_seconds()
            if age > self.stale_threshold_seconds:
                self.stale_symbols.add(sym)
                if m_state.market_data_status != "STALE":
                    self.runner._last_market[sym] = DecimalMarketState(
                        symbol=m_state.symbol,
                        instrument_token=m_state.instrument_token,
                        ltp=m_state.ltp,
                        bid=m_state.bid,
                        ask=m_state.ask,
                        spread=m_state.spread,
                        volume=m_state.volume,
                        market_data_status="STALE",
                        upper_circuit_limit=m_state.upper_circuit_limit,
                        lower_circuit_limit=m_state.lower_circuit_limit,
                        ts=m_state.ts,
                    )
                    self.runner.governor._log(
                        ts=now_utc,
                        symbol=sym,
                        severity="WARN",
                        rule_code="SESSION_OR_STALE",
                        decision="FEED_STALE",
                        reason=f"Tick age {age:.1f}s > {self.stale_threshold_seconds}s threshold",
                    )

    def step_live_batch(self, *, now_utc: datetime | None = None) -> Dict[str, Any]:
        now = ensure_utc(now_utc) if now_utc is not None else datetime.now(timezone.utc)
        events = self.live_feed.drain_events()
        for evt in events:
            self.runner.step_event(evt)

        self._refresh_staleness(now)
        session = self.session_fsm.evaluate(now)

        # Ensure autonomous RiskGovernor checks (e.g. 15:15 IST flatten) still run even if ticks pause
        if self.runner.ledger.positions:
            atr_map = {
                s: f.atr_14.get(self.runner.config.primary_timeframe) or Decimal("0")
                for s, f in self.runner._last_features.items()
            }
            stop_ids = {s: v[0] for s, v in self.runner._active_stops.items()}
            actions = self.runner.governor.on_market_event(
                ts=now,
                ledger=self.runner.ledger,
                prices=self.runner._last_prices,
                session=session,
                atr_by_symbol=atr_map,
                resting_stop_order_ids=stop_ids,
                genome_limits=self.runner.config.genome.risk_overrides,
            )
            for act in actions:
                if act.action == "CANCEL_AND_FLATTEN" and act.symbol:
                    self.runner._initiate_cancel_and_flatten(act.symbol, act.rule_code, act.reason, now)

        # ADR-003 EOD raw-tick purge once per IST trading date upon entering CLOSED_POST (>= 15:45 IST)
        purged_ticks = 0
        ist_day = now.astimezone(IST).date()
        if session.phase == "CLOSED_POST" and (
            self._last_purged_date != ist_day or self.market_data_service.ephemeral_tick_count() > 0
        ):
            purged_ticks = self.live_feed.purge_session_buffer()
            self._last_purged_date = ist_day

        return {
            "events_drained": len(events),
            "session_phase": session.phase,
            "stale_symbols": sorted(self.stale_symbols),
            "purged_ticks": purged_ticks,
            "ephemeral_ticks": self.market_data_service.ephemeral_tick_count(),
            "open_positions": len(self.runner.ledger.positions),
        }

    def save_checkpoint(self) -> Dict[str, Any]:
        led = self.runner.ledger
        payload: Dict[str, Any] = {
            "run_id": str(led.run_id),
            "portfolio_id": str(led.portfolio_id),
            "bot_id": led.bot_id,
            "genome_id": str(led.genome_id),
            "cash": str(led.cash),
            "reservations": {str(k): str(v) for k, v in led.reservations.items()},
            "day_start_equity": str(led.day_start_equity),
            "hwm": str(led.hwm),
            "cppi_floor": str(led.cppi_floor),
            "realized_pnl_today": str(led.realized_pnl_today),
            "trades_today": led.trades_today,
            "consecutive_losses": led.consecutive_losses,
            "size_multiplier": str(led.size_multiplier),
            "risk_state": led.risk_state,
            "cooldown_until": led.cooldown_until.isoformat() if led.cooldown_until else None,
            "bar_idx": led._bar_idx,
            "current_session_date": led._current_session_date.isoformat() if led._current_session_date else None,
            "positions": {
                sym: {
                    "symbol": p.symbol,
                    "product": p.product,
                    "qty": p.qty,
                    "avg_entry_price": str(p.avg_entry_price),
                    "stop_loss_price": str(p.stop_loss_price) if p.stop_loss_price is not None else None,
                    "take_profit_price": str(p.take_profit_price) if p.take_profit_price is not None else None,
                    "peak_price": str(p.peak_price),
                    "breakeven_locked": p.breakeven_locked,
                    "opened_ts": p.opened_ts.isoformat(),
                    "opened_bar_idx": p.opened_bar_idx,
                }
                for sym, p in led.positions.items()
            },
            "entry_lots": {
                sym: [
                    {
                        "order_id": str(lot.order_id),
                        "qty": lot.qty,
                        "price": str(lot.price),
                        "fees_breakdown": {k: str(v) for k, v in lot.fees_breakdown.items()},
                        "opened_ts": lot.opened_ts.isoformat(),
                        "opened_date_ist": lot.opened_date_ist.isoformat(),
                    }
                    for lot in lots
                ]
                for sym, lots in led._entry_lots.items()
            },
        }
        if self.redis_store is not None:
            self.redis_store.set_state(self.checkpoint_key, payload, ttl_seconds=86400)
        return payload

    def restore_checkpoint(self, payload: Dict[str, Any] | None = None) -> bool:
        data = payload
        if data is None and self.redis_store is not None:
            data = self.redis_store.get_state(self.checkpoint_key)
        if not isinstance(data, dict) or "cash" not in data:
            return False

        led = self.runner.ledger
        led.cash = Decimal(str(data["cash"]))
        led.reservations = {UUID(k): Decimal(str(v)) for k, v in (data.get("reservations") or {}).items()}
        led.day_start_equity = Decimal(str(data["day_start_equity"]))
        led.hwm = Decimal(str(data["hwm"]))
        led.cppi_floor = Decimal(str(data["cppi_floor"]))
        led.realized_pnl_today = Decimal(str(data["realized_pnl_today"]))
        led.trades_today = int(data["trades_today"])
        led.consecutive_losses = int(data["consecutive_losses"])
        led.size_multiplier = Decimal(str(data["size_multiplier"]))
        led.risk_state = data["risk_state"]
        led.cooldown_until = ensure_utc(data["cooldown_until"]) if data.get("cooldown_until") else None
        led._bar_idx = int(data.get("bar_idx", 0))
        led._current_session_date = (
            date.fromisoformat(data["current_session_date"]) if data.get("current_session_date") else None
        )

        led.positions = {
            sym: PositionState(
                symbol=p["symbol"],
                product=p["product"],
                qty=int(p["qty"]),
                avg_entry_price=Decimal(str(p["avg_entry_price"])),
                stop_loss_price=Decimal(str(p["stop_loss_price"])) if p.get("stop_loss_price") is not None else None,
                take_profit_price=Decimal(str(p["take_profit_price"])) if p.get("take_profit_price") is not None else None,
                peak_price=Decimal(str(p["peak_price"])),
                breakeven_locked=bool(p["breakeven_locked"]),
                opened_ts=ensure_utc(p["opened_ts"]),
                opened_bar_idx=int(p["opened_bar_idx"]),
            )
            for sym, p in (data.get("positions") or {}).items()
        }
        led._entry_lots = {
            sym: [
                _EntryLot(
                    order_id=UUID(lot["order_id"]),
                    qty=int(lot["qty"]),
                    price=Decimal(str(lot["price"])),
                    fees_breakdown={k: Decimal(str(v)) for k, v in (lot.get("fees_breakdown") or {}).items()},
                    opened_ts=ensure_utc(lot["opened_ts"]),
                    opened_date_ist=date.fromisoformat(lot["opened_date_ist"]),
                )
                for lot in lots
            ]
            for sym, lots in (data.get("entry_lots") or {}).items()
        }
        return True
