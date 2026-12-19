#!/usr/bin/env python3
"""Antigravity PreToolUse safety guard for Trading-bot.

Enforces repository safety policies using pure Python stdlib and strict
camelCase protojson input/output per agy-customizations/docs/hooks.md.
"""

from __future__ import annotations

import json
import re
import subprocess
import sys
from pathlib import Path
from typing import Any

PROTECTED_FILE_SUFFIXES = (
    "app/execution/broker_kite.py",
    "app/risk/limits.py",
    "app/risk/governor.py",
    "app/risk/kill_switch.py",
)

SECRET_CHECK_SKIP_SUBSTRINGS = (
    "/tests/",
    "/.env.example",
    "/docs/",
    "/.agents/skills/",
    "/.agents/hooks/",
)

_LIVE_TRUE_RE = re.compile(r"\blive_trading_enabled\s*[:=]\s*['\"]?true\b", re.IGNORECASE)
_KITE_SECRET_RE = re.compile(
    r"\b(?:KITE_API_SECRET|kite_api_secret)\s*[:=]\s*['\"]?([A-Za-z0-9_\-]{8,})",
)
_PLACEHOLDER_SECRET_WORDS = ("example", "placeholder", "changeme", "your_", "dummy", "test_", "fake_")
_GIT_PUSH_MAIN_RE = re.compile(
    r"\bgit\s+push\b[^\r\n;|&]*\s(?:origin\s+)?(?:HEAD:)?(?::?refs/heads/main|:?main)(?:\s|$)",
    re.IGNORECASE,
)
_GIT_PUSH_RE = re.compile(r"\bgit\s+push\b", re.IGNORECASE)
_GIT_COMMIT_RE = re.compile(r"\bgit\s+commit\b", re.IGNORECASE)
_GIT_ADD_DOTENV_RE = re.compile(
    r"\bgit\s+add\b[^\r\n;|&]*(?:^|[\s'\"/\\])\.env(?=$|[\s'\"])",
    re.IGNORECASE,
)
_DESTRUCTIVE_VOLUME_RE = re.compile(
    r"\bdocker(?:\s+compose|-compose)\s+down\b[^\r\n;|&]*(?:--volumes|-v)\b|\bdocker\s+volume\s+rm\b",
    re.IGNORECASE,
)
_DESTRUCTIVE_SQL_RE = re.compile(r"\b(?:DROP\s+TABLE|TRUNCATE\s+TABLE)\b", re.IGNORECASE)
_PYTEST_RE = re.compile(r"\bpytest\b", re.IGNORECASE)


def _emit(decision: str, reason: str | None = None) -> None:
    payload: dict[str, str] = {"decision": decision}
    if reason:
        payload["reason"] = reason
    sys.stdout.write(json.dumps(payload))
    sys.stdout.flush()


def _current_git_branch(cwd: str | None) -> str:
    if not cwd:
        return ""
    try:
        proc = subprocess.run(
            ["git", "rev-parse", "--abbrev-ref", "HEAD"],
            cwd=cwd,
            capture_output=True,
            text=True,
            timeout=2,
            check=False,
        )
        if proc.returncode == 0:
            return proc.stdout.strip()
    except Exception:
        return ""
    return ""


def _evaluate_command(command: str, cwd: str | None) -> tuple[str, str | None]:
    if not command:
        return ("allow", None)

    is_pytest = bool(_PYTEST_RE.search(command))

    if _GIT_ADD_DOTENV_RE.search(command):
        return ("deny", "Blocked staging .env — never commit local secrets (AGENTS.md §2).")

    if _GIT_PUSH_MAIN_RE.search(command):
        return ("deny", "Blocked pushing directly to main — push to a working branch instead (AGENTS.md §3).")

    has_commit = bool(_GIT_COMMIT_RE.search(command))
    has_push = bool(_GIT_PUSH_RE.search(command))
    if has_commit or has_push:
        branch = _current_git_branch(cwd)
        if branch == "main":
            action = "committing" if has_commit else "pushing"
            return ("deny", f"Blocked {action} while checked out on main (AGENTS.md §1/§3).")

    if not is_pytest and _LIVE_TRUE_RE.search(command):
        return ("deny", "Blocked setting LIVE_TRADING_ENABLED=true outside isolated pytest runs.")

    if _DESTRUCTIVE_VOLUME_RE.search(command):
        return ("force_ask", "Destructive Docker volume removal detected — confirm before wiping Postgres/Redis data.")

    if not is_pytest and _DESTRUCTIVE_SQL_RE.search(command):
        return ("force_ask", "Destructive SQL (DROP/TRUNCATE TABLE) detected — confirm before executing.")

    return ("allow", None)


def _normalize_path(raw_path: str) -> str:
    return raw_path.replace("\\", "/").lower()


def _extract_written_text(args: dict[str, Any]) -> str:
    parts: list[str] = []
    for key in ("Content", "Replacement"):
        val = args.get(key)
        if isinstance(val, str):
            parts.append(val)
    edits = args.get("Edits")
    if isinstance(edits, list):
        for edit in edits:
            if isinstance(edit, dict) and isinstance(edit.get("Replacement"), str):
                parts.append(edit["Replacement"])
    return "\n".join(parts)


def _looks_like_real_secret(value: str) -> bool:
    low = value.lower()
    if any(word in low for word in _PLACEHOLDER_SECRET_WORDS):
        return False
    if low in {"os", "env", "settings", "none", "true", "false"}:
        return False
    return True


def _evaluate_file_write(args: dict[str, Any]) -> tuple[str, str | None]:
    raw_path = str(args.get("Path") or "")
    norm_path = _normalize_path(raw_path)
    text = _extract_written_text(args)

    skip_content_checks = any(sub in norm_path for sub in SECRET_CHECK_SKIP_SUBSTRINGS)
    is_dotenv_file = Path(norm_path).name == ".env" or Path(norm_path).name.startswith(".env.")

    if not skip_content_checks:
        if _LIVE_TRUE_RE.search(text):
            return ("deny", "Blocked writing LIVE_TRADING_ENABLED=true into config/code (must remain false by default).")
        if not is_dotenv_file:
            for match in _KITE_SECRET_RE.finditer(text):
                if _looks_like_real_secret(match.group(1)):
                    return ("deny", "Blocked writing a hardcoded KITE_API_SECRET literal into a tracked file.")

    for suffix in PROTECTED_FILE_SUFFIXES:
        if norm_path.endswith(suffix):
            return (
                "force_ask",
                f"Editing critical capital-safety module ({suffix}) — confirm before proceeding.",
            )

    return ("allow", None)


def main() -> int:
    try:
        raw = sys.stdin.read()
        payload = json.loads(raw) if raw.strip() else {}
    except Exception:
        _emit("allow")
        return 0

    tool_call = payload.get("toolCall") if isinstance(payload.get("toolCall"), dict) else {}
    tool_name = str(tool_call.get("name") or "")
    args = tool_call.get("args") if isinstance(tool_call.get("args"), dict) else {}
    cwd = payload.get("cwd") if isinstance(payload.get("cwd"), str) else None

    if tool_name == "run_command":
        decision, reason = _evaluate_command(str(args.get("CommandLine") or ""), cwd)
    elif tool_name in {"write_file", "edit_file"}:
        decision, reason = _evaluate_file_write(args)
    else:
        decision, reason = ("allow", None)

    _emit(decision, reason)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
