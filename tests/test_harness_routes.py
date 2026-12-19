from __future__ import annotations

import pytest
from cryptography.fernet import Fernet
from fastapi.testclient import TestClient

from app import main as main_mod


@pytest.fixture
def harness_client(monkeypatch):
    mem_redis = {}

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
    monkeypatch.setattr(main_mod.settings, "harness_admin_token", "harness-secret")
    monkeypatch.setattr(main_mod.settings, "app_env", "dev")
    monkeypatch.setattr(main_mod.settings, "kite_session_enc_key", Fernet.generate_key().decode("ascii"))
    monkeypatch.setattr(main_mod.settings, "api_rate_limit_per_sec", 50)
    main_mod.rate_limiter.reset()
    main_mod.kill_switch_controller.reset("test init", triggered_by="test")
    main_mod.market_data_service.reset_kill_switch("test init", source="test")

    with TestClient(main_mod.app) as client:
        yield client, mem_redis


def test_harness_routes_auth_live_lock_and_deterministic_run(harness_client):
    client, _ = harness_client
    headers = {"Authorization": "Bearer harness-secret"}

    # Bearer auth enforced on mutations
    assert client.post("/api/v1/harness/runs", json={"mode": "BACKTEST"}).status_code == 401
    assert client.post("/api/v1/harness/runs", json={"mode": "BACKTEST"}, headers={"Authorization": "Bearer bad"}).status_code == 403
    assert client.post("/api/v1/risk/kill-switch", json={"action": "ACTIVATE", "reason": "test"}).status_code == 401

    # Mode 4 LIVE strictly rejected with 403 LIVE_EXECUTION_LOCKED
    live_resp = client.post("/api/v1/harness/runs", json={"mode": "LIVE"}, headers=headers)
    assert live_resp.status_code == 403
    assert live_resp.json()["error"]["code"] == "LIVE_EXECUTION_LOCKED"

    # Genomes list exposes all 5 MVP baselines
    g_resp = client.get("/api/v1/harness/genomes")
    assert g_resp.status_code == 200
    genomes = g_resp.json()["data"]
    assert len(genomes) == 5
    vwap_id = next(g["genome_id"] for g in genomes if g["primary_family"] == "vwap_reversion")
    assert client.get(f"/api/v1/harness/genomes/{vwap_id}").status_code == 200
    assert client.get("/api/v1/harness/genomes/missing").status_code == 404

    # Synthetic backtest runs deterministically and populates run + portfolio endpoints
    r1 = client.post(
        "/api/v1/harness/runs",
        json={"mode": "BACKTEST", "data_source": "SYNTHETIC", "genome_id": vwap_id, "bars": 35, "seed": 7},
        headers=headers,
    )
    assert r1.status_code == 200
    d1 = r1.json()["data"]
    assert d1["status"] == "COMPLETED"
    run_id = d1["run_id"]
    bot_id = d1["bot_id"]

    r2 = client.post(
        "/api/v1/harness/runs",
        json={"mode": "BACKTEST", "data_source": "SYNTHETIC", "genome_id": vwap_id, "bars": 35, "seed": 7},
        headers=headers,
    )
    assert r2.status_code == 200
    assert r2.json()["data"]["final_equity"] == d1["final_equity"]
    assert r2.json()["data"]["trades_count"] == d1["trades_count"]

    assert client.get(f"/api/v1/harness/runs/{run_id}").status_code == 200
    assert client.get("/api/v1/harness/runs").status_code == 200
    port = client.get(f"/api/v1/harness/portfolios/{run_id}/{bot_id}")
    assert port.status_code == 200
    assert port.json()["data"]["run_id"] == run_id

    stop_ok = client.post(f"/api/v1/harness/runs/{run_id}/stop", headers=headers)
    assert stop_ok.status_code == 200
    assert stop_ok.json()["data"]["status"] == "STOPPED"
    assert client.post("/api/v1/harness/runs/does-not-exist/stop", headers=headers).status_code == 404


def test_risk_routes_status_events_and_kill_switch_sync(harness_client):
    client, mem_redis = harness_client
    headers = {"Authorization": "Bearer harness-secret"}

    st = client.get("/api/v1/risk/status")
    assert st.status_code == 200
    body = st.json()["data"]
    assert "session" in body and "phase" in body["session"]
    assert body["kill_switch"]["active"] is False
    assert body["hard_limits"]["min_cash_reserve_inr"] == "500.00"

    act = client.post("/api/v1/risk/kill-switch", json={"action": "ACTIVATE", "reason": "Drill"}, headers=headers)
    assert act.status_code == 200
    assert act.json()["data"]["active"] is True
    assert mem_redis["harness:killswitch:global"][0] == "1"
    # Synced with /api/v1/kill-switch
    assert client.get("/api/v1/kill-switch").json()["data"]["active"] is True

    rst = client.post("/api/v1/risk/kill-switch", json={"action": "RESET", "reason": "Clear"}, headers=headers)
    assert rst.status_code == 200
    assert rst.json()["data"]["active"] is False
    assert mem_redis["harness:killswitch:global"][0] == "0"
    assert client.get("/api/v1/kill-switch").json()["data"]["active"] is False

    ev = client.get("/api/v1/risk/events?limit=20")
    assert ev.status_code == 200
    assert isinstance(ev.json()["data"], list)
