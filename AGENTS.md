---
description: Git branch synchronization, push policy, and worktree creation rules for Trading-bot.
---

# Git Workflow & Worktree Rules

## 1. Before Starting Work (Sync Working Branch)

1. **Check working tree status first**:
   - Inspect tracked changes (`git status -sb` and `git diff --quiet && git diff --cached --quiet`).
   - If there are uncommitted **tracked** changes, **stop and ask the user** before pulling, rebasing, or pushing. Never silently discard or overwrite local edits.
   - Untracked environment artifacts (`.venv/`, `.pytest_cache/`) do not block sync; never stage them or unintended regenerated `__pycache__/*.pyc` files.
2. **Never work directly on `main`**:
   - Never commit or push directly to `main`.
   - If currently checked out on `main`, sync `main` first (`git fetch --prune origin main && git pull --ff-only origin main`) and create a new working branch or worktree from `origin/main` before making edits.
3. **Sync the active working branch**:
   - Ensure all remote branches are tracked (`git remote set-branches origin '*'` if cloned single-branch) and fetch: `git fetch --prune origin`
   - If the current working branch tracks an upstream (`@{u}`):
     - Pull with rebase: `git pull --rebase`
     - If rebase conflicts occur, immediately run `git rebase --abort` and ask the user how to proceed.
     - If local commits are already ahead of `@{u}` after pulling, push them (`git push`) so the remote working branch starts in sync.

## 2. Atomic Verified Commits (Rollback Checkpoints)

- **Commit every verified unit separately**: Whenever a discrete change (feature, bug fix, UI upgrade, script, or policy update) is implemented and verified working (relevant tests passing, build clean, and/or live browser check green), immediately commit it as its own atomic commit before starting the next change.
- **Detailed rollback-friendly messages**: Use a conventional commit subject (`feat(...)`, `fix(...)`, `chore(...)`, etc.) plus a detailed body documenting:
  1. **What changed** (key files and behavior),
  2. **Why** (problem solved or requirement met), and
  3. **Verification** (exact test/build/live checks and results).
- **Safe revertability**: Never bundle unrelated verified units into a single commit, so any regression can be rolled back cleanly via `git revert <sha>`.
- **Never stage secrets or artifacts**: Stage explicit file paths only (`git add <paths>`); never commit `.env`, `.venv/`, `.pytest_cache/`, `__pycache__/`, or ignored build outputs (`frontend/dist/`).

## 3. Finishing Work (Push Working Branch)

- Always push completed commits to the active working branch (`git push -u origin <branch>` on first push, `git push` thereafter).
- Never push directly to `main`.

## 4. Creating a New Worktree from `main`

Always sync `origin/main` before creating any new worktree:

```bash
git fetch --prune origin main
if [ "$(git symbolic-ref --short -q HEAD 2>/dev/null || true)" = "main" ]; then
  git pull --ff-only origin main
else
  git fetch origin main:main 2>/dev/null || true
fi
git worktree add -b <type>/<slug> ../Trading-bot-<slug> origin/main
```

- **Location**: Place new worktrees in sibling directories (`../Trading-bot-<slug>`) outside the repo root so they stay cleanly isolated from local build/env artifacts (`.venv/`, `.pytest_cache/` are ignored via `.gitignore`).
- **Branch naming**: Use `type/<slug>` prefixes (`feat/<slug>`, `fix/<slug>`, `chore/<slug>`).
- **Upstream tracking**: Do not push an empty branch on creation; push with `git push -u origin <type>/<slug>` on the first commit.
- **Python environment**: Reuse the existing `.venv` already on `PATH` by default; only create a worktree-local `.venv` if `requirements.txt` or Python dependencies differ on that branch.

## 5. Trading-Bot Architecture & Non-Negotiable Safety Invariants

1. **Paper / Simulation Default (4-Lock Live Gate)**:
   - `LIVE_TRADING_ENABLED=false` and `LIVE_CAPITAL_CAP_INR=0` by default.
   - Never bypass, weaken, or mock-open the 4 simultaneous locks in `app/execution/broker_kite.py` (`ENV_LIVE_TRADING_ENABLED`, `ENV_CAPITAL_CAP`, `REDIS_LIVE_UNLOCK_LEASE`, `MODE_AND_PROMOTION_PROOF`).
   - Do not enable `LIVE_TRADING_ENABLED=true` outside isolated unit/integration tests.
2. **Zero-Debt & Exact Monetary Precision**:
   - Use `Decimal` (via `app/sim/tick_size.py:to_decimal`) for all prices, tick quantization, brokerage/tax/STT calculations, ledger balances, and order sizing—never binary `float` for money math.
   - Enforce `1×` cash-backed NSE cash equities only (`Cash >= ₹500`, `Equity >= 0`, `DEBT_INVARIANT`); zero MTF, NRML, F&O margin borrowing, or short-flip exits.
3. **Time & Timezone Discipline**:
   - Store and compare timestamps strictly in UTC via `app/time_utils.py:ensure_utc` (treating naive Kite timestamps as `Asia/Kolkata`).
   - Perform NSE session phases, candle bucketing, and `06:00 IST` / `15:15 IST` / `15:45 IST` schedules in `ZoneInfo("Asia/Kolkata")` (requires `tzdata` on Windows and slim Linux containers).
4. **Kite ToS Ephemeral Tick Boundary (`ADR-003`)**:
   - Never archive raw Kite live WebSocket ticks permanently to disk or PostgreSQL. Live ticks stay in ephemeral memory buffers and purge at `15:45 IST` EOD; offline multi-year backtests use licensed vendor/NSE Bhavcopy packs (`scripts/backfill.py`).
5. **Stage 2 Conditional Expansion Gate (`ADR-008`)**:
   - Keep zero cloud LLM calls on the live tick path. Stage 2 modules (`app/ml/`, `app/evolution/`, `app/llm/`, `storage/postgres/002_stage2_prism_qd.sql`) remain conditional and gated until Stage 1 clears the Promotion Proof Gate and active capital reaches `>= ₹15L–₹25L+`.
6. **Cross-Platform Dev Parity (Windows PowerShell 5.1 + Linux CI/Docker)**:
   - Local Windows dev uses `.\.venv\Scripts\python.exe` and `scripts/dev.ps1` (do not assume bash `&&`/`||` in PowerShell 5.1).
   - Keep Dockerfiles, `.agents/environment.json`, hooks, MCP launchers, and `.github/workflows/ci.yml` cross-platform and Linux-safe.
