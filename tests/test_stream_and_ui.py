from __future__ import annotations

import json
from datetime import datetime, timezone

import pytest
from fastapi.testclient import TestClient

from app import main as main_mod


@pytest.fixture
def stream_client(monkeypatch):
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

    monkeypatch.setattr(main_mod.redis_store, "_client", MemRedis())
    monkeypatch.setattr(main_mod.harness_store, "open", lambda: None)
    monkeypatch.setattr(main_mod.harness_store, "_pool", None)
    monkeypatch.setattr(main_mod.postgres_store, "healthcheck", lambda: True)
    monkeypatch.setattr(main_mod.postgres_store, "save_candle", lambda c: True)
    monkeypatch.setattr(main_mod.settings, "harness_admin_token", "operator-secret")
    monkeypatch.setattr(main_mod.settings, "app_env", "dev")
    monkeypatch.setattr(main_mod.settings, "api_rate_limit_per_sec", 50)
    main_mod.rate_limiter.reset()
    main_mod.market_data_service.reset_kill_switch()

    with TestClient(main_mod.app) as client:
        yield client, mem_redis


def test_kill_switch_lifecycle_and_bearer_auth(stream_client):
    client, mem_redis = stream_client

    # Default state: disarmed
    r_init = client.get("/api/v1/kill-switch")
    assert r_init.status_code == 200
    assert r_init.json()["data"]["active"] is False

    # Missing/wrong auth rejected on mutation
    assert client.post("/api/v1/kill-switch", json={"action": "ACTIVATE", "reason": "test"}).status_code == 401
    assert (
        client.post(
            "/api/v1/kill-switch",
            json={"action": "ACTIVATE", "reason": "test"},
            headers={"Authorization": "Bearer wrong"},
        ).status_code
        == 403
    )

    headers = {"Authorization": "Bearer operator-secret"}

    # Activate -> sets Redis harness:killswitch:global = "1"
    r_act = client.post(
        "/api/v1/kill-switch",
        json={"action": "ACTIVATE", "reason": "E2E emergency test"},
        headers=headers,
    )
    assert r_act.status_code == 200
    d_act = r_act.json()["data"]
    assert d_act["active"] is True
    assert d_act["reason"] == "E2E emergency test"
    assert mem_redis["harness:killswitch:global"][0] == "1"

    # GET reflects active state
    assert client.get("/api/v1/kill-switch").json()["data"]["active"] is True

    # Reset -> sets Redis harness:killswitch:global = "0"
    r_rst = client.post(
        "/api/v1/kill-switch",
        json={"action": "RESET", "reason": "Verified flat"},
        headers=headers,
    )
    assert r_rst.status_code == 200
    assert r_rst.json()["data"]["active"] is False
    assert mem_redis["harness:killswitch:global"][0] == "0"

    # Invalid action -> 422
    r_bad = client.post(
        "/api/v1/kill-switch",
        json={"action": "EXPLODE", "reason": "bad"},
        headers=headers,
    )
    assert r_bad.status_code == 422


def test_sse_stream_once_snapshot_and_headers(stream_client):
    client, _ = stream_client
    headers = {"Authorization": "Bearer operator-secret"}

    # Seed one tick first
    client.post(
        "/api/v1/ticks",
        json={
            "symbol": "RELIANCE",
            "instrument_token": 738561,
            "ltp": 2650.0,
            "volume": 1000,
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "bid": 2649.9,
            "ask": 2650.1,
        },
        headers=headers,
    )

    resp = client.get("/api/v1/stream?once=true", headers=headers)
    assert resp.status_code == 200
    assert resp.headers["content-type"].startswith("text/event-stream")
    assert resp.headers.get("cache-control") == "no-cache"
    assert resp.headers.get("x-accel-buffering") == "no"

    body = resp.text
    assert "event: snapshot" in body
    data_lines = [line[len("data: ") :] for line in body.splitlines() if line.startswith("data: ")]
    assert len(data_lines) >= 1
    snapshot = json.loads(data_lines[0])
    assert "states" in snapshot
    assert "kill_switch" in snapshot
    assert "ephemeral_ticks" in snapshot
    assert "RELIANCE" in snapshot["states"]


def test_ui_root_serves_index_when_dist_exists(stream_client, tmp_path, monkeypatch):
    client, _ = stream_client

    # Simulate built Vite output at temp dist dir
    dist_dir = tmp_path / "dist"
    assets_dir = dist_dir / "assets"
    assets_dir.mkdir(parents=True)
    index_file = dist_dir / "index.html"
    index_file.write_text("<!doctype html><html><body>Trading-Bot Cockpit</body></html>", encoding="utf-8")

    monkeypatch.setattr(main_mod, "FRONTEND_DIST_DIR", dist_dir)
    resp = client.get("/")
    assert resp.status_code == 200
    assert "Trading-Bot Cockpit" in resp.text

    # API & OpenAPI routes remain intact
    assert client.get("/api/v1/health").status_code == 200
    assert client.get("/openapi.json").status_code == 200
