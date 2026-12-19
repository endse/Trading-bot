#!/usr/bin/env python3
"""Project-scoped read-only MCP stdio server for Trading-Bot diagnostics.

Protocol: JSON-RPC 2.0 over newline-delimited stdin/stdout.
Logging goes strictly to stderr so stdout carries only valid JSON-RPC messages.
"""

from __future__ import annotations

import json
import re
import sys
from datetime import datetime, timezone
from decimal import Decimal
from typing import Any

PROTOCOL_VERSION = "2024-11-05"
SERVER_INFO = {"name": "tradingbot-diagnostics", "version": "0.1.0"}

_LEADING_COMMENTS_RE = re.compile(r"^(?:\s+|--[^\n]*\n|/\*.*?\*/)*", re.DOTALL)
_FORBIDDEN_SQL_RE = re.compile(
    r"\b(INSERT|UPDATE|DELETE|DROP|ALTER|TRUNCATE|CREATE|GRANT|REVOKE|COPY|CALL|DO|EXECUTE|MERGE|LOCK|VACUUM|ANALYZE)\b",
    re.IGNORECASE,
)
_REDACTED_REDIS_EXACT = frozenset({"kite:session:active"})
_REDACTED_REDIS_RE = re.compile(r"(secret|token|password|enc_key|private|api_key)", re.IGNORECASE)


def validate_readonly_sql(sql: str) -> str:
    """Validate that SQL is a single read-only SELECT, WITH, or EXPLAIN statement."""
    if not isinstance(sql, str):
        raise ValueError("SQL must be a string.")
    stripped = _LEADING_COMMENTS_RE.sub("", sql).strip()
    if not stripped:
        raise ValueError("SQL query must not be empty.")
    if stripped.endswith(";"):
        stripped = stripped[:-1].strip()
    if not stripped:
        raise ValueError("SQL query must not be empty.")
    if ";" in stripped:
        raise ValueError("Multiple SQL statements are not permitted.")
    first_word = stripped.split(None, 1)[0].upper()
    if first_word not in {"SELECT", "WITH", "EXPLAIN"}:
        raise ValueError(f"Only SELECT, WITH, or EXPLAIN statements are allowed (got {first_word}).")
    forbidden = _FORBIDDEN_SQL_RE.search(stripped)
    if forbidden:
        raise ValueError(f"Forbidden SQL keyword in read-only query: {forbidden.group(1).upper()}.")
    return stripped


def is_redacted_redis_key(key: str) -> bool:
    """Return True if a Redis key must never have its value read or returned."""
    low = key.strip().lower()
    if low in _REDACTED_REDIS_EXACT:
        return True
    return bool(_REDACTED_REDIS_RE.search(low))


def _json_default(obj: Any) -> Any:
    if isinstance(obj, datetime):
        return obj.isoformat()
    if isinstance(obj, Decimal):
        return str(obj)
    return str(obj)


def _get_settings() -> Any:
    from app.config import Settings

    return Settings.from_env()


def _tool_pg_schema_overview(_args: dict[str, Any]) -> dict[str, Any]:
    import psycopg

    settings = _get_settings()
    with psycopg.connect(settings.postgres_url, connect_timeout=3, autocommit=False) as conn:
        with conn.cursor() as cur:
            cur.execute("SET TRANSACTION READ ONLY")
            cur.execute("SET LOCAL statement_timeout = '3000ms'")
            cur.execute(
                """
                SELECT c.table_name,
                       COALESCE(s.n_live_tup, 0) AS est_rows
                FROM information_schema.tables c
                LEFT JOIN pg_stat_user_tables s
                  ON s.schemaname = c.table_schema AND s.relname = c.table_name
                WHERE c.table_schema = 'public' AND c.table_type = 'BASE TABLE'
                ORDER BY c.table_name
                """
            )
            table_rows = cur.fetchall()
            cur.execute(
                """
                SELECT table_name, column_name, data_type
                FROM information_schema.columns
                WHERE table_schema = 'public'
                ORDER BY table_name, ordinal_position
                """
            )
            col_map: dict[str, list[dict[str, str]]] = {}
            for tbl, col, dtype in cur.fetchall():
                col_map.setdefault(tbl, []).append({"name": col, "type": dtype})
        conn.rollback()

    tables = [
        {"table": name, "estimated_rows": int(est_rows), "columns": col_map.get(name, [])}
        for name, est_rows in table_rows
    ]
    return {"table_count": len(tables), "tables": tables}


def _tool_pg_readonly_query(args: dict[str, Any]) -> dict[str, Any]:
    import psycopg

    raw_sql = str(args.get("sql") or "")
    sql = validate_readonly_sql(raw_sql)
    limit_raw = args.get("limit", 50)
    limit = min(max(int(limit_raw), 1), 200)

    settings = _get_settings()
    with psycopg.connect(settings.postgres_url, connect_timeout=3, autocommit=False) as conn:
        with conn.cursor() as cur:
            cur.execute("SET TRANSACTION READ ONLY")
            cur.execute("SET LOCAL statement_timeout = '3000ms'")
            cur.execute(sql)
            columns = [desc.name for desc in (cur.description or ())]
            fetched = cur.fetchmany(limit + 1)
        conn.rollback()

    truncated = len(fetched) > limit
    rows = [dict(zip(columns, row, strict=False)) for row in fetched[:limit]]
    return {"columns": columns, "row_count": len(rows), "truncated": truncated, "rows": rows}


def _tool_redis_inspect(args: dict[str, Any]) -> dict[str, Any]:
    import redis

    settings = _get_settings()
    client = redis.Redis.from_url(settings.redis_url, decode_responses=True, socket_connect_timeout=2, socket_timeout=2)
    key = args.get("key")
    if isinstance(key, str) and key.strip():
        target = key.strip()
        exists = bool(client.exists(target))
        ttl = int(client.ttl(target)) if exists else -2
        if is_redacted_redis_key(target):
            return {"key": target, "redacted": True, "exists": exists, "ttl_seconds": ttl}
        if not exists:
            return {"key": target, "redacted": False, "exists": False, "ttl_seconds": -2, "type": "none", "value": None}
        key_type = str(client.type(target))
        value: Any = None
        if key_type == "string":
            raw = client.get(target)
            if raw is not None:
                try:
                    value = json.loads(raw)
                except Exception:
                    value = raw[:4000]
        elif key_type == "hash":
            raw_hash = client.hgetall(target)
            value = {k: ("<redacted>" if is_redacted_redis_key(k) else v) for k, v in raw_hash.items()}
        elif key_type == "zset":
            value = client.zrevrange(target, 0, 24, withscores=True)
        else:
            value = f"<{key_type}>"
        return {"key": target, "redacted": False, "exists": True, "ttl_seconds": ttl, "type": key_type, "value": value}

    pattern = str(args.get("pattern") or "*")
    limit = min(max(int(args.get("limit", 50)), 1), 100)
    keys: list[dict[str, Any]] = []
    cursor = 0
    while len(keys) < limit:
        cursor, batch = client.scan(cursor=cursor, match=pattern, count=min(limit, 50))
        for k in batch:
            if len(keys) >= limit:
                break
            keys.append(
                {
                    "key": k,
                    "redacted": is_redacted_redis_key(k),
                    "type": str(client.type(k)),
                    "ttl_seconds": int(client.ttl(k)),
                }
            )
        if cursor == 0:
            break
    return {"pattern": pattern, "count": len(keys), "keys": keys}


def _tool_nse_session_status(args: dict[str, Any]) -> dict[str, Any]:
    from app.risk.limits import HardRiskLimits
    from app.sim.session_fsm import SessionFSM
    from app.time_utils import ensure_utc

    at_iso = args.get("at_iso")
    when = ensure_utc(at_iso) if isinstance(at_iso, str) and at_iso.strip() else datetime.now(timezone.utc)
    fsm = SessionFSM()
    state = fsm.evaluate(when)
    return {
        "evaluated_at_utc": when.isoformat(),
        "session_state": state.to_redis_payload(),
        "hard_risk_limits": HardRiskLimits().summary(),
    }


def _tool_tradingbot_health(_args: dict[str, Any]) -> dict[str, Any]:
    import httpx
    import psycopg
    import redis

    settings = _get_settings()
    pg_ok = False
    pg_error: str | None = None
    try:
        with psycopg.connect(settings.postgres_url, connect_timeout=2) as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT 1")
                pg_ok = cur.fetchone() == (1,)
    except Exception as exc:
        pg_error = str(exc)

    redis_ok = False
    redis_error: str | None = None
    killswitch: dict[str, Any] = {"key": "harness:killswitch:global", "exists": False}
    live_unlock: dict[str, Any] = {"key": "harness:live:unlock", "redacted": True, "exists": False, "ttl_seconds": -2}
    kite_session: dict[str, Any] = {"key": "kite:session:active", "redacted": True, "exists": False, "ttl_seconds": -2}
    try:
        rc = redis.Redis.from_url(settings.redis_url, decode_responses=True, socket_connect_timeout=2, socket_timeout=2)
        redis_ok = bool(rc.ping())
        ks_raw = rc.get("harness:killswitch:global")
        if ks_raw is not None:
            killswitch = {"key": "harness:killswitch:global", "exists": True, "raw": ks_raw[:200]}
        lu_exists = bool(rc.exists("harness:live:unlock"))
        live_unlock["exists"] = lu_exists
        live_unlock["ttl_seconds"] = int(rc.ttl("harness:live:unlock")) if lu_exists else -2
        ks_exists = bool(rc.exists("kite:session:active"))
        kite_session["exists"] = ks_exists
        kite_session["ttl_seconds"] = int(rc.ttl("kite:session:active")) if ks_exists else -2
    except Exception as exc:
        redis_error = str(exc)

    api_health: dict[str, Any] = {"reachable": False}
    try:
        resp = httpx.get("http://127.0.0.1:8000/api/v1/health", timeout=1.0)
        api_health = {"reachable": True, "status_code": resp.status_code}
        if resp.status_code == 200:
            body = resp.json()
            if isinstance(body, dict) and isinstance(body.get("data"), dict):
                api_health["app_env"] = body["data"].get("app_env")
                api_health["status"] = body["data"].get("status")
    except Exception:
        pass

    return {
        "app_env": settings.app_env,
        "live_trading_enabled": bool(settings.live_trading_enabled),
        "postgres": {"ok": pg_ok, "error": pg_error},
        "redis": {"ok": redis_ok, "error": redis_error},
        "killswitch": killswitch,
        "live_unlock": live_unlock,
        "kite_session": kite_session,
        "api": api_health,
    }


TOOLS: list[dict[str, Any]] = [
    {
        "name": "pg_schema_overview",
        "description": "List all public PostgreSQL tables, estimated row counts, and column types (read-only).",
        "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
    },
    {
        "name": "pg_readonly_query",
        "description": "Execute a single read-only SELECT, WITH, or EXPLAIN SQL query against PostgreSQL (3s timeout, max 200 rows).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "sql": {"type": "string", "description": "Single SELECT, WITH, or EXPLAIN SQL statement."},
                "limit": {"type": "integer", "description": "Max rows to return (1-200, default 50)."},
            },
            "required": ["sql"],
            "additionalProperties": False,
        },
    },
    {
        "name": "redis_inspect",
        "description": "Inspect Redis keys via SCAN or fetch a single non-secret key. Hard-redacts kite:session:active and secret/token keys.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "pattern": {"type": "string", "description": "SCAN match pattern (default '*')."},
                "key": {"type": "string", "description": "Specific Redis key to inspect."},
                "limit": {"type": "integer", "description": "Max keys to scan (1-100, default 50)."},
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "nse_session_status",
        "description": "Evaluate NSE SessionFSM phase and return immutable HardRiskLimits summary.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "at_iso": {"type": "string", "description": "Optional ISO-8601 timestamp (defaults to now UTC)."},
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "tradingbot_health",
        "description": "Check Postgres, Redis, kill-switch, redacted live-unlock/Kite session presence, and local API /api/v1/health.",
        "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
    },
]

TOOL_HANDLERS = {
    "pg_schema_overview": _tool_pg_schema_overview,
    "pg_readonly_query": _tool_pg_readonly_query,
    "redis_inspect": _tool_redis_inspect,
    "nse_session_status": _tool_nse_session_status,
    "tradingbot_health": _tool_tradingbot_health,
}


def _respond(msg: dict[str, Any]) -> None:
    sys.stdout.write(json.dumps(msg, default=_json_default) + "\n")
    sys.stdout.flush()


def handle_message(msg: dict[str, Any]) -> dict[str, Any] | None:
    req_id = msg.get("id")
    method = str(msg.get("method") or "")
    params = msg.get("params") if isinstance(msg.get("params"), dict) else {}

    if method == "notifications/initialized":
        return None
    if method == "initialize":
        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "result": {
                "protocolVersion": PROTOCOL_VERSION,
                "capabilities": {"tools": {}},
                "serverInfo": SERVER_INFO,
            },
        }
    if method == "ping":
        return {"jsonrpc": "2.0", "id": req_id, "result": {}}
    if method == "tools/list":
        return {"jsonrpc": "2.0", "id": req_id, "result": {"tools": TOOLS}}
    if method == "tools/call":
        name = str(params.get("name") or "")
        arguments = params.get("arguments") if isinstance(params.get("arguments"), dict) else {}
        handler = TOOL_HANDLERS.get(name)
        if handler is None:
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {
                    "content": [{"type": "text", "text": json.dumps({"error": f"Unknown tool: {name}"})}],
                    "isError": True,
                },
            }
        try:
            output = handler(arguments)
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {
                    "content": [{"type": "text", "text": json.dumps(output, default=_json_default)}],
                    "isError": False,
                },
            }
        except Exception as exc:
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {
                    "content": [{"type": "text", "text": json.dumps({"error": str(exc)})}],
                    "isError": True,
                },
            }

    if req_id is not None:
        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "error": {"code": -32601, "message": f"Method not found: {method}"},
        }
    return None


def main() -> int:
    for raw_line in sys.stdin:
        line = raw_line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except json.JSONDecodeError as exc:
            sys.stderr.write(f"tradingbot-mcp: invalid JSON input: {exc}\n")
            continue
        if not isinstance(msg, dict):
            continue
        response = handle_message(msg)
        if response is not None:
            _respond(response)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
