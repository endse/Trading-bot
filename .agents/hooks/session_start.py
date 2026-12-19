#!/usr/bin/env python3
"""Antigravity SessionStart hook reporting Trading-bot branch and local service health.

Pure Python stdlib; fast (< 300ms) and strict camelCase protojson output.
"""

from __future__ import annotations

import json
import socket
import subprocess
import sys
from pathlib import Path


def _repo_root(payload: dict) -> Path:
    cwd = payload.get("cwd")
    if isinstance(cwd, str) and cwd.strip():
        return Path(cwd)
    workspaces = payload.get("workspacePaths")
    if isinstance(workspaces, list) and workspaces:
        return Path(str(workspaces[0]))
    return Path(__file__).resolve().parents[2]


def _git_info(root: Path) -> tuple[str, int]:
    branch = "unknown"
    dirty = 0
    try:
        b = subprocess.run(
            ["git", "rev-parse", "--abbrev-ref", "HEAD"],
            cwd=str(root),
            capture_output=True,
            text=True,
            timeout=1.0,
            check=False,
        )
        if b.returncode == 0 and b.stdout.strip():
            branch = b.stdout.strip()
        s = subprocess.run(
            ["git", "status", "--porcelain", "--untracked-files=no"],
            cwd=str(root),
            capture_output=True,
            text=True,
            timeout=1.0,
            check=False,
        )
        if s.returncode == 0 and s.stdout.strip():
            dirty = len([line for line in s.stdout.splitlines() if line.strip()])
    except Exception:
        pass
    return branch, dirty


def _tcp_open(host: str, port: int, timeout: float = 0.15) -> bool:
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def _venv_status(root: Path) -> str:
    if (root / ".venv" / "Scripts" / "python.exe").exists():
        return "ready(win)"
    if (root / ".venv" / "bin" / "python").exists():
        return "ready(posix)"
    return "missing"


def main() -> int:
    try:
        raw = sys.stdin.read()
        payload = json.loads(raw) if raw.strip() else {}
    except Exception:
        payload = {}

    root = _repo_root(payload if isinstance(payload, dict) else {})
    branch, dirty = _git_info(root)
    pg_ok = "up" if _tcp_open("127.0.0.1", 5432) else "down"
    redis_ok = "up" if _tcp_open("127.0.0.1", 6379) else "down"
    venv = _venv_status(root)

    parts = [
        f"branch={branch}" + (f" ({dirty} modified)" if dirty else " (clean)"),
        f"postgres={pg_ok}",
        f"redis={redis_ok}",
        f"venv={venv}",
        "cli=scripts/dev.ps1",
    ]
    msg = "[Trading-Bot Env] " + " | ".join(parts)
    if branch == "main":
        msg += " | WARNING: on main — create a working branch before editing (AGENTS.md §1)."

    result = {
        "injectSteps": [
            {
                "systemMessage": {
                    "systemMessage": msg,
                }
            }
        ]
    }
    sys.stdout.write(json.dumps(result))
    sys.stdout.flush()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
