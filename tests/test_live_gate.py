from __future__ import annotations

from datetime import datetime, timedelta, timezone
from decimal import Decimal
from uuid import uuid4

import pytest

from app.config import Settings
from app.execution import (
    BrokerMarginMirror,
    KiteLiveBroker,
    LIVE_UNLOCK_REDIS_KEY,
    LiveExecutionLockedError,
    evaluate_four_locks,
)
from app.harness.events import ApprovedOrder, BrokerAccountSnapshot, FillEvent, OrderIntent
from app.harness.promotion import PromotionProof
from app.risk.kill_switch import KillSwitchController


class _LeaseRedis:
    def __init__(self) -> None:
        self.store: dict[str, tuple[object, int]] = {}

    def ping(self) -> bool:
        return True

    def set_state(self, k: str, v, *, ttl_seconds: int | None = None) -> bool:
        self.store[k] = (v, int(ttl_seconds or 3600))
        return True

    def get_state(self, k: str):
        row = self.store.get(k)
        return row[0] if row else None

    def ttl(self, k: str) -> int | None:
        row = self.store.get(k)
        return row[1] if row else None

    def delete(self, k: str) -> bool:
        self.store.pop(k, None)
        return True


class _FakeKite:
    def __init__(self) -> None:
        self.placed: list[dict] = []
        self.cancelled: list[str] = []
        self.modified: list[dict] = []
        self.pos_net: list[dict] = []
        self.holdings_rows: list[dict] = []
        self.orders_rows: list[dict] = []
        self.cash_net: float = 100000.0

    def place_order(self, **kwargs):
        self.placed.append(kwargs)
        return f"KITE-{len(self.placed)}"

    def cancel_order(self, variety, order_id):
        self.cancelled.append(order_id)

    def modify_order(self, variety, order_id, price, quantity):
        self.modified.append({"order_id": order_id, "price": price, "quantity": quantity})

    def positions(self):
        return {"net": self.pos_net}

    def holdings(self):
        return self.holdings_rows

    def orders(self):
        return self.orders_rows

    def margins(self):
        return {"equity": {"net": self.cash_net}}


def _passing_proof(now: datetime) -> PromotionProof:
    return PromotionProof(
        proof_id=uuid4(),
        genome_id=uuid4(),
        backtest_run_id=uuid4(),
        paper_run_ids=(uuid4(),),
        passed=True,
        checks={"offline_7_stage_passed": True},
        failed_checks=(),
        metrics={},
        created_at=now,
        expires_at=now + timedelta(days=7),
    )


def test_four_lock_guard_blocks_when_any_lock_missing_and_allows_all_four():
    now = datetime(2026, 12, 21, 4, 0, tzinfo=timezone.utc)
    proof = _passing_proof(now)
    redis = _LeaseRedis()
    ks = KillSwitchController()
    kite = _FakeKite()
    mirror = BrokerMarginMirror(starting_broker_balance=Decimal("100000.00"))

    # Default settings: LIVE_TRADING_ENABLED=False, cap=0, no lease -> locked
    s_default = Settings(_env_file=None)
    with pytest.raises(LiveExecutionLockedError) as exc_info:
        KiteLiveBroker(
            settings=s_default, redis_store=redis, kill_switch=ks, mode="LIVE",  # type: ignore[arg-type]
            proof=proof, kite_client=kite, margin_mirror=mirror, now_utc=now,
        )
    assert "ENV_LIVE_TRADING_ENABLED" in exc_info.value.missing_locks
    assert "ENV_CAPITAL_CAP" in exc_info.value.missing_locks
    assert "REDIS_LIVE_UNLOCK_LEASE" in exc_info.value.missing_locks

    # Unlock all 4 locks and verify cap clamping
    s_open = Settings(_env_file=None, live_trading_enabled=True, live_capital_cap_inr=50000.0)
    redis.set_state(
        LIVE_UNLOCK_REDIS_KEY,
        {
            "proof_id": str(proof.proof_id),
            "genome_id": str(proof.genome_id),
            "expires_at": (now + timedelta(hours=4)).isoformat(),
        },
        ttl_seconds=14400,
    )
    lock_st = evaluate_four_locks(
        settings=s_open, redis_store=redis, mode="LIVE", proof=proof,  # type: ignore[arg-type]
        requested_cap_inr=Decimal("200000.00"), now_utc=now,
    )
    assert lock_st.all_locks_open is True
    assert lock_st.effective_capital_cap_inr == Decimal("50000.00")

    broker = KiteLiveBroker(
        settings=s_open, redis_store=redis, kill_switch=ks, mode="LIVE",  # type: ignore[arg-type]
        proof=proof, kite_client=kite, margin_mirror=mirror, now_utc=now,
    )
    oid = uuid4()
    intent = OrderIntent(
        bot_id="live-1", genome_id=proof.genome_id, symbol="RELIANCE", instrument_token=738561,
        product="MIS", side="BUY", order_type="MARKET_COLLAR", tif="DAY", qty=10,
        limit_price=None, trigger_price=None, stop_loss_price=Decimal("1490.00"),
        take_profit_price=Decimal("1520.00"), expected_edge_bps=Decimal("80"), reason="test", ts=now,
    )
    app_ord = ApprovedOrder(
        order_id=oid, client_order_tag=f"TB{oid.hex[:16]}", intent=intent, approved_qty=10,
        collared_limit_price=Decimal("1503.70"), trigger_price=None, stop_loss_price=Decimal("1490.00"),
        reserved_cash=Decimal("15050.00"), market_protection_pct=-1, algo_id="TB-MVP-01",
    )
    ack = broker.submit(app_ord)
    assert ack.accepted is True
    assert kite.placed[0]["order_type"] == "LIMIT"  # Never naked MARKET
    assert kite.placed[0]["market_protection"] == -1
    assert kite.placed[0]["tag"] == app_ord.client_order_tag

    # Armed kill-switch blocks dispatch synchronously
    ks.activate("Emergency stop", ts=now)
    blocked = broker.submit(app_ord)
    assert blocked.accepted is False
    assert "KILL_SWITCH" in (blocked.reject_reason or "")


def test_broker_margin_mirror_no_false_halt_on_mis_and_halts_on_real_divergence():
    now = datetime(2026, 12, 21, 5, 0, tzinfo=timezone.utc)
    mirror = BrokerMarginMirror(starting_broker_balance=Decimal("100000.00"), mis_margin_ratio=Decimal("0.20"))
    fill = FillEvent(
        fill_id=uuid4(), order_id=uuid4(), broker_order_id="K1", broker_trade_id="TR1",
        run_id=uuid4(), portfolio_id=uuid4(), genome_id=uuid4(), bot_id="live-1",
        symbol="RELIANCE", product="MIS", side="BUY", qty=50, fill_price=Decimal("2000.00"),
        ref_mid_price=Decimal("2000.00"), slippage_bps=Decimal("0"), fees_breakdown={"brokerage": Decimal("20")},
        total_fee=Decimal("20.00"), ts=now,
    )
    mirror.on_fill(fill)
    # Zerodha blocks ~20% margin = Rs 20,000 -> live_balance Rs 80,000 (NOT Rs 0!)
    ok_snap = BrokerAccountSnapshot(
        ts=now, available_cash=Decimal("79990.00"), positions={"RELIANCE": 50}, holdings={}, open_order_ids=(),
    )
    ok_res = mirror.reconcile_against_broker(ok_snap, now_utc=now)
    assert ok_res.ok is True and ok_res.hard_halt_required is False

    # Post-grace 1-share mismatch triggers HARD_HALT
    bad_qty_snap = BrokerAccountSnapshot(
        ts=now, available_cash=Decimal("80000.00"), positions={"RELIANCE": 49}, holdings={}, open_order_ids=(),
    )
    grace_res = mirror.reconcile_against_broker(bad_qty_snap, now_utc=now, in_flight_order_ages_sec={"K1": 1.0})
    assert grace_res.ok is True and grace_res.in_grace_window is True

    halt_res = mirror.reconcile_against_broker(bad_qty_snap, now_utc=now)
    assert halt_res.ok is False and halt_res.hard_halt_required is True
    assert "RELIANCE" in halt_res.qty_mismatches

    # > Rs 50 unexplained margin drift triggers HARD_HALT
    bad_cash_snap = BrokerAccountSnapshot(
        ts=now, available_cash=Decimal("79800.00"), positions={"RELIANCE": 50}, holdings={}, open_order_ids=(),
    )
    cash_halt = mirror.reconcile_against_broker(bad_cash_snap, now_utc=now)
    assert cash_halt.ok is False and cash_halt.hard_halt_required is True


def test_live_and_promotion_routes_enforce_locks_auth_and_clamping(monkeypatch):
    from cryptography.fernet import Fernet
    from fastapi.testclient import TestClient

    from app import main as main_mod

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

        def delete(self, k):
            mem_redis.pop(k, None)
            return True

    monkeypatch.setattr(main_mod.redis_store, "_client", MemRedis())
    monkeypatch.setattr(main_mod.harness_store, "open", lambda: None)
    monkeypatch.setattr(main_mod.harness_store, "_pool", None)
    monkeypatch.setattr(main_mod.postgres_store, "healthcheck", lambda: True)
    monkeypatch.setattr(main_mod.settings, "harness_admin_token", "live-secret")
    monkeypatch.setattr(main_mod.settings, "app_env", "dev")
    monkeypatch.setattr(main_mod.settings, "kite_session_enc_key", Fernet.generate_key().decode("ascii"))
    monkeypatch.setattr(main_mod.settings, "live_trading_enabled", False)
    monkeypatch.setattr(main_mod.settings, "live_capital_cap_inr", 0.0)
    monkeypatch.setattr(main_mod.settings, "api_rate_limit_per_sec", 50)
    main_mod.rate_limiter.reset()
    headers = {"Authorization": "Bearer live-secret"}

    with TestClient(main_mod.app) as client:
        st = client.get("/api/v1/live/status")
        assert st.status_code == 200
        assert st.json()["data"]["live_trading_enabled"] is False
        assert st.json()["data"]["unlock"]["all_locks_open"] is False

        # Auth enforced
        assert client.post("/api/v1/live/arm", json={"proof_id": "x", "capital_cap_inr": 1000}).status_code == 401
        assert client.post("/api/v1/live/disarm").status_code == 401

        # Evaluate promotion for first baseline genome
        gid = client.get("/api/v1/harness/genomes").json()["data"][0]["genome_id"]
        eval_resp = client.post(
            f"/api/v1/harness/genomes/{gid}/evaluate-promotion",
            json={
                "backtest_run_id": str(uuid4()),
                "paper_run_ids": [str(uuid4())],
                "cpcv_median_sharpe_15x": 1.4,
                "cpcv_losing_paths": 0,
                "dsr": 0.97,
                "pbo": 0.12,
                "spa_p_value": 0.02,
                "wfe": 0.65,
                "shadow_data_sources": ["BROKER_EPHEMERAL"],
                "shadow_sessions": 21,
                "shadow_trades_count": 55,
                "shadow_distinct_regimes": 2,
                "shadow_hard_breaches": 0,
                "shadow_net_pnl_inr": 2500.0,
                "shadow_max_dd_pct": 0.015,
                "shadow_avg_slippage_bps": 2.8,
                "backtest_modeled_slippage_bps": 2.5,
            },
            headers=headers,
        )
        assert eval_resp.status_code == 200
        proof_data = eval_resp.json()["data"]
        assert proof_data["passed"] is True
        proof_id = proof_data["proof_id"]

        # Arm fails closed while LIVE_TRADING_ENABLED=False
        locked_arm = client.post(
            "/api/v1/live/arm",
            json={"proof_id": proof_id, "capital_cap_inr": 200000.0},
            headers=headers,
        )
        assert locked_arm.status_code == 403
        assert locked_arm.json()["error"]["code"] == "LIVE_EXECUTION_LOCKED"

        # Enable env locks -> arm succeeds and clamps cap strictly to min(req, env)
        monkeypatch.setattr(main_mod.settings, "live_trading_enabled", True)
        monkeypatch.setattr(main_mod.settings, "live_capital_cap_inr", 40000.0)
        armed = client.post(
            "/api/v1/live/arm",
            json={"proof_id": proof_id, "capital_cap_inr": 200000.0, "ttl_seconds": 3600},
            headers=headers,
        )
        assert armed.status_code == 200
        a_data = armed.json()["data"]
        assert a_data["unlock"]["all_locks_open"] is True
        assert a_data["unlock"]["effective_capital_cap_inr"] == "40000.00"
        assert LIVE_UNLOCK_REDIS_KEY in mem_redis

        # Disarm removes Redis lease immediately
        disarmed = client.post("/api/v1/live/disarm", headers=headers)
        assert disarmed.status_code == 200
        assert LIVE_UNLOCK_REDIS_KEY not in mem_redis
        assert disarmed.json()["data"]["unlock"]["all_locks_open"] is False
