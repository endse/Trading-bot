from __future__ import annotations

from datetime import datetime, timedelta, timezone
from decimal import Decimal
from uuid import uuid4

from cryptography.fernet import Fernet
from fastapi.testclient import TestClient

from app import main as main_mod
from app.harness.benchmark import BenchmarkConfig, run_stage1_benchmark
from app.routes.live_routes import LiveGateManager
from app.risk.kill_switch import KillSwitchController
from app.config import Settings


def test_stage1_benchmark_synthetic_evaluates_all_5_baselines_and_cash_sentinel():
    cfg = BenchmarkConfig(
        data_source="SYNTHETIC",
        symbols=("RELIANCE", "HDFCBANK"),
        products=("MIS",),
        sessions=25,
        bars_per_session=20,
        initial_cash=Decimal("100000.00"),
        seed=17,
        n_bootstrap=100,
        n_mc_draws=100,
        n_perms=100,
    )
    rep1 = run_stage1_benchmark(cfg)
    rep2 = run_stage1_benchmark(cfg)

    assert len(rep1.rows) == 5
    assert rep1.n_trials_logged == 5
    assert rep1.sessions_evaluated == 25
    assert rep1.benchmark_id == rep2.benchmark_id

    cash_row = next(r for r in rep1.rows if r.primary_family == "cash_only")
    assert cash_row.trades_count == 0
    assert cash_row.net_pnl == "0.00"
    assert cash_row.passed_7_stage_gate is False

    # Short 25-day synthetic run must never falsely pass the 1250-obs DSR gate
    assert rep1.any_baseline_passed_gate is False
    assert all(r.stage_checks["stage_4_dsr"] is False for r in rep1.rows)
    assert rep1.promotion_evidence_template.get("shadow_data_sources") == []

    # Determinism check
    assert [r.final_equity for r in rep1.rows] == [r.final_equity for r in rep2.rows]
    assert [r.trades_count for r in rep1.rows] == [r.trades_count for r in rep2.rows]


def test_stage1_benchmark_compare_mis_vs_cnc_and_csv_source(tmp_path):
    csv_file = tmp_path / "bars.csv"
    base = datetime(2026, 9, 1, 3, 45, tzinfo=timezone.utc)
    lines = ["symbol,timestamp,open,high,low,close,volume,instrument_token"]
    px = 1500.0
    for day in range(12):
        day_base = base + timedelta(days=day)
        if day_base.weekday() >= 5:
            continue
        for b in range(6):
            ts = day_base + timedelta(minutes=5 * b)
            step = -2.5 if b == 2 else 1.5
            nxt = px + step
            lines.append(
                f"RELIANCE,{ts.isoformat()},{px:.2f},{max(px, nxt)+1:.2f},{min(px, nxt)-1:.2f},{nxt:.2f},40000,738561"
            )
            px = nxt
    csv_file.write_text("\n".join(lines), encoding="utf-8")

    cfg = BenchmarkConfig(
        data_source="CSV",
        csv_path=str(csv_file),
        symbols=("RELIANCE",),
        products=("MIS", "CNC"),
        n_bootstrap=80,
        n_mc_draws=80,
        n_perms=80,
    )
    rep = run_stage1_benchmark(cfg)
    assert len(rep.rows) == 10
    assert {r.product for r in rep.rows} == {"MIS", "CNC"}


def test_harness_benchmark_promotions_and_date_filter_routes(monkeypatch):
    mem_redis: dict[str, tuple[str, int | None]] = {}

    class MemRedis:
        def ping(self):
            return True

        def set(self, k, v, ex=None):
            mem_redis[k] = (v, ex)
            return True

        def get(self, k):
            row = mem_redis.get(k)
            return row[0] if row else None

        def ttl(self, k):
            row = mem_redis.get(k)
            return int(row[1]) if row and row[1] else -2

    monkeypatch.setattr(main_mod.redis_store, "_client", MemRedis())
    monkeypatch.setattr(main_mod.harness_store, "open", lambda: None)
    monkeypatch.setattr(main_mod.harness_store, "_pool", None)
    monkeypatch.setattr(main_mod.postgres_store, "healthcheck", lambda: True)
    monkeypatch.setattr(main_mod.settings, "harness_admin_token", "bench-secret")
    monkeypatch.setattr(main_mod.settings, "app_env", "dev")
    monkeypatch.setattr(main_mod.settings, "kite_session_enc_key", Fernet.generate_key().decode("ascii"))
    monkeypatch.setattr(main_mod.settings, "api_rate_limit_per_sec", 50)
    main_mod.rate_limiter.reset()
    headers = {"Authorization": "Bearer bench-secret"}

    with TestClient(main_mod.app) as client:
        # Auth enforced on benchmark POST
        assert client.post("/api/v1/harness/benchmark", json={}).status_code == 401

        resp = client.post(
            "/api/v1/harness/benchmark",
            json={
                "data_source": "SYNTHETIC",
                "symbols": ["RELIANCE"],
                "products": ["MIS"],
                "sessions": 12,
                "bars_per_session": 14,
                "n_bootstrap": 60,
                "n_mc_draws": 60,
                "seed": 9,
            },
            headers=headers,
        )
        assert resp.status_code == 200
        bdata = resp.json()["data"]
        assert len(bdata["rows"]) == 5

        latest = client.get("/api/v1/harness/benchmark/latest")
        assert latest.status_code == 200
        assert latest.json()["data"]["benchmark_id"] == bdata["benchmark_id"]

        # Promotions listing returns stored evaluations
        gid = bdata["rows"][0]["genome_id"]
        ev = client.post(
            f"/api/v1/harness/genomes/{gid}/evaluate-promotion",
            json={
                "backtest_run_id": bdata["rows"][0]["run_id"],
                "shadow_data_sources": ["BROKER_EPHEMERAL"],
                "shadow_sessions": 1,
                "shadow_trades_count": 2,
                "shadow_distinct_regimes": 1,
            },
            headers=headers,
        )
        assert ev.status_code == 200
        pid = ev.json()["data"]["proof_id"]
        plist = client.get("/api/v1/harness/promotions")
        assert plist.status_code == 200
        assert any(p["proof_id"] == pid for p in plist.json()["data"])

        # Invalid date rejected cleanly on POSTGRES run request
        bad = client.post(
            "/api/v1/harness/runs",
            json={"mode": "BACKTEST", "data_source": "POSTGRES", "start_date": "not-a-date"},
            headers=headers,
        )
        assert bad.status_code == 400
        assert bad.json()["error"]["code"] == "INVALID_DATE"


def test_live_gate_manager_hydrates_proof_from_postgres():
    now = datetime.now(timezone.utc)
    proof_id = uuid4()
    genome_id = uuid4()
    bt_id = uuid4()

    class FakeStore:
        _pool = object()

        def get_promotion_proof(self, pid: str):
            if pid != str(proof_id):
                return None
            return {
                "proof_id": str(proof_id),
                "genome_id": str(genome_id),
                "backtest_run_id": str(bt_id),
                "paper_run_ids": [],
                "checks_json": {
                    "checks": {"offline_7_stage_passed": True},
                    "metrics": {"phi_slip": 1.1},
                },
                "passed": True,
                "created_at": now,
                "expires_at": now + timedelta(days=7),
            }

    class DummyRedis:
        def get_state(self, _k):
            return None

        def ttl(self, _k):
            return None

    mgr = LiveGateManager(
        settings_getter=lambda: Settings(_env_file=None),
        redis_store=DummyRedis(),  # type: ignore[arg-type]
        kill_switch=KillSwitchController(),
        harness_store=FakeStore(),  # type: ignore[arg-type]
    )
    loaded = mgr.get_proof(str(proof_id))
    assert loaded is not None
    assert loaded.passed is True
    assert str(loaded.genome_id) == str(genome_id)
    assert any(p["proof_id"] == str(proof_id) for p in mgr.list_proofs())
