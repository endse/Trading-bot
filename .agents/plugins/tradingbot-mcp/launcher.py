#!/usr/bin/env python3
"""Cross-platform launcher for the Trading-Bot read-only MCP stdio server."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path


def _find_python(repo_root: Path) -> str:
    win_py = repo_root / ".venv" / "Scripts" / "python.exe"
    if win_py.is_file():
        return str(win_py)
    posix_py = repo_root / ".venv" / "bin" / "python"
    if posix_py.is_file():
        return str(posix_py)
    return sys.executable


def main() -> int:
    plugin_dir = Path(__file__).resolve().parent
    repo_root = plugin_dir.parents[2]
    if not (repo_root / "app").is_dir():
        sys.stderr.write(f"tradingbot-mcp launcher: could not locate repo root at {repo_root}\n")
        return 1

    python_bin = _find_python(repo_root)
    env = os.environ.copy()
    existing_pp = env.get("PYTHONPATH", "")
    env["PYTHONPATH"] = f"{repo_root}{os.pathsep}{existing_pp}" if existing_pp else str(repo_root)

    proc = subprocess.run(
        [python_bin, str(plugin_dir / "server.py")],
        env=env,
        cwd=str(repo_root),
        check=False,
    )
    return proc.returncode


if __name__ == "__main__":
    raise SystemExit(main())
