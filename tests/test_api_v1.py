from datetime import datetime, timedelta, timezone

import pytest
from cryptography.fernet import Fernet
from fastapi.testclient import TestClient

from app import main as main_mod
from app.models import Candle, Tick


@pytest.fixture
def isolated_api_client(monkeypatch):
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
    monkeypatch.setattr(main_mod.postgres_store, "healthcheck", lambda: True)
    monkeypatch.setattr(main_mod.postgres_store, "save_candle", lambda c: True)
    monkeypatch.setattr(main_mod.settings, "harness_admin_token", "super-secret-token")
    monkeypatch.setattr(main_mod.settings, "app_env", "dev")
    monkeypatch.setattr(main_mod.settings, "allow_mock_auth", True)
    monkeypatch.setattr(main_mod.settings, "kite_session_enc_key", Fernet.generate_key().decode("ascii"))
    monkeypatch.setattr(main_mod.settings, "api_rate_limit_per_sec", 5)
    main_mod.rate_limiter.reset()

    with TestClient(main_mod.app) as client:
        yield client, mem_redis


def test_v1_health_envelope_and_request_id(isolated_api_client):
    client, _ = isolated_api_client
    resp = client.get("/api/v1/health", headers={"X-Request-ID": "req-custom-123"})
    assert resp.status_code == 200
    assert resp.headers["X-Request-ID"] == "req-custom-123"
    body = resp.json()
    assert body["success"] is True
    assert body["error"] is None
    assert body["meta"]["request_id"] == "req-custom-123"
    assert body["data"]["status"] == "ok"


def test_legacy_routes_emit_deprecation_headers(isolated_api_client):
    client, _ = isolated_api_client
    resp = client.get("/health")
    assert resp.status_code == 200
    assert resp.headers.get("Deprecation") == "true"
    assert "/api/v1/health" in resp.headers.get("Link", "")


def test_v1_ticks_bearer_auth_and_rate_limit(isolated_api_client, monkeypatch):
    client, _ = isolated_api_client
    payload = {
        "symbol": "tcs",
        "instrument_token": 2953217,
        "ltp": 3950.5,
        "volume": 500,
        "timestamp": datetime.now(timezone.utc).isoformat(),
    }

    # Missing Bearer header -> 401
    unauth = client.post("/api/v1/ticks", json=payload)
    assert unauth.status_code == 401
    assert unauth.json()["success"] is False
    assert unauth.json()["error"]["code"] == "AUTH_REQUIRED"

    # Wrong Bearer token -> 403
    wrong = client.post("/api/v1/ticks", json=payload, headers={"Authorization": "Bearer wrong"})
    assert wrong.status_code == 403
    assert wrong.json()["error"]["code"] == "INVALID_TOKEN"

    # Fail closed in prod even when admin token unset
    monkeypatch.setattr(main_mod.settings, "app_env", "prod")
    monkeypatch.setattr(main_mod.settings, "harness_admin_token", "")
    fail_closed = client.post("/api/v1/ticks", json=payload)
    assert fail_closed.status_code == 401

    # Restore valid token and test rate limit (limit=5)
    monkeypatch.setattr(main_mod.settings, "app_env", "dev")
    monkeypatch.setattr(main_mod.settings, "harness_admin_token", "super-secret-token")
    headers = {"Authorization": "Bearer super-secret-token"}
    for _ in range(5):
        ok = client.post("/api/v1/ticks", json=payload, headers=headers)
        assert ok.status_code == 202
        assert ok.json()["data"]["symbol"] == "TCS"

    throttled = client.post("/api/v1/ticks", json=payload, headers=headers)
    assert throttled.status_code == 429
    assert "Retry-After" in throttled.headers
    assert throttled.json()["error"]["code"] == "RATE_LIMITED"


def test_v1_candles_cursor_pagination_and_forming_filter(isolated_api_client):
    client, _ = isolated_api_client
    headers = {"Authorization": "Bearer super-secret-token"}
    base = datetime(2026, 12, 18, 9, 15, 0)  # naive IST = 03:45 UTC

    # Ingest 4 1m bars -> 3 closed, 1 forming
    for idx in range(4):
        client.post(
            "/api/v1/ticks",
            json={
                "symbol": "HDFCBANK",
                "instrument_token": 341249,
                "ltp": 1700.0 + idx,
                "volume": 100 + idx,
                "timestamp": (base + timedelta(minutes=idx)).isoformat(),
            },
            headers=headers,
        )

    page1 = client.get("/api/v1/candles/HDFCBANK?timeframe=1m&limit=2&include_forming=false")
    assert page1.status_code == 200
    b1 = page1.json()
    assert len(b1["data"]) == 2
    assert b1["meta"]["has_more"] is True
    assert b1["meta"]["next_cursor"] is not None

    page2 = client.get(
        f"/api/v1/candles/HDFCBANK?timeframe=1m&limit=2&include_forming=false&cursor={b1['meta']['next_cursor']}"
    )
    assert page2.status_code == 200
    b2 = page2.json()
    assert len(b2["data"]) == 1
    assert b2["meta"]["has_more"] is False
    assert b2["meta"]["next_cursor"] is None

    # Invalid cursor -> 400
    bad_cursor = client.get("/api/v1/candles/HDFCBANK?cursor=not-a-timestamp")
    assert bad_cursor.status_code == 400
    assert bad_cursor.json()["error"]["code"] == "INVALID_CURSOR"


def test_v1_candles_postgres_fallback(isolated_api_client, monkeypatch):
    client, _ = isolated_api_client
    ts = datetime(2025, 1, 2, 4, 0, 0, tzinfo=timezone.utc)
    fake_candle = Candle(
        symbol="AXISBANK",
        instrument_token=1510401,
        timeframe="5m",
        ts=ts,
        open=1100.0,
        high=1105.0,
        low=1098.0,
        close=1103.0,
        volume=1200,
        price_basis="ADJUSTED",
        is_closed=True,
    )
    monkeypatch.setattr(
        main_mod.harness_store,
        "query_candles",
        lambda **kwargs: ([fake_candle], None, False),
    )
    resp = client.get("/api/v1/candles/AXISBANK?timeframe=5m")
    assert resp.status_code == 200
    assert len(resp.json()["data"]) == 1
    assert resp.json()["data"][0]["symbol"] == "AXISBANK"


def test_v1_auth_callback_fails_closed_when_mock_disabled(isolated_api_client, monkeypatch):
    client, _ = isolated_api_client
    monkeypatch.setattr(main_mod.settings, "allow_mock_auth", False)
    monkeypatch.setattr(main_mod.settings, "kite_api_key", "")
    monkeypatch.setattr(main_mod.settings, "kite_api_secret", "")

    resp = client.get("/api/v1/auth/callback?request_token=abc")
    assert resp.status_code == 502
    assert resp.json()["success"] is False
    assert resp.json()["error"]["code"] == "KITE_AUTH_FAILED"
