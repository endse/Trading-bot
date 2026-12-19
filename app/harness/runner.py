from __future__ import annotations

import math
from dataclasses import dataclass, field
from datetime import date, datetime, timezone
from decimal import Decimal, ROUND_HALF_UP
from typing import Any, Dict, List, Literal, Mapping
from uuid import NAMESPACE_OID, UUID, uuid5
from zoneinfo import ZoneInfo

from app.harness.baselines import build_baseline_policy
from app.harness.clock import Clock, SimClock
from app.harness.events import (
    DecimalCandle,
    DecimalMarketState,
    FeatureSnapshot,
    FillEvent,
    MarketEvent,
    OrderIntent,
    OrderUpdate,
    RegimeSnapshot,
)
from app.harness.features import OHLCVFeatureEngine
from app.harness.feeds import DataFeed
from app.harness.genome import Policy, StrategyGenome
from app.harness.ledger import PortfolioLedger
from app.models import Tick
from app.risk.governor import RiskGovernor
from app.risk.kill_switch import KillSwitchController
from app.risk.limits import HardRiskLimits
from app.sim.broker_sim import ExecutionBroker, LatencyProfile, SimulatedBroker
from app.sim.costs import ZerodhaNSECostModel
from app.sim.session_fsm import SessionFSM
from app.sim.tick_size import to_decimal
from app.storage import PostgresHarnessStore, RedisStateStore
from app.time_utils import ensure_utc

IST = ZoneInfo("Asia/Kolkata")
PAISE = Decimal("0.01")


def _r2(val: Decimal) -> Decimal:
    return val.quantize(PAISE, rounding=ROUND_HALF_UP)


@dataclass(frozen=True)
class RunConfig:
    run_id: UUID
    portfolio_id: UUID
    bot_id: str
    genome: StrategyGenome
    initial_cash: Decimal = Decimal("100000.00")
    seed: int = 42
    primary_timeframe: str = "5m"
    hard_limits: HardRiskLimits | None = None
    cost_model: ZerodhaNSECostModel | None = None
    latency_profile: LatencyProfile = "FIXED"
    fixed_latency_ms: int = 100
    mode: Literal["BACKTEST", "PAPER_LIVE"] = "BACKTEST"
    data_source: str = "SYNTHETIC"


@dataclass(frozen=True)
class RunSummary:
    run_id: UUID
    portfolio_id: UUID
    bot_id: str
    genome_id: UUID
    genome_name: str
    mode: str
    data_source: str
    status: Literal["COMPLETED", "STOPPED", "HALTED"]
    events_processed: int
    trades_count: int
    final_cash: Decimal
    final_equity: Decimal
    net_pnl: Decimal
    total_costs_inr: Decimal
    max_drawdown_pct: float
    win_rate: float
    sharpe_daily: float
    daily_dates: tuple[str, ...] = field(default_factory=tuple)
    daily_returns: tuple[float, ...] = field(default_factory=tuple)
    risk_events_count: int = 0
    started_ts: datetime | None = None
    ended_ts: datetime | None = None

    def to_dict(self) -> Dict[str, Any]:
        return {
            "run_id": str(self.run_id),
            "portfolio_id": str(self.portfolio_id),
            "bot_id": self.bot_id,
            "genome_id": str(self.genome_id),
            "genome_name": self.genome_name,
            "mode": self.mode,
            "data_source": self.data_source,
            "status": self.status,
            "events_processed": self.events_processed,
            "trades_count": self.trades_count,
            "final_cash": str(self.final_cash),
            "final_equity": str(self.final_equity),
            "net_pnl": str(self.net_pnl),
            "total_costs_inr": str(self.total_costs_inr),
            "max_drawdown_pct": round(self.max_drawdown_pct, 6),
            "win_rate": round(self.win_rate, 6),
            "sharpe_daily": round(self.sharpe_daily, 6),
            "daily_dates": list(self.daily_dates),
            "daily_returns": [round(r, 8) for r in self.daily_returns],
            "risk_events_count": self.risk_events_count,
            "started_ts": self.started_ts.isoformat() if self.started_ts else None,
            "ended_ts": self.ended_ts.isoformat() if self.ended_ts else None,
        }


class HarnessRunner:
    """Unified deterministic event-driven runner across backtest and paper-live modes.

    Enforces:
      - Single ``Policy`` -> ``RiskGovernor`` -> ``PortfolioLedger`` -> ``ExecutionBroker`` pipeline.
      - Cancel-Before-Flatten OCO barrier so protective SL orders never race with flatten exits
        to create accidental net-short flips.
      - Bit-identical deterministic UUIDs and ``SimClock`` progression for given ``(run_id, seed)``.
    """

    def __init__(
        self,
        config: RunConfig,
        *,
        clock: Clock | None = None,
        policy: Policy | None = None,
        broker: ExecutionBroker | None = None,
        session_fsm: SessionFSM | None = None,
        feature_engine: OHLCVFeatureEngine | None = None,
        kill_switch: KillSwitchController | None = None,
        harness_store: PostgresHarnessStore | None = None,
        redis_store: RedisStateStore | None = None,
    ) -> None:
        self.config = config
        self.clock: Clock = clock or SimClock()
        self.cost_model = config.cost_model or ZerodhaNSECostModel(rounding_mode="exact")
        self.hard_limits = config.hard_limits or HardRiskLimits()
        self.session_fsm = session_fsm or SessionFSM()
        self.feature_engine = feature_engine or OHLCVFeatureEngine(primary_timeframe=config.primary_timeframe)
        self.kill_switch = kill_switch
        self.harness_store = harness_store
        self.redis_store = redis_store

        self.ledger = PortfolioLedger(
            run_id=config.run_id,
            portfolio_id=config.portfolio_id,
            genome_id=config.genome.genome_id,
            bot_id=config.bot_id,
            initial_cash=config.initial_cash,
            min_cash_reserve_inr=self.hard_limits.min_cash_reserve_inr,
            cost_model=self.cost_model,
            cppi_floor_ratio=self.hard_limits.cppi_floor_ratio,
        )
        self.governor = RiskGovernor(
            hard_limits=self.hard_limits,
            cost_model=self.cost_model,
            kill_switch=self.kill_switch,
        )
        self.policy: Policy = policy or build_baseline_policy(config.genome, bot_id=config.bot_id)
        self.broker: ExecutionBroker = broker or SimulatedBroker(
            clock=self.clock,
            run_id=config.run_id,
            portfolio_id=config.portfolio_id,
            seed=config.seed,
            cost_model=self.cost_model,
            latency_profile=config.latency_profile,
            fixed_latency_ms=config.fixed_latency_ms,
            initial_cash=config.initial_cash,
        )

        self._stopped = False
        self._order_seq = 0
        self._last_prices: Dict[str, Decimal] = {}
        self._last_market: Dict[str, DecimalMarketState] = {}
        self._last_features: Dict[str, FeatureSnapshot] = {}
        self._last_tokens: Dict[str, int] = {}
        self._current_regime: RegimeSnapshot | None = None

        # OCO Cancel-Before-Flatten tracking
        self._active_stops: Dict[str, tuple[UUID, str]] = {}
        self._order_meta: Dict[UUID, Dict[str, Any]] = {}
        self._open_sells: Dict[str, Dict[UUID, int]] = {}
        self._pending_flatten: Dict[str, tuple[str, str]] = {}

        # Daily equity curve & stats
        self._daily_close_equity: Dict[date, Decimal] = {}
        self._events_processed = 0
        self._peak_equity = _r2(to_decimal(config.initial_cash))
        self._max_dd_pct = 0.0

    def stop(self) -> None:
        self._stopped = True

    def _next_order_uuid(self) -> UUID:
        self._order_seq += 1
        return uuid5(
            NAMESPACE_OID,
            f"{self.config.run_id}:{self.config.portfolio_id}:ord:{self.config.seed}:{self._order_seq}",
        )

    def _open_sell_qty_map(self) -> Dict[str, int]:
        return {sym: sum(m.values()) for sym, m in self._open_sells.items() if m}

    def _submit_flatten_sell(self, sym: str, rule_code: str, reason: str, ts_utc: datetime) -> None:
        pos = self.ledger.positions.get(sym)
        if pos is None or pos.qty <= 0:
            self._pending_flatten.pop(sym, None)
            return
        open_sell_map = self._open_sell_qty_map()
        avail = pos.qty - open_sell_map.get(sym, 0)
        if avail <= 0:
            return
        px = self._last_prices.get(sym, pos.avg_entry_price)
        market = self._last_market.get(sym) or DecimalMarketState(
            symbol=sym,
            instrument_token=self._last_tokens.get(sym, 1),
            ltp=px,
            bid=px,
            ask=px,
            spread=Decimal("0"),
            volume=1,
            market_data_status="FRESH",
            ts=ts_utc,
        )
        feat = self._last_features.get(sym)
        if feat is None:
            return
        session = self.session_fsm.evaluate(ts_utc)
        intent = OrderIntent(
            bot_id=self.config.bot_id,
            genome_id=self.config.genome.genome_id,
            symbol=sym,
            instrument_token=market.instrument_token,
            product=pos.product,
            side="SELL",
            order_type="MARKET_COLLAR",
            tif="DAY",
            qty=avail,
            limit_price=None,
            trigger_price=None,
            stop_loss_price=None,
            take_profit_price=None,
            expected_edge_bps=Decimal("0"),
            reason=f"{rule_code}:{reason}",
            ts=ts_utc,
        )
        dec = self.governor.evaluate(
            intent=intent,
            market=market,
            features=feat,
            session=session,
            portfolio=self.ledger.view(self._last_prices, ts_utc),
            open_sell_qty_by_symbol=open_sell_map,
            order_id=self._next_order_uuid(),
        )
        if dec.status in {"APPROVED", "CLIPPED"} and dec.approved_order is not None:
            app_ord = dec.approved_order
            ack = self.broker.submit(app_ord)
            if ack.accepted:
                self._order_meta[app_ord.order_id] = {
                    "symbol": sym,
                    "side": "SELL",
                    "broker_order_id": ack.broker_order_id,
                    "is_stop": False,
                    "exit_reason": reason,
                }
                self._open_sells.setdefault(sym, {})[app_ord.order_id] = app_ord.approved_qty
                self._pending_flatten.pop(sym, None)
            else:
                self.governor.record_broker_rejection(sym, ts_utc)

    def _initiate_cancel_and_flatten(self, sym: str, rule_code: str, reason: str, ts_utc: datetime) -> None:
        if sym not in self.ledger.positions:
            self._pending_flatten.pop(sym, None)
            return
        if sym in self._pending_flatten:
            return
        stop_entry = self._active_stops.get(sym)
        if stop_entry is not None:
            _, broker_stop_id = stop_entry
            self._pending_flatten[sym] = (rule_code, reason)
            ack = self.broker.cancel(broker_stop_id)
            if not ack.accepted:
                # Stop already terminal or missing; clean up and re-evaluate safely if still held
                self._active_stops.pop(sym, None)
                self._pending_flatten.pop(sym, None)
                self._submit_flatten_sell(sym, rule_code, reason, ts_utc)
            return
        self._submit_flatten_sell(sym, rule_code, reason, ts_utc)

    def _handle_broker_output(self, evt: OrderUpdate | FillEvent, ts_utc: datetime) -> None:
        if isinstance(evt, FillEvent):
            sym = evt.symbol.upper()
            meta = self._order_meta.get(evt.order_id, {})
            if evt.side == "SELL" and sym in self._open_sells and evt.order_id in self._open_sells[sym]:
                rem = self._open_sells[sym][evt.order_id] - evt.qty
                if rem <= 0:
                    self._open_sells[sym].pop(evt.order_id, None)
                else:
                    self._open_sells[sym][evt.order_id] = rem

            exit_reason = str(meta.get("exit_reason") or "SIGNAL")
            self.ledger.apply_fill(
                evt,
                stop_loss_price=meta.get("sl"),
                take_profit_price=meta.get("tp"),
                regime=self._current_regime.regime if self._current_regime else None,
                exit_reason=exit_reason,
            )

            # If a resting protective SL filled during a cancel-race, abort pending flatten!
            if meta.get("is_stop") and sym in self._pending_flatten:
                self._pending_flatten.pop(sym, None)
            if sym not in self.ledger.positions:
                self._active_stops.pop(sym, None)
                self._pending_flatten.pop(sym, None)
                self._open_sells.pop(sym, None)
            return

        # OrderUpdate
        meta = self._order_meta.get(evt.order_id)
        if meta is None:
            return
        sym = str(meta["symbol"])
        if evt.status in {"CANCELLED", "REJECTED"}:
            self.ledger.release_reservation(evt.order_id)
            if sym in self._open_sells:
                self._open_sells[sym].pop(evt.order_id, None)
            if meta.get("is_stop"):
                self._active_stops.pop(sym, None)
                if sym in self._pending_flatten:
                    rule_code, reason = self._pending_flatten[sym]
                    self._submit_flatten_sell(sym, rule_code, reason, ts_utc)
        elif evt.status == "FILLED" and meta.get("is_stop"):
            self._active_stops.pop(sym, None)
            if sym in self._open_sells:
                self._open_sells[sym].pop(evt.order_id, None)
            # Cancel-race lost: SL already closed the position, so abort pending flatten!
            self._pending_flatten.pop(sym, None)

    def step_event(self, event: MarketEvent) -> None:
        ts_utc = ensure_utc(event.ts)
        if isinstance(self.clock, SimClock) and ts_utc >= self.clock.now():
            self.clock.advance_to(ts_utc)
        self._events_processed += 1

        if event.kind == "REGIME_UPDATE" and isinstance(event.payload, RegimeSnapshot):
            self._current_regime = event.payload

        # 1. Advance broker queue & deliver fills/updates from prior pending orders
        for out in self.broker.on_market_event(event):
            self._handle_broker_output(out, ts_utc)

        # 2. Update cached market state & causal FeatureEngine
        if event.kind == "TICK" and isinstance(event.payload, Tick):
            tick = event.payload
            sym = tick.symbol.upper()
            ltp = to_decimal(tick.ltp)
            bid = to_decimal(tick.bid) if tick.bid is not None else ltp
            ask = to_decimal(tick.ask) if tick.ask is not None else ltp
            self._last_prices[sym] = ltp
            self._last_tokens[sym] = tick.instrument_token
            self._last_market[sym] = DecimalMarketState(
                symbol=sym,
                instrument_token=tick.instrument_token,
                ltp=ltp,
                bid=bid,
                ask=ask,
                spread=max(Decimal("0"), ask - bid),
                volume=tick.volume,
                market_data_status="FRESH",
                upper_circuit_limit=to_decimal(tick.upper_circuit) if tick.upper_circuit is not None else None,
                lower_circuit_limit=to_decimal(tick.lower_circuit) if tick.lower_circuit is not None else None,
                ts=ts_utc,
            )
        elif event.kind == "BAR_CLOSE" and isinstance(event.payload, DecimalCandle):
            bar = event.payload
            sym = bar.symbol.upper()
            self._last_prices[sym] = bar.close
            self._last_tokens[sym] = bar.instrument_token
            self._last_market[sym] = DecimalMarketState(
                symbol=sym,
                instrument_token=bar.instrument_token,
                ltp=bar.close,
                bid=bar.close,
                ask=bar.close,
                spread=Decimal("0"),
                volume=bar.volume,
                market_data_status="FRESH",
                ts=ts_utc,
            )

        features = self.feature_engine.update(event)
        if features is not None:
            self._last_features[features.symbol.upper()] = features

        # 3. Autonomous RiskGovernor tick/bar checks (L7/L8/L9/L10)
        session = self.session_fsm.evaluate(ts_utc)
        atr_map = {
            s: f.atr_14.get(self.config.primary_timeframe) or Decimal("0")
            for s, f in self._last_features.items()
        }
        stop_ids = {s: v[0] for s, v in self._active_stops.items()}
        risk_actions = self.governor.on_market_event(
            ts=ts_utc,
            ledger=self.ledger,
            prices=self._last_prices,
            session=session,
            atr_by_symbol=atr_map,
            resting_stop_order_ids=stop_ids,
            genome_limits=self.config.genome.risk_overrides,
            is_bar_close=(event.kind == "BAR_CLOSE"),
            bar_symbol=event.symbol,
        )
        for act in risk_actions:
            if act.action == "CANCEL_AND_FLATTEN" and act.symbol:
                self._initiate_cancel_and_flatten(act.symbol, act.rule_code, act.reason, ts_utc)
            elif act.action == "MODIFY_STOP" and act.symbol and act.new_stop_price is not None:
                entry = self._active_stops.get(act.symbol)
                pos = self.ledger.positions.get(act.symbol)
                if entry is not None and pos is not None:
                    stop_oid, broker_stop_id = entry
                    if self.governor.record_modification(stop_oid, ts=ts_utc):
                        self.broker.modify(broker_stop_id, act.new_stop_price, pos.qty)

        # 4. Ask policy for OrderIntents and route strictly through RiskGovernor
        if features is not None and event.symbol is not None:
            sym = event.symbol.upper()
            market = self._last_market.get(sym)
            if market is not None:
                view = self.ledger.view(self._last_prices, ts_utc)
                intents = self.policy.on_event(event, features, view, self._current_regime)
                for intent in intents:
                    dec = self.governor.evaluate(
                        intent=intent,
                        market=market,
                        features=features,
                        session=session,
                        portfolio=self.ledger.view(self._last_prices, ts_utc),
                        regime=self._current_regime,
                        genome_limits=self.config.genome.risk_overrides,
                        regime_filter=self.config.genome.regime_filter,
                        open_sell_qty_by_symbol=self._open_sell_qty_map(),
                        order_id=self._next_order_uuid(),
                    )
                    if dec.status in {"APPROVED", "CLIPPED"} and dec.approved_order is not None:
                        app_ord = dec.approved_order
                        if intent.side == "BUY":
                            if not self.ledger.reserve_for_order(app_ord.order_id, app_ord.reserved_cash):
                                continue
                        ack = self.broker.submit(app_ord)
                        if ack.accepted:
                            self.governor.record_broker_acceptance(sym)
                            self._order_meta[app_ord.order_id] = {
                                "symbol": sym,
                                "side": intent.side,
                                "broker_order_id": ack.broker_order_id,
                                "sl": app_ord.stop_loss_price,
                                "tp": intent.take_profit_price,
                                "is_stop": (intent.side == "SELL" and intent.order_type == "SL_LMT"),
                                "exit_reason": intent.reason,
                            }
                            if intent.side == "SELL":
                                self._open_sells.setdefault(sym, {})[app_ord.order_id] = app_ord.approved_qty
                                if intent.order_type == "SL_LMT":
                                    self._active_stops[sym] = (app_ord.order_id, ack.broker_order_id)
                        else:
                            if intent.side == "BUY":
                                self.ledger.release_reservation(app_ord.order_id)
                            self.governor.record_broker_rejection(sym, ts_utc)

        # 5. Record IST daily close equity & peak-to-trough drawdown
        snap = self.ledger.mark_to_market(self._last_prices, ts_utc)
        if snap.equity > self._peak_equity:
            self._peak_equity = snap.equity
        if self._peak_equity > 0:
            dd = float((self._peak_equity - snap.equity) / self._peak_equity)
            if dd > self._max_dd_pct:
                self._max_dd_pct = dd
        self._daily_close_equity[ts_utc.astimezone(IST).date()] = snap.equity

    def run(self, feed: DataFeed) -> RunSummary:
        started_ts: datetime | None = None
        ended_ts: datetime | None = None
        for event in feed.iter_events():
            if self._stopped:
                break
            if started_ts is None:
                started_ts = ensure_utc(event.ts)
            ended_ts = ensure_utc(event.ts)
            self.step_event(event)

        if self._stopped:
            status: Literal["COMPLETED", "STOPPED", "HALTED"] = "STOPPED"
        elif self.ledger.risk_state == "HARD_HALT":
            status = "HALTED"
        else:
            status = "COMPLETED"

        final_snap = self.ledger.mark_to_market(self._last_prices, ended_ts or datetime.now(timezone.utc))
        net_pnl = _r2(final_snap.equity - self.ledger.initial_cash)
        total_costs = _r2(sum((t.total_cost for t in self.ledger.roundtrip_trades), Decimal("0")))
        wins = sum(1 for t in self.ledger.roundtrip_trades if t.net_pnl > Decimal("0"))
        n_trades = len(self.ledger.roundtrip_trades)
        win_rate = float(wins / n_trades) if n_trades > 0 else 0.0

        sorted_days = sorted(self._daily_close_equity.keys())
        daily_dates = tuple(d.isoformat() for d in sorted_days)
        daily_rets: List[float] = []
        prev_eq = float(self.ledger.initial_cash)
        for d in sorted_days:
            cur_eq = float(self._daily_close_equity[d])
            daily_rets.append((cur_eq - prev_eq) / prev_eq if prev_eq > 0 else 0.0)
            prev_eq = cur_eq

        if len(daily_rets) >= 2:
            mean_r = sum(daily_rets) / len(daily_rets)
            var_r = sum((r - mean_r) ** 2 for r in daily_rets) / (len(daily_rets) - 1)
            std_r = math.sqrt(var_r)
            sharpe_daily = (mean_r / std_r) if std_r > 1e-12 else 0.0
        else:
            sharpe_daily = 0.0

        summary = RunSummary(
            run_id=self.config.run_id,
            portfolio_id=self.config.portfolio_id,
            bot_id=self.config.bot_id,
            genome_id=self.config.genome.genome_id,
            genome_name=self.config.genome.name,
            mode=self.config.mode,
            data_source=self.config.data_source,
            status=status,
            events_processed=self._events_processed,
            trades_count=n_trades,
            final_cash=final_snap.cash,
            final_equity=final_snap.equity,
            net_pnl=net_pnl,
            total_costs_inr=total_costs,
            max_drawdown_pct=self._max_dd_pct,
            win_rate=win_rate,
            sharpe_daily=sharpe_daily,
            daily_dates=daily_dates,
            daily_returns=tuple(daily_rets),
            risk_events_count=len(self.governor.risk_events),
            started_ts=started_ts,
            ended_ts=ended_ts,
        )

        if self.redis_store is not None:
            try:
                self.redis_store.set_state(
                    f"harness:run:{self.config.run_id}:status",
                    {
                        "mode": self.config.mode,
                        "status": summary.status,
                        "progress_pct": 100.0 if status == "COMPLETED" else 0.0,
                        "active_bots": 0,
                        "heartbeat_ts": datetime.now(timezone.utc).isoformat(),
                    },
                    ttl_seconds=86400,
                )
                self.redis_store.set_state(
                    f"harness:bot:{self.config.run_id}:{self.config.bot_id}:portfolio",
                    {
                        "cash": str(final_snap.cash),
                        "reserved_cash": str(final_snap.reserved_cash),
                        "equity": str(final_snap.equity),
                        "hwm": str(final_snap.hwm),
                        "floor": str(final_snap.cppi_floor),
                        "net_pnl_today": str(final_snap.realized_pnl_today),
                    },
                    ttl_seconds=86400,
                )
            except Exception:
                pass
        return summary
