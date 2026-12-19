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

        def ttl(self, k):
            row = mem_redis.get(k)
            if not row or row[1] is None:
                return -2
            return int(row[1]) if int(row[1]) > 0 else -1

    monkeypatch.setattr(main_mod.redis_store, "_client", MemRedis())
    monkeypatch.setattr(main_mod.harness_store, "open", lambda: None)
    monkeypatch.setattr(main_mod.harness_store, "_pool", None)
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


@pytest.mark.parametrize(
    "bad_payload",
    [
        {"symbol": "", "instrument_token": 1, "ltp": 100.0, "volume": 10, "timestamp": "2026-12-18T09:15:00"},
        {"symbol": "   ", "instrument_token": 1, "ltp": 100.0, "volume": 10, "timestamp": "2026-12-18T09:15:00"},
        {"symbol": "RELIANCE", "instrument_token": -5, "ltp": 100.0, "volume": 10, "timestamp": "2026-12-18T09:15:00"},
        {"symbol": "RELIANCE", "instrument_token": 1, "ltp": 0.0, "volume": 10, "timestamp": "2026-12-18T09:15:00"},
        {"symbol": "RELIANCE", "instrument_token": 1, "ltp": -10.0, "volume": 10, "timestamp": "2026-12-18T09:15:00"},
        {"symbol": "RELIANCE", "instrument_token": 1, "ltp": 100.0, "volume": -50, "timestamp": "2026-12-18T09:15:00"},
        {"symbol": "RELIANCE", "instrument_token": 1, "ltp": 100.0, "volume": 10, "bid": -1.0, "timestamp": "2026-12-18T09:15:00"},
        {"symbol": "RELIANCE", "instrument_token": 1, "ltp": 100.0, "volume": 10, "ask": -1.0, "timestamp": "2026-12-18T09:15:00"},
        {"symbol": "RELIANCE", "instrument_token": 1, "ltp": 100.0, "volume": 10, "bid": 105.0, "ask": 100.0, "timestamp": "2026-12-18T09:15:00"},
    ],
)
def test_v1_ticks_rejects_invalid_market_inputs(isolated_api_client, bad_payload):
    client, _ = isolated_api_client
    main_mod.settings.api_rate_limit_per_sec = 50
    headers = {"Authorization": "Bearer super-secret-token"}
    resp = client.post("/api/v1/ticks", json=bad_payload, headers=headers)
    assert resp.status_code == 422
    body = resp.json()
    assert body["success"] is False
    assert body["error"]["code"] == "VALIDATION_ERROR"


def test_v1_router_404_405_and_inverted_candle_range(isolated_api_client):
    client, _ = isolated_api_client

    r404 = client.get("/api/v1/does-not-exist")
    assert r404.status_code == 404
    b404 = r404.json()
    assert b404["success"] is False
    assert b404["error"]["code"] == "HTTP_404"
    assert "request_id" in b404["meta"]

    r405 = client.delete("/api/v1/health")
    assert r405.status_code == 405
    b405 = r405.json()
    assert b405["success"] is False
    assert b405["error"]["code"] == "HTTP_405"

    bad_range = client.get(
        "/api/v1/candles/RELIANCE?timeframe=1m&start=2026-12-19T00:00:00Z&end=2026-12-18T00:00:00Z"
    )
    assert bad_range.status_code == 400
    assert bad_range.json()["error"]["code"] == "INVALID_TIME_RANGE"


def test_legacy_error_responses_preserve_deprecation_headers(isolated_api_client, monkeypatch):
    client, _ = isolated_api_client

    not_found = client.get("/market/UNKNOWNXYZ")
    assert not_found.status_code == 404
    assert not_found.headers.get("Deprecation") == "true"
    assert "/api/v1/markets/UNKNOWNXYZ" in not_found.headers.get("Link", "")

    monkeypatch.setattr(main_mod.settings, "allow_mock_auth", False)
    monkeypatch.setattr(main_mod.settings, "kite_api_key", "")
    cb_err = client.get("/auth/callback?request_token=abc")
    assert cb_err.status_code == 502
    assert cb_err.headers.get("Deprecation") == "true"
    assert "/api/v1/auth/callback" in cb_err.headers.get("Link", "")


def test_kite_oauth_login_url_matches_sdk_and_browser_callback_flow(isolated_api_client, monkeypatch):
    """Regression guard for Kite Connect v3 login URL & browser callback redirect handling."""
    from kiteconnect import KiteConnect

    from app.kite_auth import KiteAuthClient

    client, _ = isolated_api_client
    api_key = "test_kite_key"
    monkeypatch.setattr(main_mod.settings, "kite_api_key", api_key)
    monkeypatch.setattr(main_mod.settings, "kite_api_secret", "test_secret")
    monkeypatch.setattr(main_mod.settings, "kite_redirect_url", "http://127.0.0.1:8000/auth/callback")
    monkeypatch.setattr(main_mod.settings, "allow_mock_auth", True)
    main_mod.app.state.kite_session = None

    # 1. Login URL must match official KiteConnect SDK verbatim (no stray redirect_uri param)
    expected_url = KiteConnect(api_key=api_key).login_url()
    assert KiteAuthClient(api_key, "test_secret", "http://127.0.0.1:8000/auth/callback").login_url() == expected_url
    login_resp = client.get("/api/v1/auth/login", follow_redirects=False)
    assert login_resp.status_code == 307
    assert login_resp.headers["location"] == expected_url

    html_headers = {"Accept": "text/html,application/xhtml+xml"}

    # 2. Missing request_token: browser gets clean 303 redirect; API gets 422 JSON
    miss_html = client.get("/auth/callback?status=error", headers=html_headers, follow_redirects=False)
    assert miss_html.status_code == 303
    assert miss_html.headers["location"] == "/?kite_auth=error&reason=missing_request_token"

    miss_api = client.get("/api/v1/auth/callback")
    assert miss_api.status_code == 422
    assert miss_api.json()["error"]["code"] == "MISSING_REQUEST_TOKEN"

    # 3. Failed exchange: browser gets clean 303 redirect; API gets 502 JSON
    monkeypatch.setattr(main_mod.settings, "allow_mock_auth", False)
    monkeypatch.setattr(main_mod.settings, "kite_api_key", "")
    fail_html = client.get("/auth/callback?request_token=expired_tok", headers=html_headers, follow_redirects=False)
    assert fail_html.status_code == 303
    assert fail_html.headers["location"] == "/?kite_auth=error&reason=exchange_failed"

    # 4. Success: browser gets 303 redirect to cockpit (no tokens leaked in URL)
    monkeypatch.setattr(main_mod.settings, "allow_mock_auth", True)
    ok_html = client.get("/auth/callback?request_token=abc123", headers=html_headers, follow_redirects=False)
    assert ok_html.status_code == 303
    assert ok_html.headers["location"] == "/?kite_auth=connected&user_id=DEMO_USER"
    assert "access_token" not in ok_html.headers["location"]
    assert "request_token" not in ok_html.headers["location"]

    # 5. /api/v1/health exposes secret-free kite_session status
    health = client.get("/api/v1/health")
    assert health.status_code == 200
    h_data = health.json()["data"]
    assert h_data["kite_session"] == {"connected": True, "user_id": "DEMO_USER", "mode": "mock"}
    assert "access_token" not in str(h_data)
    assert "request_token" not in str(h_data)
    assert "demo_access_token" not in str(h_data)


def test_kite_session_persists_across_server_restart_and_auth_status(isolated_api_client):
    """Persisted Redis Kite session auto-hydrates on lifespan restart and is reused on browser login."""
    import json

    client, mem_redis = isolated_api_client
    html_headers = {"Accept": "text/html,application/xhtml+xml"}

    # Login via callback and confirm encrypted session is written to Redis
    cb = client.get("/api/v1/auth/callback?request_token=persist_tok")
    assert cb.status_code == 200
    assert cb.json()["data"]["session_persisted"] is True
    assert "kite:session:active" in mem_redis

    # Simulate process restart: wipe in-memory app.state and re-run FastAPI lifespan
    main_mod.app.state.kite_session = None
    with TestClient(main_mod.app) as restarted_client:
        assert isinstance(main_mod.app.state.kite_session, dict)
        assert main_mod.app.state.kite_session["user_id"] == "DEMO_USER"
        assert main_mod.app.state.kite_session["session_persisted"] is True

        status_resp = restarted_client.get("/api/v1/auth/status")
        assert status_resp.status_code == 200
        status_body = status_resp.json()
        assert status_body["success"] is True
        details = status_body["data"]
        assert details["connected"] is True
        assert details["user_id"] == "DEMO_USER"
        assert details["mode"] == "mock"
        assert details["persisted"] is True
        assert isinstance(details["ttl_seconds"], int) and details["ttl_seconds"] > 0
        assert isinstance(details["login_ts"], str) and len(details["login_ts"]) > 0
        assert "access_token" not in str(details)
        assert "request_token" not in str(details)
        assert "demo_access_token" not in str(details)

        health = restarted_client.get("/api/v1/health")
        assert health.status_code == 200
        assert health.json()["data"]["kite_session"] == {
            "connected": True,
            "user_id": "DEMO_USER",
            "mode": "mock",
        }

        sse = restarted_client.get("/api/v1/stream?once=true")
        assert sse.status_code == 200
        data_lines = [line[len("data: ") :] for line in sse.text.splitlines() if line.startswith("data: ")]
        assert len(data_lines) >= 1
        snap = json.loads(data_lines[0])
        assert snap["kite_session"] == {"connected": True, "user_id": "DEMO_USER", "mode": "mock"}

        # Browser login reuses active session instead of bouncing to Zerodha
        reused_v1 = restarted_client.get("/api/v1/auth/login", headers=html_headers, follow_redirects=False)
        assert reused_v1.status_code == 303
        assert reused_v1.headers["location"] == "/?kite_auth=connected&user_id=DEMO_USER&reused=1"

        reused_legacy = restarted_client.get("/auth/login", headers=html_headers, follow_redirects=False)
        assert reused_legacy.status_code == 303
        assert reused_legacy.headers["location"] == "/?kite_auth=connected&user_id=DEMO_USER&reused=1"

        # Explicit ?force=true still triggers Zerodha OAuth redirect
        forced = restarted_client.get("/api/v1/auth/login?force=true", headers=html_headers, follow_redirects=False)
        assert forced.status_code == 307
        assert "kite.zerodha.com/connect/login" in forced.headers["location"]


def test_kite_session_expiry_and_rotated_key_fail_closed(isolated_api_client):
    """Expired Redis sessions clear stale memory state and rotated Fernet keys fail closed cleanly."""
    from app.kite_auth import encrypt_session

    client, mem_redis = isolated_api_client

    cb = client.get("/api/v1/auth/callback?request_token=exp_tok")
    assert cb.status_code == 200
    assert main_mod.app.state.kite_session is not None

    # Simulate Redis TTL expiry (e.g. after daily 05:55 IST flush)
    mem_redis.pop("kite:session:active", None)
    status_resp = client.get("/api/v1/auth/status")
    assert status_resp.status_code == 200
    assert status_resp.json()["data"]["connected"] is False
    assert status_resp.json()["data"]["persisted"] is False
    assert main_mod.app.state.kite_session is None

    health_resp = client.get("/api/v1/health")
    assert health_resp.status_code == 200
    assert health_resp.json()["data"]["kite_session"] == {
        "connected": False,
        "user_id": None,
        "mode": None,
    }

    # Simulate ciphertext sealed with a rotated/mismatched Fernet key
    other_key = Fernet.generate_key().decode("ascii")
    sealed = encrypt_session({"access_token": "tok", "user_id": "OTHER", "mode": "live"}, other_key)
    mem_redis["kite:session:active"] = (sealed, 3600)

    with TestClient(main_mod.app) as restarted_client:
        assert main_mod.app.state.kite_session is None
        after_rotate = restarted_client.get("/api/v1/auth/status")
        assert after_rotate.status_code == 200
        assert after_rotate.json()["data"]["connected"] is False


def test_settings_detects_ephemeral_vs_explicit_enc_key(monkeypatch):
    from app.config import Settings

    monkeypatch.delenv("KITE_SESSION_ENC_KEY", raising=False)
    ephemeral_settings = Settings(_env_file=None)
    assert ephemeral_settings.kite_session_enc_key_is_ephemeral is True

    explicit_settings = Settings(_env_file=None, kite_session_enc_key=Fernet.generate_key().decode("ascii"))
    assert explicit_settings.kite_session_enc_key_is_ephemeral is False

