from __future__ import annotations

import importlib.util
import json
import subprocess
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
PLUGIN_DIR = REPO_ROOT / ".agents" / "plugins" / "tradingbot-mcp"
LAUNCHER = PLUGIN_DIR / "launcher.py"
SERVER = PLUGIN_DIR / "server.py"


def _load_server_module():
    spec = importlib.util.spec_from_file_location("tradingbot_mcp_server", SERVER)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_validate_readonly_sql() -> None:
    srv = _load_server_module()
    assert srv.validate_readonly_sql("SELECT 1;") == "SELECT 1"
    assert srv.validate_readonly_sql("/* note */ WITH x AS (SELECT 1) SELECT * FROM x") .startswith("WITH")
    assert srv.validate_readonly_sql("-- c\nEXPLAIN SELECT 1").startswith("EXPLAIN")

    for bad in (
        "",
        "INSERT INTO instruments VALUES (1)",
        "DELETE FROM instruments",
        "UPDATE instruments SET symbol='X'",
        "DROP TABLE instruments",
        "TRUNCATE TABLE instruments",
        "SELECT 1; DROP TABLE instruments",
        "SELECT * FROM instruments; SELECT 2",
    ):
        with pytest.raises(ValueError):
            srv.validate_readonly_sql(bad)


def test_is_redacted_redis_key() -> None:
    srv = _load_server_module()
    for secret_key in (
        "kite:session:active",
        "auth:token:user",
        "kite:api_secret",
        "app:password",
        "session:enc_key",
        "broker:api_key",
    ):
        assert srv.is_redacted_redis_key(secret_key) is True, secret_key
    for safe_key in ("market:RELIANCE", "harness:killswitch:global", "session:nse:state"):
        assert srv.is_redacted_redis_key(safe_key) is False, safe_key


def test_plugin_manifests_exist_and_parse() -> None:
    plugin = json.loads((PLUGIN_DIR / "plugin.json").read_text(encoding="utf-8"))
    mcp_cfg = json.loads((PLUGIN_DIR / "mcp_config.json").read_text(encoding="utf-8"))
    assert plugin["name"] == "tradingbot-mcp"
    assert "tradingbot-diagnostics" in mcp_cfg["mcpServers"]


def test_mcp_stdio_roundtrip_via_launcher() -> None:
    requests = [
        {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}},
        {"jsonrpc": "2.0", "method": "notifications/initialized"},
        {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
        {
            "jsonrpc": "2.0",
            "id": 3,
            "method": "tools/call",
            "params": {"name": "nse_session_status", "arguments": {"at_iso": "2026-10-15T05:00:00Z"}},
        },
        {
            "jsonrpc": "2.0",
            "id": 4,
            "method": "tools/call",
            "params": {"name": "pg_readonly_query", "arguments": {"sql": "DROP TABLE instruments"}},
        },
        {
            "jsonrpc": "2.0",
            "id": 5,
            "method": "tools/call",
            "params": {"name": "pg_schema_overview", "arguments": {}},
        },
        {
            "jsonrpc": "2.0",
            "id": 6,
            "method": "tools/call",
            "params": {"name": "pg_readonly_query", "arguments": {"sql": "SELECT 1 AS ok"}},
        },
        {
            "jsonrpc": "2.0",
            "id": 7,
            "method": "tools/call",
            "params": {"name": "redis_inspect", "arguments": {"key": "kite:session:active"}},
        },
        {
            "jsonrpc": "2.0",
            "id": 8,
            "method": "tools/call",
            "params": {"name": "tradingbot_health", "arguments": {}},
        },
    ]
    payload = "\n".join(json.dumps(r) for r in requests) + "\n"
    proc = subprocess.run(
        [sys.executable, str(LAUNCHER)],
        input=payload,
        capture_output=True,
        text=True,
        timeout=15,
        check=True,
    )
    responses = [json.loads(line) for line in proc.stdout.splitlines() if line.strip()]
    by_id = {r["id"]: r for r in responses}

    assert by_id[1]["result"]["serverInfo"]["name"] == "tradingbot-diagnostics"
    tool_names = {t["name"] for t in by_id[2]["result"]["tools"]}
    assert tool_names == {
        "pg_schema_overview",
        "pg_readonly_query",
        "redis_inspect",
        "nse_session_status",
        "tradingbot_health",
    }

    session_data = json.loads(by_id[3]["result"]["content"][0]["text"])
    assert session_data["session_state"]["phase"] == "CONTINUOUS_ACTIVE"
    assert "hard_risk_limits" in session_data

    assert by_id[4]["result"]["isError"] is True
    assert "Forbidden" in by_id[4]["result"]["content"][0]["text"] or "Only SELECT" in by_id[4]["result"]["content"][0]["text"]

    assert by_id[5]["result"]["isError"] is False
    schema_data = json.loads(by_id[5]["result"]["content"][0]["text"])
    assert schema_data["table_count"] >= 0

    assert by_id[6]["result"]["isError"] is False
    query_data = json.loads(by_id[6]["result"]["content"][0]["text"])
    assert query_data["rows"] == [{"ok": 1}]

    assert by_id[7]["result"]["isError"] is False
    redis_data = json.loads(by_id[7]["result"]["content"][0]["text"])
    assert redis_data["redacted"] is True
    assert "value" not in redis_data

    assert by_id[8]["result"]["isError"] is False
    health_data = json.loads(by_id[8]["result"]["content"][0]["text"])
    assert health_data["postgres"]["ok"] is True
    assert health_data["redis"]["ok"] is True
    assert health_data["kite_session"]["redacted"] is True
