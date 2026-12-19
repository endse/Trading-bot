from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
PRE_TOOL_GUARD = REPO_ROOT / ".agents" / "hooks" / "pre_tool_guard.py"
SESSION_START = REPO_ROOT / ".agents" / "hooks" / "session_start.py"
HOOKS_JSON = REPO_ROOT / ".agents" / "hooks.json"


def _run_hook(script: Path, payload: dict) -> dict:
    proc = subprocess.run(
        [sys.executable, str(script)],
        input=json.dumps(payload),
        capture_output=True,
        text=True,
        timeout=5,
        check=True,
    )
    assert proc.stderr == ""
    return json.loads(proc.stdout)


def test_hooks_json_schema_is_valid() -> None:
    data = json.loads(HOOKS_JSON.read_text(encoding="utf-8"))
    assert "tradingbot-safety-guard" in data
    assert "tradingbot-session-context" in data
    pre = data["tradingbot-safety-guard"]["PreToolUse"]
    matchers = {entry["matcher"] for entry in pre}
    assert "run_command" in matchers
    assert "write_file|edit_file" in matchers
    assert len(data["tradingbot-session-context"]["SessionStart"]) == 1


def test_pre_tool_guard_denies_push_to_main() -> None:
    res = _run_hook(
        PRE_TOOL_GUARD,
        {
            "toolCall": {"name": "run_command", "args": {"CommandLine": "git push origin main"}},
            "cwd": str(REPO_ROOT),
        },
    )
    assert res["decision"] == "deny"


def test_pre_tool_guard_allows_fetch_origin_main() -> None:
    res = _run_hook(
        PRE_TOOL_GUARD,
        {
            "toolCall": {"name": "run_command", "args": {"CommandLine": "git fetch --prune origin main"}},
            "cwd": str(REPO_ROOT),
        },
    )
    assert res["decision"] == "allow"


def test_pre_tool_guard_dotenv_staging() -> None:
    deny_res = _run_hook(
        PRE_TOOL_GUARD,
        {
            "toolCall": {"name": "run_command", "args": {"CommandLine": "git add .env"}},
            "cwd": str(REPO_ROOT),
        },
    )
    assert deny_res["decision"] == "deny"

    allow_res = _run_hook(
        PRE_TOOL_GUARD,
        {
            "toolCall": {"name": "run_command", "args": {"CommandLine": "git add .env.example"}},
            "cwd": str(REPO_ROOT),
        },
    )
    assert allow_res["decision"] == "allow"


def test_pre_tool_guard_live_trading_flag_command() -> None:
    deny_res = _run_hook(
        PRE_TOOL_GUARD,
        {
            "toolCall": {
                "name": "run_command",
                "args": {"CommandLine": "LIVE_TRADING_ENABLED=true uvicorn app.main:app"},
            },
            "cwd": str(REPO_ROOT),
        },
    )
    assert deny_res["decision"] == "deny"

    allow_res = _run_hook(
        PRE_TOOL_GUARD,
        {
            "toolCall": {
                "name": "run_command",
                "args": {"CommandLine": "LIVE_TRADING_ENABLED=true pytest tests/test_live_gate.py"},
            },
            "cwd": str(REPO_ROOT),
        },
    )
    assert allow_res["decision"] == "allow"


def test_pre_tool_guard_destructive_volume_and_sql() -> None:
    vol_res = _run_hook(
        PRE_TOOL_GUARD,
        {
            "toolCall": {"name": "run_command", "args": {"CommandLine": "docker compose down -v"}},
            "cwd": str(REPO_ROOT),
        },
    )
    assert vol_res["decision"] == "force_ask"

    sql_res = _run_hook(
        PRE_TOOL_GUARD,
        {
            "toolCall": {
                "name": "run_command",
                "args": {"CommandLine": 'psql -c "DROP TABLE instruments;"'},
            },
            "cwd": str(REPO_ROOT),
        },
    )
    assert sql_res["decision"] == "force_ask"


def test_pre_tool_guard_blocks_live_true_and_hardcoded_secret_writes() -> None:
    live_res = _run_hook(
        PRE_TOOL_GUARD,
        {
            "toolCall": {
                "name": "write_file",
                "args": {
                    "Path": str(REPO_ROOT / "app" / "config.py"),
                    "Content": "LIVE_TRADING_ENABLED=true\n",
                },
            },
            "cwd": str(REPO_ROOT),
        },
    )
    assert live_res["decision"] == "deny"

    secret_res = _run_hook(
        PRE_TOOL_GUARD,
        {
            "toolCall": {
                "name": "edit_file",
                "args": {
                    "Path": str(REPO_ROOT / "app" / "kite_auth.py"),
                    "Replacement": 'KITE_API_SECRET = "abcd1234efgh5678"',
                },
            },
            "cwd": str(REPO_ROOT),
        },
    )
    assert secret_res["decision"] == "deny"


def test_pre_tool_guard_prompts_on_critical_safety_modules() -> None:
    for rel in (
        "app/execution/broker_kite.py",
        "app/risk/limits.py",
        "app/risk/governor.py",
        "app/risk/kill_switch.py",
    ):
        res = _run_hook(
            PRE_TOOL_GUARD,
            {
                "toolCall": {
                    "name": "edit_file",
                    "args": {
                        "Path": str(REPO_ROOT / rel),
                        "Replacement": "# comment update",
                    },
                },
                "cwd": str(REPO_ROOT),
            },
        )
        assert res["decision"] == "force_ask", rel


def test_pre_tool_guard_allows_normal_file_edit() -> None:
    res = _run_hook(
        PRE_TOOL_GUARD,
        {
            "toolCall": {
                "name": "write_file",
                "args": {
                    "Path": str(REPO_ROOT / "app" / "api" / "v1.py"),
                    "Content": "# clean update\n",
                },
            },
            "cwd": str(REPO_ROOT),
        },
    )
    assert res["decision"] == "allow"


def test_session_start_emits_valid_inject_steps() -> None:
    res = _run_hook(
        SESSION_START,
        {"cwd": str(REPO_ROOT), "workspacePaths": [str(REPO_ROOT)]},
    )
    steps = res["injectSteps"]
    assert isinstance(steps, list) and len(steps) == 1
    msg = steps[0]["systemMessage"]["systemMessage"]
    assert "[Trading-Bot Env]" in msg
    assert "branch=" in msg
    assert "postgres=" in msg
    assert "redis=" in msg
    assert "venv=" in msg
