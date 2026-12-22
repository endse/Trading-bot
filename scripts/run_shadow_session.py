#!/usr/bin/env python3
"""Mode 3 live-tick ephemeral shadow session orchestrator (strictly paper-only; zero KiteLiveBroker)."""

from __future__ import annotations

import argparse
import json
import signal
import sys
import time
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from typing import Any, Dict, Sequence
from uuid import NAMESPACE_OID, uuid5
from zoneinfo import ZoneInfo

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from app.adapters import KiteFeedWatchdog, KiteMarketDataAdapter
from app.candle_engine import CandleAggregator
from app.config import settings
from app.harness.baselines import DEFAULT_TOKENS, default_mvp_baseline_genomes
from app.harness.feeds import KiteLiveFeed
from app.harness.runner import HarnessRunner, RunConfig
from app.harness.shadow import ShadowSessionRunner
from app.models import Tick
from app.risk.kill_switch import KillSwitchController
from app.service import MarketDataService
from app.sim.session_fsm import SessionFSM
from app.state_manager import MarketStateManager
from app.storage import PostgresHarnessStore, RedisStateStore
from scripts.backfill import fetch_kite_historical_chunked, sync_instruments_master

IST = ZoneInfo("Asia/Kolkata")


def _select_genome(family: str, symbols: tuple[str, ...], product: str):
    genomes = default_mvp_baseline_genomes(symbols=symbols, product=product)  # type: ignore[arg-type]
    for g in genomes:
        if g.primary_family == family:
            return g
    raise ValueError(f"Unknown baseline family {family!r}; valid: {[g.primary_family for g in genomes]}")


def run_mock_shadow_session(
    *,
    symbols: tuple[str, ...],
    family: str = "vwap_reversion",
    product: str = "MIS",
    initial_cash: Decimal = Decimal("100000.00"),
    ticks: int = 25,
    run_id_seed: str = "mock-shadow-session",
    restore_checkpoint: bool = False,
    simulate_eod: bool = True,
    redis_store: RedisStateStore | None = None,
    summary_out: str | None = None,
) -> Dict[str, Any]:
    """Run a deterministic off-hours Mode 3 shadow drill with checkpointing, flatten & EOD purge."""
    genome = _select_genome(family, symbols, product)
    run_id = uuid5(NAMESPACE_OID, f"tb:shadow:{run_id_seed}:{family}:{product}")
    portfolio_id = uuid5(NAMESPACE_OID, f"tb:shadow:port:{run_id}")

    fsm = SessionFSM()
    # Start Monday 2026-12-21 09:15 IST so NSE session phases behave identically to live market hours
    base_ist = datetime(2026, 12, 21, 9, 15, 0, tzinfo=IST)
    clock_ref = [base_ist.astimezone(timezone.utc)]

    svc = MarketDataService(
        state_manager=MarketStateManager(
            stale_threshold_seconds=settings.stale_threshold_seconds,
            clock=lambda: clock_ref[0],
        ),
        candle_aggregator=CandleAggregator(("1m", "5m", "15m")),
    )
    feed = KiteLiveFeed(svc, symbols=symbols, session_fsm=fsm)
    ks = KillSwitchController(redis_store=redis_store, fail_closed_on_redis_error=False)
    runner = HarnessRunner(
        RunConfig(
            run_id=run_id,
            portfolio_id=portfolio_id,
            bot_id=f"shadow-{family}",
            genome=genome,
            initial_cash=initial_cash,
            mode="PAPER_LIVE",
            data_source="MOCK_EPHEMERAL",
        ),
        session_fsm=fsm,
        kill_switch=ks,
        redis_store=redis_store,
    )
    shadow = ShadowSessionRunner(
        runner=runner,
        live_feed=feed,
        market_data_service=svc,
        redis_store=redis_store,
        session_fsm=fsm,
        stale_threshold_seconds=settings.stale_threshold_seconds,
    )

    restored = shadow.restore_checkpoint() if restore_checkpoint else False
    base_prices: Dict[str, float] = {
        sym: 1500.0 if sym == "RELIANCE" else (1700.0 if sym == "HDFCBANK" else 1300.0) for sym in symbols
    }
    cum_vol: Dict[str, int] = {sym: 1000 for sym in symbols}

    total_events = 0
    total_purged = 0
    checkpoint_saved = False
    last_phase = "CLOSED_PRE"

    for i in range(max(1, ticks)):
        cur_utc = (base_ist + timedelta(minutes=5 * i)).astimezone(timezone.utc)
        clock_ref[0] = cur_utc
        for sym in symbols:
            bump = -2.0 if i in {3, 4, 5} else (1.5 if i % 2 == 0 else -0.4)
            base_prices[sym] = max(50.0, round(base_prices[sym] + bump, 2))
            cum_vol[sym] += 250
            px = base_prices[sym]
            svc.ingest_tick(
                Tick(
                    symbol=sym,
                    instrument_token=DEFAULT_TOKENS.get(sym, 738561),
                    ltp=px,
                    volume=cum_vol[sym],
                    volume_delta=250,
                    bid=round(px - 0.10, 2),
                    ask=round(px + 0.10, 2),
                    depth={"bids": [(round(px - 0.10, 2), 100)], "asks": [(round(px + 0.10, 2), 100)]},
                    timestamp=cur_utc,
                )
            )
        batch = shadow.step_live_batch(now_utc=cur_utc)
        total_events += int(batch["events_drained"])
        total_purged += int(batch["purged_ticks"])
        last_phase = str(batch["session_phase"])
        if i == max(0, ticks // 2):
            shadow.save_checkpoint()
            checkpoint_saved = True

    if simulate_eod:
        for hh, mm in ((15, 15), (15, 20), (15, 45)):
            eod_utc = datetime(2026, 12, 21, hh, mm, 0, tzinfo=IST).astimezone(timezone.utc)
            clock_ref[0] = eod_utc
            for sym in symbols:
                cum_vol[sym] += 100
                px = base_prices[sym]
                svc.ingest_tick(
                    Tick(
                        symbol=sym,
                        instrument_token=DEFAULT_TOKENS.get(sym, 738561),
                        ltp=px,
                        volume=cum_vol[sym],
                        volume_delta=100,
                        bid=round(px - 0.10, 2),
                        ask=round(px + 0.10, 2),
                        depth={"bids": [(round(px - 0.10, 2), 100)], "asks": [(round(px + 0.10, 2), 100)]},
                        timestamp=eod_utc,
                    )
                )
            batch = shadow.step_live_batch(now_utc=eod_utc)
            total_events += int(batch["events_drained"])
            total_purged += int(batch["purged_ticks"])
            last_phase = str(batch["session_phase"])

    snap = runner.ledger.mark_to_market(runner._last_prices, clock_ref[0])
    shadow.save_checkpoint()
    summary: Dict[str, Any] = {
        "mode": "PAPER_LIVE",
        "data_source": "MOCK_EPHEMERAL",
        "run_id": str(run_id),
        "genome_family": family,
        "product": product,
        "symbols": list(symbols),
        "ticks_simulated": ticks,
        "events_drained": total_events,
        "checkpoint_restored": restored,
        "checkpoint_saved": checkpoint_saved or True,
        "final_phase": last_phase,
        "open_positions": len(runner.ledger.positions),
        "trades_count": len(runner.ledger.roundtrip_trades),
        "final_cash": str(snap.cash),
        "final_equity": str(snap.equity),
        "risk_state": runner.ledger.risk_state,
        "ephemeral_ticks_remaining": svc.ephemeral_tick_count(),
        "total_purged_ticks": total_purged,
        "checkpoint_key": shadow.checkpoint_key,
    }
    if summary_out:
        out_path = Path(summary_out)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(json.dumps(summary, indent=2), encoding="utf-8")
    return summary


def run_live_kite_shadow_session(
    *,
    symbols: tuple[str, ...],
    family: str = "vwap_reversion",
    product: str = "MIS",
    initial_cash: Decimal = Decimal("100000.00"),
    sync_instruments: bool = False,
    warmup_days: int = 0,
    poll_interval_sec: float = 1.0,
    checkpoint_every_sec: float = 30.0,
    max_runtime_sec: float | None = None,
    restore_checkpoint: bool = False,
    summary_out: str | None = None,
) -> Dict[str, Any]:
    """Connect to live KiteTicker MODE_FULL in Mode 3 paper shadow with EOD purge & watchdog."""
    redis_store = RedisStateStore(settings.redis_url)
    stored = redis_store.get_encrypted_json("kite:session:active", enc_key=settings.kite_session_enc_key)
    if not isinstance(stored, dict) or not stored.get("access_token"):
        raise RuntimeError(
            "No active encrypted Kite session in Redis (kite:session:active). Complete Kite OAuth login first."
        )
    if not settings.kite_api_key:
        raise RuntimeError("KITE_API_KEY is not configured in env/.env")

    access_token = str(stored["access_token"])
    store: PostgresHarnessStore | None = None
    try:
        store = PostgresHarnessStore(settings.postgres_url, open_pool=True)
    except Exception:
        store = None

    token_lookup: Dict[int, str] = {DEFAULT_TOKENS[s]: s for s in symbols if s in DEFAULT_TOKENS}
    adapter = KiteMarketDataAdapter(
        api_key=settings.kite_api_key,
        access_token=access_token,
        instrument_lookup=token_lookup,
        stale_threshold_seconds=settings.stale_threshold_seconds,
    )

    try:
        if sync_instruments and adapter.kite is not None:
            master = sync_instruments_master(
                kite_client=adapter.kite,
                exchange="NSE",
                symbols=symbols,
                harness_store=store,
                redis_store=redis_store,
                fno_symbols=symbols,
            )
            token_lookup = {int(rec["instrument_token"]): str(rec["symbol"]) for rec in master.values()}
            adapter.instrument_lookup = token_lookup
            adapter._symbol_to_token = {sym: tok for tok, sym in token_lookup.items()}

        if warmup_days > 0 and adapter.kite is not None:
            now_utc = datetime.now(timezone.utc)
            from_dt = now_utc - timedelta(days=warmup_days)
            for tok, sym in token_lookup.items():
                fetch_kite_historical_chunked(
                    adapter.kite,
                    instrument_token=tok,
                    symbol=sym,
                    interval="5minute",
                    from_dt=from_dt,
                    to_dt=now_utc,
                    harness_store=store,
                )

        fsm = SessionFSM()
        svc = MarketDataService(
            adapter=adapter,
            state_manager=MarketStateManager(stale_threshold_seconds=settings.stale_threshold_seconds),
            candle_aggregator=CandleAggregator(("1m", "5m", "15m")),
        )
        feed = KiteLiveFeed(svc, symbols=symbols, session_fsm=fsm)
        ks = KillSwitchController(redis_store=redis_store, fail_closed_on_redis_error=False)
        genome = _select_genome(family, symbols, product)
        today_ist = datetime.now(IST).date().isoformat()
        run_id = uuid5(NAMESPACE_OID, f"tb:shadow:live:{today_ist}:{family}:{product}")
        portfolio_id = uuid5(NAMESPACE_OID, f"tb:shadow:live:port:{run_id}")
        runner = HarnessRunner(
            RunConfig(
                run_id=run_id,
                portfolio_id=portfolio_id,
                bot_id=f"shadow-{family}",
                genome=genome,
                initial_cash=initial_cash,
                mode="PAPER_LIVE",
                data_source="BROKER_EPHEMERAL",
            ),
            session_fsm=fsm,
            kill_switch=ks,
            harness_store=store,
            redis_store=redis_store,
        )
        shadow = ShadowSessionRunner(
            runner=runner,
            live_feed=feed,
            market_data_service=svc,
            redis_store=redis_store,
            session_fsm=fsm,
            stale_threshold_seconds=settings.stale_threshold_seconds,
        )
        watchdog = KiteFeedWatchdog(
            adapter,
            kill_switch=ks,
            stale_threshold_seconds=settings.stale_threshold_seconds,
        )
        restored = shadow.restore_checkpoint() if restore_checkpoint else False

        stop_flag = [False]

        def _handle_sig(_signum: int, _frame: Any) -> None:
            stop_flag[0] = True

        signal.signal(signal.SIGINT, _handle_sig)
        signal.signal(signal.SIGTERM, _handle_sig)

        adapter.subscribe(symbols)
        adapter.connect(threaded=True)

        started = time.monotonic()
        last_ckpt = started
        total_events = 0
        total_purged = 0
        last_phase = "CLOSED_PRE"

        while not stop_flag[0]:
            for tick in adapter.drain_ticks():
                svc.ingest_tick(tick)
            now_utc = datetime.now(timezone.utc)
            batch = shadow.step_live_batch(now_utc=now_utc)
            watchdog.check_health(now_utc=now_utc, trigger_reconnect=True)
            total_events += int(batch["events_drained"])
            total_purged += int(batch["purged_ticks"])
            last_phase = str(batch["session_phase"])

            now_mono = time.monotonic()
            if now_mono - last_ckpt >= checkpoint_every_sec:
                shadow.save_checkpoint()
                last_ckpt = now_mono
            if max_runtime_sec is not None and (now_mono - started) >= max_runtime_sec:
                break
            if last_phase == "CLOSED_POST" and batch["open_positions"] == 0 and batch["ephemeral_ticks"] == 0:
                break
            time.sleep(max(0.1, poll_interval_sec))

        shadow.save_checkpoint()
        snap = runner.ledger.mark_to_market(runner._last_prices, datetime.now(timezone.utc))
        summary: Dict[str, Any] = {
            "mode": "PAPER_LIVE",
            "data_source": "BROKER_EPHEMERAL",
            "run_id": str(run_id),
            "genome_family": family,
            "product": product,
            "symbols": list(symbols),
            "events_drained": total_events,
            "checkpoint_restored": restored,
            "final_phase": last_phase,
            "open_positions": len(runner.ledger.positions),
            "trades_count": len(runner.ledger.roundtrip_trades),
            "final_cash": str(snap.cash),
            "final_equity": str(snap.equity),
            "risk_state": runner.ledger.risk_state,
            "ephemeral_ticks_remaining": svc.ephemeral_tick_count(),
            "total_purged_ticks": total_purged,
        }
        if summary_out:
            out_path = Path(summary_out)
            out_path.parent.mkdir(parents=True, exist_ok=True)
            out_path.write_text(json.dumps(summary, indent=2), encoding="utf-8")
        return summary
    finally:
        adapter.close()
        if store is not None:
            store.close()


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run Mode 3 ephemeral live-tick shadow session (no live orders)")
    mode_grp = parser.add_mutually_exclusive_group(required=True)
    mode_grp.add_argument("--mock-feed", action="store_true", help="Deterministic off-hours shadow drill")
    mode_grp.add_argument("--live-kite", action="store_true", help="Live KiteTicker MODE_FULL shadow session")
    parser.add_argument("--symbols", default=",".join(settings.instruments[:5]))
    parser.add_argument(
        "--genome",
        default="vwap_reversion",
        choices=["vwap_reversion", "orb_breakout", "ema_pullback", "vol_compression_break", "cash_only"],
    )
    parser.add_argument("--product", choices=["MIS", "CNC"], default="MIS")
    parser.add_argument("--initial-cash", type=float, default=100_000.0)
    parser.add_argument("--ticks", type=int, default=25, help="Number of ticks in --mock-feed mode")
    parser.add_argument("--no-simulate-eod", action="store_true", help="Skip 15:15/15:45 EOD steps in --mock-feed")
    parser.add_argument("--sync-instruments", action="store_true", help="Run /instruments sync before live stream")
    parser.add_argument("--warmup-days", type=int, default=0, help="Bounded Kite historical warmup days")
    parser.add_argument("--restore-checkpoint", action="store_true")
    parser.add_argument("--max-runtime-sec", type=float, default=None)
    parser.add_argument("--summary-out", default=None)
    args = parser.parse_args(argv)

    symbols = tuple(s.strip().upper() for s in args.symbols.split(",") if s.strip())
    if args.mock_feed:
        redis_opt: RedisStateStore | None = None
        try:
            candidate = RedisStateStore(settings.redis_url)
            if candidate.ping():
                redis_opt = candidate
        except Exception:
            redis_opt = None
        summary = run_mock_shadow_session(
            symbols=symbols,
            family=args.genome,
            product=args.product,
            initial_cash=Decimal(str(args.initial_cash)),
            ticks=args.ticks,
            restore_checkpoint=args.restore_checkpoint,
            simulate_eod=not args.no_simulate_eod,
            redis_store=redis_opt,
            summary_out=args.summary_out,
        )
    else:
        summary = run_live_kite_shadow_session(
            symbols=symbols,
            family=args.genome,
            product=args.product,
            initial_cash=Decimal(str(args.initial_cash)),
            sync_instruments=args.sync_instruments,
            warmup_days=args.warmup_days,
            max_runtime_sec=args.max_runtime_sec,
            restore_checkpoint=args.restore_checkpoint,
            summary_out=args.summary_out,
        )

    print(json.dumps(summary, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
