from __future__ import annotations

from datetime import date, datetime, time as dtime, timedelta, timezone
from decimal import Decimal
from typing import Any, Callable, Dict, List, Literal, Optional
from uuid import uuid4
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, Request
from fastapi.concurrency import run_in_threadpool
from pydantic import BaseModel, Field

from app.api.schemas import APIAppError, APIMeta, APIResponse
from app.config import Settings
from app.harness.baselines import DEFAULT_TOKENS, default_mvp_baseline_genomes
from app.harness.benchmark import BenchmarkConfig, run_stage1_benchmark
from app.harness.events import DecimalCandle, MarketEvent
from app.harness.feeds import InMemoryEventFeed, PostgresBarFeed
from app.harness.genome import StrategyGenome
from app.harness.promotion import PromotionEvidence, evaluate_promotion_proof
from app.harness.runner import HarnessRunner, RunConfig, RunSummary
from app.risk.kill_switch import KillSwitchController
from app.risk.limits import HardRiskLimits
from app.sim.session_fsm import SessionFSM
from app.storage import PostgresHarnessStore, RedisStateStore
from app.time_utils import ensure_utc

IST = ZoneInfo("Asia/Kolkata")


class RunCreateRequest(BaseModel):
    mode: Literal["BACKTEST", "PAPER_LIVE", "LIVE"] = "BACKTEST"
    data_source: Literal["SYNTHETIC", "POSTGRES"] = "SYNTHETIC"
    genome_id: Optional[str] = None
    initial_cash: float = Field(default=100_000.0, gt=0.0)
    seed: int = Field(default=42, ge=0)
    symbols: Optional[List[str]] = None
    bars: int = Field(default=40, ge=5, le=500)
    product: Literal["MIS", "CNC"] = "MIS"
    timeframe: Literal["1m", "5m", "15m"] = "5m"
    price_basis: Literal["ADJUSTED", "RAW"] = "ADJUSTED"
    start_date: Optional[str] = None
    end_date: Optional[str] = None


class BenchmarkCreateRequest(BaseModel):
    data_source: Literal["SYNTHETIC", "POSTGRES"] = "SYNTHETIC"
    symbols: Optional[List[str]] = None
    products: List[Literal["MIS", "CNC"]] = Field(default_factory=lambda: ["MIS"])
    timeframe: Literal["1m", "5m", "15m"] = "5m"
    price_basis: Literal["ADJUSTED", "RAW"] = "ADJUSTED"
    sessions: int = Field(default=40, ge=10, le=500)
    bars_per_session: int = Field(default=26, ge=12, le=75)
    initial_cash: float = Field(default=100_000.0, gt=0.0)
    seed: int = Field(default=42, ge=0)
    start_date: Optional[str] = None
    end_date: Optional[str] = None
    n_bootstrap: int = Field(default=400, ge=50, le=2000)
    n_mc_draws: int = Field(default=400, ge=50, le=2000)


class EvaluatePromotionRequest(BaseModel):
    backtest_run_id: str
    paper_run_ids: List[str] = Field(default_factory=list)
    cpcv_median_sharpe_15x: float = 0.0
    cpcv_losing_paths: int = 1
    dsr: float = 0.0
    pbo: float = 1.0
    spa_p_value: float = 1.0
    wfe: float = 0.0
    shadow_data_sources: List[str] = Field(default_factory=list)
    shadow_sessions: int = 0
    shadow_trades_count: int = 0
    shadow_distinct_regimes: int = 0
    shadow_hard_breaches: int = 0
    shadow_net_pnl_inr: float = 0.0
    shadow_max_dd_pct: float = 1.0
    shadow_avg_slippage_bps: float = 0.0
    backtest_modeled_slippage_bps: float = 2.0
    shadow_trade_returns_bps: List[float] = Field(default_factory=list)
    backtest_trade_returns_bps: List[float] = Field(default_factory=list)


def _build_synthetic_bar_events(symbols: tuple[str, ...], bars: int) -> List[MarketEvent]:
    base = datetime(2026, 12, 21, 3, 45, tzinfo=timezone.utc)  # 09:15 IST Monday
    events: List[MarketEvent] = []
    for sym in symbols:
        token = DEFAULT_TOKENS.get(sym, 738561)
        px = Decimal("1500.00") if sym == "RELIANCE" else Decimal("1200.00")
        for idx in range(bars):
            ts = base + timedelta(minutes=5 * idx)
            delta = Decimal("-3.00") if idx in {4, 5, 6, 12, 13} else Decimal("2.20") if idx % 3 == 0 else Decimal("0.40")
            open_px = px
            close_px = max(Decimal("100.00"), open_px + delta)
            high_px = max(open_px, close_px) + Decimal("2.00")
            low_px = min(open_px, close_px) - Decimal("2.00")
            px = close_px
            bar = DecimalCandle(
                symbol=sym,
                instrument_token=token,
                timeframe="5m",
                ts=ts,
                open=open_px,
                high=high_px,
                low=low_px,
                close=close_px,
                volume=50_000 + (idx % 4) * 12_000,
            )
            events.append(MarketEvent(kind="BAR_CLOSE", ts=ts, symbol=sym, payload=bar))
    return events


class HarnessManager:
    """In-process registry for Stage 1 MVP baseline genomes, runs, portfolios, and risk events."""

    def __init__(
        self,
        *,
        settings_getter: Callable[[], Settings],
        harness_store: PostgresHarnessStore,
        redis_store: RedisStateStore,
        kill_switch: KillSwitchController,
        hard_limits: HardRiskLimits | None = None,
    ) -> None:
        self._settings_getter = settings_getter
        self.harness_store = harness_store
        self.redis_store = redis_store
        self.kill_switch = kill_switch
        self.hard_limits = hard_limits or HardRiskLimits()

        configured = tuple(settings_getter().instruments or ["RELIANCE", "HDFCBANK", "ICICIBANK", "INFY", "TCS"])
        self._genomes: Dict[str, StrategyGenome] = {
            str(g.genome_id): g for g in default_mvp_baseline_genomes(symbols=configured, product="MIS")
        }
        self._runs: Dict[str, RunSummary] = {}
        self._active_runners: Dict[str, HarnessRunner] = {}
        self._portfolios: Dict[tuple[str, str], Dict[str, Any]] = {}
        self._risk_events: List[Dict[str, Any]] = []
        self._latest_benchmark: Optional[Dict[str, Any]] = None

    def list_genomes(self) -> List[Dict[str, Any]]:
        return [g.model_dump(mode="json") for g in self._genomes.values()]

    def get_genome(self, genome_id: str) -> Optional[StrategyGenome]:
        return self._genomes.get(genome_id)

    def latest_benchmark(self) -> Optional[Dict[str, Any]]:
        return self._latest_benchmark

    def run_benchmark(self, req: BenchmarkCreateRequest) -> Dict[str, Any]:
        default_syms = tuple(self._settings_getter().instruments[:5] or ["RELIANCE", "HDFCBANK", "ICICIBANK", "INFY", "TCS"])
        symbols = tuple(s.strip().upper() for s in (req.symbols or list(default_syms)) if s.strip()) or default_syms
        products = tuple(req.products) or ("MIS",)
        try:
            start_d = date.fromisoformat(req.start_date[:10]) if req.start_date else None
            end_d = date.fromisoformat(req.end_date[:10]) if req.end_date else None
        except ValueError as exc:
            raise APIAppError(status_code=400, code="INVALID_DATE", message=f"Invalid date format: {exc}") from exc
        if req.data_source == "POSTGRES" and self.harness_store._pool is None:
            raise APIAppError(
                status_code=503,
                code="POSTGRES_UNAVAILABLE",
                message="PostgreSQL pool is not open for POSTGRES benchmark source",
            )
        cfg = BenchmarkConfig(
            data_source=req.data_source,
            symbols=symbols,
            products=products,
            timeframe=req.timeframe,
            price_basis=req.price_basis,
            sessions=req.sessions,
            bars_per_session=req.bars_per_session,
            initial_cash=Decimal(str(req.initial_cash)),
            seed=req.seed,
            start_date=start_d,
            end_date=end_d,
            n_bootstrap=req.n_bootstrap,
            n_mc_draws=req.n_mc_draws,
        )
        report = run_stage1_benchmark(
            cfg,
            harness_store=self.harness_store if req.data_source == "POSTGRES" else None,
            hard_limits=self.hard_limits,
        )
        data = report.to_dict()
        self._latest_benchmark = data
        return data

    def list_runs(self) -> List[Dict[str, Any]]:
        return [r.to_dict() for r in self._runs.values()]

    def get_run(self, run_id: str) -> Optional[Dict[str, Any]]:
        summary = self._runs.get(run_id)
        return summary.to_dict() if summary is not None else None

    def get_portfolio(self, run_id: str, bot_id: str) -> Optional[Dict[str, Any]]:
        return self._portfolios.get((run_id, bot_id))

    def active_bot_halts(self) -> List[Dict[str, Any]]:
        halts: List[Dict[str, Any]] = []
        for (rid, bid), snap in self._portfolios.items():
            if snap.get("risk_state") in {"DAILY_HALT", "HARD_HALT"}:
                halts.append({"run_id": rid, "bot_id": bid, "risk_state": snap["risk_state"]})
        return halts

    def query_risk_events(
        self,
        *,
        run_id: str | None = None,
        severity: str | None = None,
        limit: int = 100,
    ) -> List[Dict[str, Any]]:
        rows = self._risk_events
        if run_id:
            rows = [r for r in rows if r.get("run_id") == run_id]
        if severity:
            sev = severity.strip().upper()
            rows = [r for r in rows if str(r.get("severity", "")).upper() == sev]
        return rows[-max(1, min(500, limit)) :]

    def stop_run(self, run_id: str) -> Optional[Dict[str, Any]]:
        runner = self._active_runners.get(run_id)
        if runner is not None:
            runner.stop()
        summary = self._runs.get(run_id)
        if summary is None:
            return None
        stopped_dict = summary.to_dict()
        stopped_dict["status"] = "STOPPED"
        return stopped_dict

    def execute_run(self, req: RunCreateRequest) -> RunSummary:
        if req.genome_id is not None:
            genome = self._genomes.get(req.genome_id)
            if genome is None:
                raise APIAppError(
                    status_code=404,
                    code="GENOME_NOT_FOUND",
                    message=f"Genome not found: {req.genome_id}",
                )
        else:
            genome = next(iter(self._genomes.values()))

        symbols = tuple(s.strip().upper() for s in (req.symbols or list(genome.symbols)) if s.strip())
        if not symbols:
            symbols = genome.symbols
        run_genome = genome.model_copy(update={"symbols": symbols, "product": req.product})

        run_id = uuid4()
        portfolio_id = uuid4()
        bot_id = run_genome.primary_family
        cfg = RunConfig(
            run_id=run_id,
            portfolio_id=portfolio_id,
            bot_id=bot_id,
            genome=run_genome,
            initial_cash=Decimal(str(req.initial_cash)),
            seed=req.seed,
            primary_timeframe=req.timeframe,
            hard_limits=self.hard_limits,
            mode="BACKTEST" if req.mode == "BACKTEST" else "PAPER_LIVE",
            data_source=req.data_source,
        )
        runner = HarnessRunner(
            cfg,
            session_fsm=SessionFSM(),
            kill_switch=self.kill_switch,
            harness_store=self.harness_store,
            redis_store=self.redis_store,
        )
        rid_str = str(run_id)
        self._active_runners[rid_str] = runner
        try:
            feed: PostgresBarFeed | InMemoryEventFeed
            if req.data_source == "POSTGRES":
                try:
                    end_ts = (
                        datetime.combine(date.fromisoformat(req.end_date[:10]), dtime(23, 59, 59), tzinfo=IST).astimezone(
                            timezone.utc
                        )
                        if req.end_date and len(req.end_date) <= 10
                        else (ensure_utc(req.end_date) if req.end_date else datetime.now(timezone.utc))
                    )
                    start_ts = (
                        datetime.combine(date.fromisoformat(req.start_date[:10]), dtime(0, 0, 0), tzinfo=IST).astimezone(
                            timezone.utc
                        )
                        if req.start_date and len(req.start_date) <= 10
                        else (ensure_utc(req.start_date) if req.start_date else end_ts - timedelta(days=30))
                    )
                except ValueError as exc:
                    raise APIAppError(
                        status_code=400,
                        code="INVALID_DATE",
                        message=f"Invalid date range: {exc}",
                    ) from exc
                feed = PostgresBarFeed(
                    self.harness_store,
                    symbols=symbols,
                    timeframes=(req.timeframe,),
                    start=start_ts,
                    end=end_ts,
                    price_basis=req.price_basis,
                    session_fsm=SessionFSM(),
                )
            else:
                feed = InMemoryEventFeed(_build_synthetic_bar_events(symbols, req.bars))
            summary = runner.run(feed)
        finally:
            self._active_runners.pop(rid_str, None)

        self._runs[rid_str] = summary
        view = runner.ledger.view(runner._last_prices, summary.ended_ts or datetime.now(timezone.utc))
        self._portfolios[(rid_str, bot_id)] = {
            "run_id": rid_str,
            "portfolio_id": str(portfolio_id),
            "bot_id": bot_id,
            "genome_id": str(run_genome.genome_id),
            "cash": str(view.cash),
            "reserved_cash": str(view.reserved_cash),
            "equity": str(view.equity),
            "day_start_equity": str(view.day_start_equity),
            "hwm": str(view.hwm),
            "cppi_floor": str(view.cppi_floor),
            "realized_pnl_today": str(view.realized_pnl_today),
            "unrealized_pnl": str(view.unrealized_pnl),
            "trades_today": view.trades_today,
            "risk_state": view.risk_state,
            "size_multiplier": str(view.size_multiplier),
            "positions": [
                {
                    "symbol": p.symbol,
                    "product": p.product,
                    "qty": p.qty,
                    "avg_entry_price": str(p.avg_entry_price),
                    "stop_loss_price": str(p.stop_loss_price) if p.stop_loss_price is not None else None,
                    "breakeven_locked": p.breakeven_locked,
                }
                for p in view.positions.values()
            ],
            "roundtrip_trades": [
                {
                    "symbol": t.symbol,
                    "product": t.product,
                    "qty": t.qty,
                    "entry_price": str(t.entry_price),
                    "exit_price": str(t.exit_price),
                    "gross_pnl": str(t.gross_pnl),
                    "total_cost": str(t.total_cost),
                    "net_pnl": str(t.net_pnl),
                    "exit_reason": t.exit_reason,
                }
                for t in runner.ledger.roundtrip_trades
            ],
        }
        for evt in runner.governor.risk_events:
            d = evt.to_dict()
            d["run_id"] = rid_str
            d["bot_id"] = bot_id
            self._risk_events.append(d)
        return summary


def build_harness_router(*, manager: HarnessManager, write_guard: Any, live_gate: Any = None) -> APIRouter:
    router = APIRouter(tags=["harness"])

    def _meta(request: Request) -> APIMeta:
        return APIMeta(request_id=getattr(request.state, "request_id", "req_unknown"))

    @router.post("/runs", dependencies=[Depends(write_guard)], response_model=APIResponse[Dict[str, Any]])
    async def create_run(request: Request, body: RunCreateRequest):
        if body.mode == "LIVE":
            raise APIAppError(
                status_code=403,
                code="LIVE_EXECUTION_LOCKED",
                message="Mode 4 LIVE execution is 4-lock disabled in Stage 1 MVP",
            )
        summary = await run_in_threadpool(manager.execute_run, body)
        return APIResponse(success=True, data=summary.to_dict(), meta=_meta(request), error=None)

    @router.get("/runs", response_model=APIResponse[List[Dict[str, Any]]])
    def list_runs(request: Request):
        return APIResponse(success=True, data=manager.list_runs(), meta=_meta(request), error=None)

    @router.get("/runs/{run_id}", response_model=APIResponse[Dict[str, Any]])
    def get_run(request: Request, run_id: str):
        data = manager.get_run(run_id)
        if data is None:
            raise APIAppError(status_code=404, code="RUN_NOT_FOUND", message=f"Run not found: {run_id}")
        return APIResponse(success=True, data=data, meta=_meta(request), error=None)

    @router.post("/runs/{run_id}/stop", dependencies=[Depends(write_guard)], response_model=APIResponse[Dict[str, Any]])
    def stop_run(request: Request, run_id: str):
        data = manager.stop_run(run_id)
        if data is None:
            raise APIAppError(status_code=404, code="RUN_NOT_FOUND", message=f"Run not found: {run_id}")
        return APIResponse(success=True, data=data, meta=_meta(request), error=None)

    @router.get("/genomes", response_model=APIResponse[List[Dict[str, Any]]])
    def list_genomes(request: Request):
        return APIResponse(success=True, data=manager.list_genomes(), meta=_meta(request), error=None)

    @router.get("/genomes/{genome_id}", response_model=APIResponse[Dict[str, Any]])
    def get_genome(request: Request, genome_id: str):
        genome = manager.get_genome(genome_id)
        if genome is None:
            raise APIAppError(status_code=404, code="GENOME_NOT_FOUND", message=f"Genome not found: {genome_id}")
        return APIResponse(success=True, data=genome.model_dump(mode="json"), meta=_meta(request), error=None)

    @router.post("/genomes/{genome_id}/evaluate-promotion", dependencies=[Depends(write_guard)], response_model=APIResponse[Dict[str, Any]])
    async def evaluate_promotion(request: Request, genome_id: str, body: EvaluatePromotionRequest):
        from uuid import UUID

        genome = manager.get_genome(genome_id)
        if genome is None:
            raise APIAppError(status_code=404, code="GENOME_NOT_FOUND", message=f"Genome not found: {genome_id}")
        try:
            bt_uuid = UUID(body.backtest_run_id)
            paper_uuids = tuple(UUID(x) for x in body.paper_run_ids)
        except ValueError as exc:
            raise APIAppError(status_code=400, code="INVALID_UUID", message=f"Invalid run UUID: {exc}") from exc

        evidence = PromotionEvidence(
            genome_id=genome.genome_id,
            backtest_run_id=bt_uuid,
            paper_run_ids=paper_uuids,
            cpcv_median_sharpe_15x=body.cpcv_median_sharpe_15x,
            cpcv_losing_paths=body.cpcv_losing_paths,
            dsr=body.dsr,
            pbo=body.pbo,
            spa_p_value=body.spa_p_value,
            wfe=body.wfe,
            shadow_data_sources=tuple(body.shadow_data_sources),
            shadow_sessions=body.shadow_sessions,
            shadow_trades_count=body.shadow_trades_count,
            shadow_distinct_regimes=body.shadow_distinct_regimes,
            shadow_hard_breaches=body.shadow_hard_breaches,
            shadow_net_pnl_inr=Decimal(str(body.shadow_net_pnl_inr)),
            shadow_max_dd_pct=body.shadow_max_dd_pct,
            shadow_avg_slippage_bps=body.shadow_avg_slippage_bps,
            backtest_modeled_slippage_bps=body.backtest_modeled_slippage_bps,
            shadow_trade_returns_bps=tuple(body.shadow_trade_returns_bps),
            backtest_trade_returns_bps=tuple(body.backtest_trade_returns_bps),
        )
        proof = evaluate_promotion_proof(evidence)
        if live_gate is not None:
            live_gate.store_proof(proof)
        if manager.harness_store._pool is not None:
            try:
                await run_in_threadpool(
                    manager.harness_store.upsert_promotion_proof,
                    proof_id=str(proof.proof_id),
                    genome_id=str(proof.genome_id),
                    backtest_run_id=str(proof.backtest_run_id),
                    paper_run_ids=[str(r) for r in proof.paper_run_ids],
                    checks_json={"checks": proof.checks, "metrics": proof.metrics},
                    passed=proof.passed,
                    expires_at=proof.expires_at,
                )
            except Exception:
                pass
        return APIResponse(success=True, data=proof.to_dict(), meta=_meta(request), error=None)

    @router.post("/benchmark", dependencies=[Depends(write_guard)], response_model=APIResponse[Dict[str, Any]])
    async def create_benchmark(request: Request, body: BenchmarkCreateRequest):
        data = await run_in_threadpool(manager.run_benchmark, body)
        return APIResponse(success=True, data=data, meta=_meta(request), error=None)

    @router.get("/benchmark/latest", response_model=APIResponse[Optional[Dict[str, Any]]])
    def get_latest_benchmark(request: Request):
        return APIResponse(success=True, data=manager.latest_benchmark(), meta=_meta(request), error=None)

    @router.get("/promotions", response_model=APIResponse[List[Dict[str, Any]]])
    def list_promotions(request: Request):
        proofs = live_gate.list_proofs() if live_gate is not None else []
        return APIResponse(success=True, data=proofs, meta=_meta(request), error=None)

    @router.get("/portfolios/{run_id}/{bot_id}", response_model=APIResponse[Dict[str, Any]])
    def get_portfolio(request: Request, run_id: str, bot_id: str):
        data = manager.get_portfolio(run_id, bot_id)
        if data is None:
            raise APIAppError(
                status_code=404,
                code="PORTFOLIO_NOT_FOUND",
                message=f"Portfolio not found for run={run_id}, bot={bot_id}",
            )
        return APIResponse(success=True, data=data, meta=_meta(request), error=None)

    return router
