# 06 — Codebase Audit, Change Proposal & Prioritized Engineering Backlog

> **Document Suite**: [Documentation Hub](./README.md) · **Related**: [01 — Market Microstructure & SEBI](./01-market-microstructure-kite-sebi.md) · [02 — Forecasting, Strategy-Training & Validation](./02-training-algorithm-prism-qd.md) · [03 — Multi-Model Architecture (Future)](./03-multi-model-architecture.md) · [04 — Trading Harness & Simulator](./04-trading-harness-simulator.md) · [05 — Risk Engine & Capital Preservation](./05-risk-engine-capital-preservation.md) · [07 — Operations Runbook](./07-operations-runbook.md) · [08 — Historical Data, Licensing & TCO](./08-historical-data-licensing-and-tco.md) · [09 — Database Schema & ADRs](./09-database-schema-and-adr.md)
>
> **Audit Baseline:** `Trading-bot` repository Day-1 Market-Data PoC (`pytest -q`: **10/10 tests passing**).
>
> **Purpose:** Document every P0/P1 defect and deployment gap in the existing Day-1 codebase (Deliverable #11), lock zero-breakage remediation strategies, define the MVP vs. Conditional Expansion `app/` layout, REST/RBAC contracts, concurrency model, and Redis keyspace, and specify the gated Prioritized Engineering Backlog (Deliverable #10).

---

## 1. Existing Repository Inventory

Every tracked source, config, schema, script, and test file in the repository was inspected directly:

| Component | File | Lines | Current Role & Status |
|---|---|---:|---|
| Package Init | [`app/__init__.py`](../app/__init__.py) | 1 | Package marker |
| FastAPI App | [`app/main.py`](../app/main.py) | 109 | Exposes 8 Day 1 routes; global singletons; deprecated `@app.on_event("startup")` overwrites `market:{symbol}`; blocks on sync DB writes in `POST /tick` |
| Configuration | [`app/config.py`](../app/config.py) | 31 | Static `@dataclass` `Settings` with 10 NIFTY large-caps; does **not** load `.env` or `os.environ` |
| Domain Models | [`app/models.py`](../app/models.py) | 45 | Pydantic `Tick`, `MarketState`, `Candle`; lacks `volume_delta`, depth `orders` count, VWAP/OI/OHLC, and circuit bands |
| Broker Adapters | [`app/adapters.py`](../app/adapters.py) | 172 | `MarketDataAdapter`, `KiteMarketDataAdapter`, `MockZerodhaAdapter`; string subscription bug, naive timestamps, and `None`-value `float()` crashes |
| Auth Client | [`app/kite_auth.py`](../app/kite_auth.py) | 75 | `KiteAuthClient` OAuth helper; silent mock fallback on errors; leaks `api_secret` in both `exchange_request_token()` and `build_session_payload()` |
| State Manager | [`app/state_manager.py`](../app/state_manager.py) | 68 | `MarketStateManager` with `RLock`; contains `> 7 days = FRESH` bypass, naive-datetime crash, circuit spread=LTP bug, and uncopied mutable returns |
| Candle Engine | [`app/candle_engine.py`](../app/candle_engine.py) | 89 | `CandleAggregator` (`1m`/`5m`/`15m`); sums cumulative volume per tick; unbounded RAM; mutable returned `Candle`s; no closed-bar emission |
| Storage | [`app/storage.py`](../app/storage.py) | 142 | `RedisStateStore` (no TTL, lazy `get_state` crash) + `PostgresCandleStore` (unpooled `psycopg.connect` per candle; silent error swallowing; false `True` if `psycopg is None`) |
| Service Wrapper | [`app/service.py`](../app/service.py) | 37 | `MarketDataService` class combining adapter, state manager, and aggregator; **completely unused** by `app/main.py`; lowercase `ingest_tick` returns `None` |
| Placeholder Pkg | [`apps/api/__init__.py`](../apps/api/__init__.py), [`apps/market_data/__init__.py`](../apps/market_data/__init__.py) | 2 | Unused empty placeholder packages creating structural ambiguity vs `app/` |
| Backfill Script | [`scripts/backfill.py`](../scripts/backfill.py) | 34 | Hardcoded 10-tick `RELIANCE` sample generator printing to stdout; no historical loader |
| DB Schema | [`storage/postgres/schema.sql`](../storage/postgres/schema.sql) | 355 | Baseline 6 Day-1 tables + pre-review blueprint tables (see [09 — Database Schema & ADRs](./09-database-schema-and-adr.md) for required Phase 1 migration fixes) |
| Tests | [`tests/test_market_data.py`](../tests/test_market_data.py), [`tests/test_storage.py`](../tests/test_storage.py) | 272 | 10 unit/API tests; all pass today, with `TestClient` lifespan gap, dead no-op assertion, and mock/clock test couplings noted below |
| Packaging & Env | [`requirements.txt`](../requirements.txt), [`pyproject.toml`](../pyproject.toml), [`.env.example`](../.env.example), [`docker-compose.yml`](../docker-compose.yml), [`Dockerfile`](../Dockerfile), [`start.sh`](../start.sh) | — | Pins outdated `kiteconnect==5.0.0`; misses `tzdata`; no `.dockerignore`; root container; deprecated compose `version` |
| Repo Rules | [`AGENTS.md`](../AGENTS.md) | 46 | Git workflow rules; line 43 still states `(this repository has no .gitignore)` even though `.gitignore` now exists |

---

## 2. Critical Bugs & Gaps (9 P0 + 8 P1) with Zero-Breakage Fixes

### 2.1 P0 Defects (Crash, Data Corruption, Secret Exposure, or April 2026 Compliance Failure)

| ID | Defect & Exact Location | Production Impact | Zero-Breakage Fix Strategy (Preserving Baseline Test Intent) |
|---|---|---|---|
| **P0-1** | **Cumulative Day Volume Summed Per Tick**<br>[`app/candle_engine.py#L62`](../app/candle_engine.py#L62), [`#L72`](../app/candle_engine.py#L72); [`app/adapters.py#L122`](../app/adapters.py#L122) | `normalize_tick()` maps Kite's cumulative intraday `volume_traded` into `Tick.volume`, and `CandleAggregator.apply_tick()` runs `candle.volume += tick.volume` on every ~1 Hz tick — inflating `1m`/`5m`/`15m` volumes by **60×–10,000×**. | Keep `CandleAggregator(..., volume_mode="delta")` as the default so [`test_candle_aggregator_rolls_up_minute_candles`](../tests/test_market_data.py#L46-L73) (`volume=10+offset`) stays green. Add optional `volume_delta: int \| None = None` on `Tick` and compute per-session `max(0, V_t - V_{t-1})` inside the live Kite normalizer. |
| **P0-2** | **WebSocket Subscribes to String Symbols Instead of Integer Tokens**<br>[`app/adapters.py#L74-L78`](../app/adapters.py#L74-L78), [`#L92-L101`](../app/adapters.py#L92-L101) | `_on_connect()` passes `list(self.symbol_names)` (`["RELIANCE", ...]`) to `ws.subscribe(...)` and `ws.set_mode(ws.MODE_FULL, ...)`. `KiteTicker` requires `list[int]` `instrument_token`s. Meanwhile `subscribe()` uses an `O(N^2)` lookup, sends `[]` if tokens missing, and omits `set_mode(MODE_FULL)`. | Build an `O(1)` reverse map `self._symbol_to_token` at init. Resolve integer tokens inside `_on_connect()` and `subscribe()`, call `ws.subscribe(tokens)` + `ws.set_mode(ws.MODE_FULL, tokens)` when connected, and retain `self.symbol_names` for auto-sub on connect. |
| **P0-3** | **Unsafe `> 7 Days Old = FRESH` Staleness Bypass**<br>[`app/state_manager.py#L54-L55`](../app/state_manager.py#L54-L55); [`tests/test_market_data.py#L20-L43`](../tests/test_market_data.py#L20-L43) | `if dt < now - timedelta(days=7): return "FRESH"` causes a week-old dead feed to report `"FRESH"` in production and bypass `RiskGovernor` staleness halts. | Inject `clock: Callable[[], datetime] \| None = None` on `MarketStateManager.__init__()` (defaulting to `lambda: datetime.now(timezone.utc)`), **remove** the 7-day bypass completely, and update `test_market_state_manager_tracks_latest_tick` in PR-1 to inject `clock=lambda: ts`. |
| **P0-4** | **Naive vs. Aware Datetime `TypeError` Crash on First Live Tick**<br>[`app/adapters.py#L109`](../app/adapters.py#L109), [`#L123`](../app/adapters.py#L123); [`app/state_manager.py#L52-L53`](../app/state_manager.py#L52-L53) | `KiteTicker` decodes `exchange_timestamp` and `last_trade_time` as **timezone-naive `datetime`s** (IST). `_status_for_tick()` computes `datetime.now(timezone.utc) - dt`, raising `TypeError`. Also `GET /candles/{symbol}` (`app/main.py#L92`) crashes comparing naive candle `ts` to UTC bounds. | Add `_ensure_utc(dt)` interpreting naive timestamps as `ZoneInfo("Asia/Kolkata")` and converting `.astimezone(timezone.utc)` in `normalize_tick()`, `MarketStateManager`, and `CandleAggregator`. *(Requires `tzdata` in `requirements.txt` — see P0-9.)* |
| **P0-5** | **Outdated `kiteconnect==5.0.0` Breaks 1 April 2026 SEBI Compliance**<br>[`requirements.txt#L8`](../requirements.txt#L8); [`pyproject.toml#L15`](../pyproject.toml#L15) | `5.0.0` (Oct 2023) lacks `market_protection` (`v5.1.0`, **mandatory since 1 Apr 2026** under `NSE/MSD/67753`), `place_autoslice_order` (`v5.2.0`), and `algo_id` (`v5.2.1`). | Upgrade to `kiteconnect>=5.2.2` in both `requirements.txt` and `pyproject.toml`. Enforce collared `LIMIT` orders and explicit `market_protection` in `KiteLiveBroker` (`app/execution/broker_kite.py`). |
| **P0-6** | **Zero Environment Variable / `.env` Loading**<br>[`app/config.py#L7-L31`](../app/config.py#L7-L31); [`.env.example#L1-L4`](../.env.example#L1-L4) | `Settings` is a plain `@dataclass` ignoring `.env` and container env vars (`REDIS_URL`, `POSTGRES_URL`, `INSTRUMENTS`, `HARNESS_ADMIN_TOKEN`, `KITE_SESSION_ENC_KEY`). | Migrate to `pydantic-settings` `BaseSettings` / `Settings.from_env()` preserving default field names for tests, parsing `INSTRUMENTS` CSV, and loading server-only `HardRiskLimits`. |
| **P0-7** | **Unpooled DB Connect-Per-Tick & Blocking Sync Writes in `POST /tick`**<br>[`app/storage.py#L60-L66`](../app/storage.py#L60-L66), [`#L100-L142`](../app/storage.py#L100-L142); [`app/main.py#L102-L109`](../app/main.py#L102-L109) | `PostgresCandleStore.save_candle()` opens & closes a TCP+Postgres auth connection on every call; `POST /tick` blocks on 3 sync DB writes per tick. | Keep `PostgresCandleStore` backward-compatible so [`test_postgres_candle_store_executes_upsert`](../tests/test_storage.py#L59-L85) (`monkeypatch` on `app.storage.psycopg.connect` + `connect_timeout`) passes; add pooled `PostgresHarnessStore` (`psycopg_pool.ConnectionPool` + `COPY`) in `app/storage.py`, persisting finalized bars off the tick path. |
| **P0-8** | **Broken Kite Auth, Secret Exposure, Silent Mock Downgrade & Test Coupling**<br>[`app/kite_auth.py#L17-L75`](../app/kite_auth.py#L17-L75); [`app/main.py#L33-L59`](../app/main.py#L33-L59); [`tests/test_market_data.py#L161-L187`](../tests/test_market_data.py#L161-L187) | `exchange_request_token()` catches `Exception` and silently returns `"demo_access_token"`, reads nonexistent `data.get("user")`, embeds `api_secret` in **both** `exchange_request_token()` AND `build_session_payload()` (`L31`), leaks `access_token` in `/auth/callback` JSON, holds session in RAM only, and ignores `06:00 IST` token flushes. | Gate mock fallback explicitly behind `allow_mock_auth: bool` (update **both** `test_kite_auth_url_and_session_exchange` `L161-L176` AND `test_auth_login_and_callback_routes` `L178-L187` to pass/configure mock mode explicitly in tests; default `False` in prod). Strip `api_secret` and `access_token` from HTTP responses, encrypt session in Redis (`kite:session:active` via `Fernet(KITE_SESSION_ENC_KEY)`), and alert on `TokenException`. |
| **P0-9** | **Missing `tzdata` Package Crashes `ZoneInfo("Asia/Kolkata")` on Windows & Slim Docker**<br>[`requirements.txt#L1-L8`](../requirements.txt#L1-L8); [`Dockerfile#L1-L12`](../Dockerfile#L1-L12) | `ZoneInfo("Asia/Kolkata")` raises `ZoneInfoNotFoundError` at runtime on Windows (active workspace OS) and `python:3.12-slim` Docker images lacking system zoneinfo data. | Add **`tzdata`** to `requirements.txt` and `pyproject.toml` in PR-1 so `ZoneInfo("Asia/Kolkata")` resolves deterministically across Windows and Linux containers. |

---

### 2.2 P1 Reliability, Microstructure, Schema & Deployment Gaps

| ID | Gap & Exact Location | Impact | Zero-Breakage Fix Strategy |
|---|---|---|---|
| **P1-1** | **Single `root` for REST & WebSocket + Sandbox URL Quirks**<br>[`app/adapters.py#L32`](../app/adapters.py#L32), [`#L50`](../app/adapters.py#L50), [`#L55-L58`](../app/adapters.py#L55-L58) | `KiteConnect` expects `https://...` (`https://sandbox.kite.trade` + `/oms`) whereas `KiteTicker` expects `wss://...` (`wss://ws-sandbox.kite.trade` + `&user_id=<id>`). | Split optional `rest_root: str \| None = None` and `ws_root: str \| None = None` (keeping `root` fallback) plus `sandbox_mode: bool = False`. |
| **P1-2** | **Twisted Reactor Blocking, `None` Tick Crashes & Missing `MODE_FULL` Fields**<br>[`app/adapters.py#L64-L130`](../app/adapters.py#L64-L130), [`#L158-L160`](../app/adapters.py#L158-L160) | `_on_ticks` blocks Twisted reactor thread; `_on_close`/`_on_error` return `None`; missing `on_reconnect`/`on_order_update`; `float(payload.get("last_price", ...))` and depth `.get("price", 0.0)` crash with `TypeError` when values are `None`; checks `"total_volume_traded"` before `"volume_traded"`; drops `orders` counts, VWAP, `ohlc`, circuit bounds; `MockZerodhaAdapter` uses salted `hash(symbol)`. | Enqueue raw ticks onto bounded `queue.Queue`; wire `on_order_update` + structured logging; use `payload.get("last_price") or payload.get("ltp") or 0.0`; check `"volume_traded"` first with fallback; filter `price > 0 and qty > 0`; add optional defaulted fields on `Tick`/`MarketState`; use `zlib.crc32` in `MockZerodhaAdapter`. |
| **P1-3** | **Circuit-Lock Spread=LTP Explosion, Bid/Ask Masking & Lock-Unsafe State**<br>[`app/state_manager.py#L18-L68`](../app/state_manager.py#L18-L68); [`app/main.py#L16`](../app/main.py#L16) | `tick.bid or state.bid` masks `0.0` bids during LC locks; `spread = abs(ask - bid)` (`L35`) reports `spread = LTP` (100% spread) when one side is `0.0` at UC/LC; `apply_tick` keys without `.upper()`; `get_state()`/`all_states()` return live mutable dicts/models outside `RLock`; `main.py` ignores `settings.stale_threshold_seconds`. | Preserve `0.0` via `is not None`; report `spread = 0.0` (or `None`/circuit-locked flag) when `bid <= 0` or `ask <= 0`; `.upper()` symbol keys; return `state.model_copy(deep=True)` inside `RLock`; wire `settings.stale_threshold_seconds`. |
| **P1-4** | **Candle Repainting, Lowercase Key Drift, Unbounded RAM & `instrument_token=0`**<br>[`app/candle_engine.py#L14-L89`](../app/candle_engine.py#L14-L89) | `self._candles` grows unboundedly; open bars mix with finalized closed bars (lookahead/repainting); `apply_tick` returns live mutable `Candle`s outside lock; `apply_tick` & `_key` do not `.upper()` `symbol`; `build_candle` raises uncaught `KeyError` on invalid timeframe and hardcodes `instrument_token=0`. | Separate `forming_candle` from `closed_candles` (emit `BAR_CLOSE` events only on close); return deep copies; normalize `symbol.upper()`; bound RAM via `deque(maxlen=2000)`; validate timeframe; accept optional `instrument_token: int = 0`; bucket in `Asia/Kolkata`. |
| **P1-5** | **Startup Redis Overwrite, Silent DB Errors & Dead `service.py` / `apps/`**<br>[`app/main.py#L95-L99`](../app/main.py#L95-L99), [`app/storage.py#L36-L135`](../app/storage.py#L36-L135), [`app/service.py#L22-L37`](../app/service.py#L22-L37), [`scripts/backfill.py`](../scripts/backfill.py), [`apps/`](../apps/api/__init__.py) | `startup_event()` overwrites `market:{symbol}` with `{"symbol": symbol, "status": "ready"}` (breaking `MarketState` validation); `RedisStateStore.get_state()` crashes on lazy `ConnectionError` while `PostgresCandleStore` swallows errors silently and returns `True` if `psycopg is None`; `service.py` `ingest_tick` returns `None` for lowercase symbols and `snapshot()` calls `all_states()` twice; `GET /candles/{symbol}` ignores Postgres & hardcodes `2024-01-01`; `@app.on_event("startup")` is deprecated; `POST /tick` is unauthenticated; `apps/` is dead; `scripts/backfill.py` is a 10-tick stub. | Remove `market:{symbol}` stub write in FastAPI `lifespan`; keep `RedisStateStore.set_state(..., ttl_seconds=None)` compatible with [`FakeRedisClient.set(key, value)`](../tests/test_storage.py#L12-L14); log storage exceptions & raise/return `False` on missing `psycopg`; fix `service.py` `.upper()` & wire into `app/main.py`; validate `_table_name()`; add bearer auth on `/tick` & `/harness/*`; retire `apps/`; replace `scripts/backfill.py` per [04 §6](./04-trading-harness-simulator.md#6-historical-ingestion-daily-instruments-sync--optional-synthetic-stress-generator). |
| **P1-6** | **Docker Hygiene, Missing `.dockerignore`, Auth & Test Suite Gaps**<br>[`Dockerfile`](../Dockerfile), [`docker-compose.yml`](../docker-compose.yml), [`tests/test_market_data.py#L14,L158,L179`](../tests/test_market_data.py#L14), [`AGENTS.md#L43`](../AGENTS.md#L43) | No `.dockerignore` (leaks `.env`, `.git`, `.venv` into image); container runs as `root` with no `HEALTHCHECK`; `docker-compose.yml` uses deprecated `version: "3.9"` and `0.0.0.0` DB ports; tests omit `with TestClient(app) as client:` (never executing lifespan) and line 158 (`assert normalized.spread == 0.2 if hasattr(normalized, "spread") else True`) is a no-op; `AGENTS.md#L43` still claims repo has no `.gitignore`. | Add `.dockerignore`, non-root user + `HEALTHCHECK`, remove `version: "3.9"`, bind DB/Redis to `127.0.0.1`; update tests to use context-managed `TestClient(app)` and real assertions; clean `AGENTS.md#L43` note in PR-1. |
| **P1-7** | **Postgres Schema Gaps (`instruments`, `positions`, `fills` vs `trades`)**<br>[`storage/postgres/schema.sql#L1-L355`](../storage/postgres/schema.sql#L1-L355) | `instruments` lacks `tick_size`, `segment`, `(exchange, symbol)` uniqueness; `candles_*` lack PK & `price_basis`; missing `corporate_actions`, `universe_membership`, `positions`, `fills`, `roundtrip_trades`, `canary_state`; `simulated_orders` lacks `PENDING_SUBMIT`, `client_order_tag`, `trigger_price`. | Full schema upgrade specification documented in [09 — Database Schema & ADRs (§3)](./09-database-schema-and-adr.md#3-target-postgresql-schema-specification-deliverable-5); `schema.sql` remains untouched until Research Approval sign-off, then migrated in PR-2. |
| **P1-8** | **Unpinned Phase 1–5 Dependencies**<br>[`requirements.txt`](../requirements.txt), [`pyproject.toml`](../pyproject.toml) | Missing explicit dependency plan for Phase 1–5 packages. | **MVP Stage 1 deps**: `kiteconnect>=5.2.2`, `tzdata`, `psycopg-pool`, `pydantic-settings`, `cryptography` (Fernet), `numpy`, `pandas`, `pyarrow`, `lightgbm`, `scikit-learn`, `onnxruntime`, `scipy`, `arch`, `hypothesis`. **Stage 2 deps**: `pyribs`, `cma`, `hmmlearn`, `litellm`/`anthropic`/`openai`/`google-genai`. |

---

## 3. PostgreSQL Schema Evolution (SSOT Link)

The complete Entity-Relationship diagram, 14 MVP Core tables, 2 Conditional Future tables (`llm_decisions`, `generation_lineage`), column/constraint specifications, partitioning guidance, RPO/RTO backup policy, and Phase 1 PR-2 migration diff (`corporate_actions`, `universe_membership`, `positions`, `fills`, `roundtrip_trades`, `canary_state`, `instruments`, `candles_*`) are specified in **[09 — Database Schema & ADRs (§2–§3)](./09-database-schema-and-adr.md#2-database-entity-relationship-architecture)**. [`storage/postgres/schema.sql`](../storage/postgres/schema.sql) is **not** modified prior to Research Approval sign-off.

---

## 4. Target `app/` Module Layout & Concurrency Model

All runtime code lives under `app/` (retiring unused `apps/` in Phase 1). Modules marked **(Stage 2)** are **uncommitted Conditional Future Expansion** gated by `ADR-008`:

```text
app/
├── main.py                      # FastAPI lifespan, 8 Day-1 routes + /harness/* mounts + Bearer RBAC
├── config.py                    # Settings.from_env(), HarnessSettings, immutable HardRiskLimits
├── models.py                    # Tick, MarketState, Candle (+ optional L2 depth orders, circuits, volume_delta)
├── adapters.py                  # Fixed KiteMarketDataAdapter (token sub, UTC norm, MODE_FULL, sandbox roots)
├── kite_auth.py                 # KiteAuthClient (explicit mock gate, Fernet-encrypted Redis session, 06:00 IST)
├── state_manager.py             # MarketStateManager (injected Clock, immutable deep copies, circuit 0.0 handling)
├── candle_engine.py             # CandleAggregator (delta volume mode, closed BAR_CLOSE emission, bounded RAM, IST)
├── service.py                   # Wired MarketDataService (shared tick ingestion + ephemeral Mode 3 buffer)
├── storage.py                   # Backward-compat PostgresCandleStore/RedisStateStore + pooled PostgresHarnessStore
│
├── sim/                         # NSE Market Microstructure & Cost Simulator (Phase 2 MVP)
│   ├── session_fsm.py           # 2026 NSE SessionFSM (Sep-2026 Pre-Open, Dec-2026 CAS, 15:15 MIS, holidays)
│   ├── tick_size.py             # Apr-2025/2026 NSE price-tiered tick quantization (<₹250: 0.01 ... >₹20k: 5.00)
│   ├── costs.py                 # CostModel Protocol + ZerodhaNSECostModel (exact/contract_note + same-day CNC)
│   ├── broker_sim.py            # SimulatedBroker (bar-mode & L2 5-level sweep, min-heap latency, FIFO, LC lock)
│   └── synthetic.py             # [Optional Tail-Stress Only] Seeded 6-state jump-diffusion stress generator
│
├── execution/                   # Live Capital Broker (Phase 5 MVP — separated from app/sim/)
│   └── broker_kite.py           # KiteLiveBroker (HARD-DISABLED; 4-lock gate, OCO barrier, Dual-View 15s recon)
│
├── risk/                        # Non-Bypassable Capital-Preservation Engine (Phase 2 MVP)
│   ├── limits.py                # Immutable HardRiskLimits (Two-Bucket sleeve, sector map, fallback defaults)
│   ├── governor.py              # 10-layer deterministic RiskGovernor (evaluate + on_market_event StopManager)
│   └── kill_switch.py           # Global Redis/in-process emergency OCO flatten & halt controller
│
├── harness/                     # Unified Event-Driven Harness across Modes 1–4 (Phase 2–5 MVP)
│   ├── clock.py                 # Clock Protocol: SimClock, WallClock
│   ├── events.py                # DecimalMarketState, DecimalCandle, MarketEvent, OrderIntent, FillEvent, RiskAction
│   ├── feeds.py                 # VendorHistoricalFeed, KiteLiveFeed (ephemeral EOD purge), ArenaBusFeed (Stage 2)
│   ├── features.py              # Shared FeatureEngine (OHLCV v1 in Phase 2 MVP; Tier-B L2 v2 in Stage 2)
│   ├── genome.py                # Canonical StrategyGenome (UUID, ASTNode, NicheTarget) + CompiledPolicy
│   ├── ledger.py                # Double-entry PortfolioLedger (Decimal/paise, partial-fill reserve adjust, positions)
│   ├── runner.py                # Unified HarnessRunner (single-process MVP; ProcessPool mmap Arena in Stage 2)
│   └── promotion.py             # PromotionProofEvaluator (shadow execution parity) + LiveUnlockGuard + CanaryManager
│
├── validation/                  # Anti-Overfitting Statistical Suite (Phase 2–3 MVP)
│   ├── cv.py                    # Purged & Embargoed K-Fold, CPCV (N=10, k=2), WFO + Holdout Vault
│   ├── stats.py                 # Per-period DSR (MinTRL, N_eff>=1 guard), CSCV PBO, arch.bootstrap SPA, Perm
│   └── stress.py                # Bar-mode adverse fill + plateau MC stress (+ L2 latency/dropout in Stage 2)
│
├── ml/                          # Loop 1 Predictive Models (Optional Phase 3 MVP; Tier-B L2 in Stage 2)
│   ├── labels.py                # Cost-adjusted Triple-Barrier labels (>= 3.0× RT cost) + sample uniqueness
│   ├── regime.py                # 6-state Regime & Parkinson Volatility forecaster (HMM + LightGBM -> ONNX)
│   ├── meta_labeler.py          # Single Calibrated LightGBM/ONNX Meta-Labeler (q_t = P(net_win))
│   └── ofi.py                   # [Stage 2 Conditional] Tier-B L2 OBI, micro-price & OFI execution overlay
│
├── evolution/                   # [Stage 2 Conditional — ADR-008] PRISM-QD Engine
│   ├── prism_qd.py              # 4-loop PRISM-QD orchestrator
│   ├── archive.py               # MAP-Elites / CMA-MAE archive (pyribs + CASH_ONLY sentinel)
│   ├── workers.py               # Isolated Explorer (LLM), Connector (LLM), Exploiter (CMA-ES)
│   └── fitness.py               # Hard disqualifiers + Pareto & Plateau-Adjusted GT-Score
│
├── llm/                         # [Stage 2 Conditional — ADR-008] 3-Tier ModelRouter
│   ├── schemas.py               # ModelTier(StrEnum), DailyRegimePlaybook, StructuredGenRequest, DecisionRequest
│   ├── cache.py                 # Content-addressed replay cache + Postgres llm_decisions
│   ├── router.py                # Dual-protocol ModelRouter (PIT guard, windowed CB, spend governor)
│   └── providers/               # anthropic.py, openai_compat.py, gemini.py, jev.py (litellm + JevAdapter)
│
└── routes/                      # Additive FastAPI Routers (Bearer Auth Protected)
    ├── harness_routes.py        # /harness/runs, /harness/arena/*, /harness/genomes/*, /harness/portfolios/*
    ├── risk_routes.py           # /harness/risk/*
    ├── live_routes.py           # /harness/live/* (4-lock gated; hard-disabled by default)
    └── llm_routes.py            # [Stage 2 Conditional] /harness/llm/decisions, /harness/regime/overlay
```

**Concurrency & Threading Ownership Model:**
- **WebSocket / Twisted Thread (`KiteTicker`)**: Runs strictly non-blocking; `_on_ticks` and `on_order_update` push immutable raw events onto a bounded `queue.Queue`.
- **Single Main Harness Thread (`HarnessRunner` / `--workers 1`)**: Drains the event queue sequentially (preserving deterministic tick ordering), updates `FeatureEngine`, runs sync `Policy.on_event()`, `RiskGovernor.on_market_event()` / `evaluate()`, `PortfolioLedger`, and `ExecutionBroker`, and pushes telemetry structs to a non-blocking background DB writer thread (`PostgresHarnessStore`).
- **Asyncio Event Loop (FastAPI + Stage 2 Tier-2 Worker)**: FastAPI routes use `async def` or `run_in_threadpool`; optional Stage 2 `ModelRouter` runs on an isolated `asyncio` background task, communicating with the sync harness solely via atomic Redis keys (`harness:regime:latest`) and non-blocking reads.

---

## 5. Additive FastAPI REST Contracts & Security/RBAC

All **8 existing Day 1 endpoints** (`GET /health`, `GET /auth/login`, `GET /auth/callback`, `GET /market/{symbol}`, `GET /status/data`, `GET /status/instruments`, `GET /candles/{symbol}`, `POST /tick`) remain intact. Privilege boundaries:
- **Public/Local Read-Only**: `GET /health` (minimal health JSON).
- **Operator Bearer Auth (`Authorization: Bearer $HARNESS_ADMIN_TOKEN`, timing-safe `hmac.compare_digest` check + localhost/VPN bind)**: Required on `POST /tick` (production), all `POST` control routes (`/harness/runs`, `/evaluate-promotion`, `/risk/kill-switch`, `/live/arm`, `/live/disarm`), and diagnostic endpoints (`/harness/*`).

| Group | Method & Path | Purpose & Key Contract |
|---|---|---|
| **Runs & Arena** | `POST /harness/runs` | Launch `BACKTEST` (`data_source`: `VENDOR`/`SYNTHETIC`), `PAPER_LIVE`, or `ARENA` *(Stage 2)*; rejects `LIVE` unless 4-lock gate armed (`403` if locked) |
| | `GET /harness/runs`, `GET /harness/runs/{run_id}` | List runs or inspect run status, seed, `HardRiskLimits` snapshot, and summary metrics |
| | `POST /harness/runs/{run_id}/stop` | Gracefully stop a running backtest or paper-live session (`200` / `404`) |
| | `GET /harness/arena/{run_id}/leaderboard?top=25` | *(Stage 2)* Return top-N `virtual_portfolios` ranked by risk-adjusted fitness |
| **Genomes & Validation** | `GET /harness/genomes`, `GET /harness/genomes/{genome_id}` | List or inspect canonical `StrategyGenome` JSON, status, generation, and `niche_cell` |
| | `GET /harness/genomes/{genome_id}/lineage` | *(Stage 2)* Return `generation_lineage` genealogy and parent mutation diffs |
| | `POST /harness/genomes/{genome_id}/evaluate-promotion` | Run 7-stage statistical gate + shadow parity checks (`{backtest_run_id, paper_run_ids}`) and persist `promotion_proofs` |
| **Portfolios & LLM** | `GET /harness/portfolios/{run_id}/{bot_id}` | Inspect cash, reserved cash, equity, HWM, durable `positions`, orders, `roundtrip_trades`, `daily_pnl` |
| | `GET /harness/llm/decisions?run_id=...` | *(Stage 2)* Audit Tier-1/Tier-2 decisions, pinned model IDs, latencies, and INR/USD spend (`llm_decisions`) |
| | `GET /harness/regime/overlay` | *(Stage 2)* Inspect active `RegimeOverlay` (`regime`, `long_veto`, `confidence`, `risk_scale`, TTL remaining) |
| **Risk & Kill-Switch** | `GET /harness/risk/status` | Live `SessionFSM` phase, `harness:killswitch:global` state, active bot halts, Sec 44AB turnover |
| | `GET /harness/risk/events?run_id=...&severity=...` | Query immutable `risk_events` audit log (`DEBT_INVARIANT`, `INSUFFICIENT_EDGE`, `DAILY_LOSS_HALT`, etc.) |
| | `POST /harness/risk/kill-switch` | `{action: "ACTIVATE" \| "RESET", reason}` — instant OCO cancel-before-flatten, MIS flatten, and halt |
| **Live Gate (Off)** | `GET /harness/live/status` | Report all 4 lock states, active Canary ramp stage (`10%`/`25%`/`50%`/`100%`), and reconciliation lag |
| | `POST /harness/live/arm` | Validate `LIVE_TRADING_ENABLED=true`, valid `proof_id`, clamp `min(req.capital_cap_inr, env_cap)`, set `harness:live:unlock` |
| | `POST /harness/live/disarm` | OCO flatten active MIS exposure, delete `harness:live:unlock`, revert to Mode 3 shadow |

---

## 6. Complete Redis Keyspace

Redis stores ephemeral hot state with explicit TTLs (all authoritative financial records live in PostgreSQL):

| Key Pattern | Type | TTL Policy | Purpose & Fail-Safe Behavior |
|---|---|---|---|
| `market:{symbol}` *(existing)* | JSON String | `300s` (optional in legacy call) | Latest normalized `MarketState` snapshot per NSE symbol |
| `kite:session:active` | **Fernet-Encrypted** JSON (`KITE_SESSION_ENC_KEY`) | Until next `05:55 IST` | Persisted Kite `access_token`, `user_id`, `login_ts` (never returned over HTTP) |
| `session:nse:state` | JSON String | `60s` | `SessionState` (`phase`, `trading_date_ist`, `is_holiday`, `mis_entry_allowed`, `cnc_entry_allowed`, `exits_allowed`, `next_transition_ts`) |
| `harness:playbook:today` *(Stage 2)* | JSON String | `86400s` | Signed `DailyRegimePlaybook` (`symbol_allowlist`, `event_blackout_windows`, `risk_budget_scalar`) |
| `harness:overlay:{symbol}` *(Stage 2)* | JSON String | `max(2.5×interval, 180s)` | Per-symbol Tier-2 `RegimeOverlay`; expired -> **fail-open to local quant L3 guards** |
| `harness:regime:latest` *(Stage 2)* | JSON String | `max(2.5×interval, 180s)` | Global market-wide Tier-2 supervisory snapshot (`RegimeSnapshot`); expired -> **fail-open to L3** |
| `active_genome:{regime}` | JSON String | `86400s` | Active promoted/shadow `genome_id` + threshold profile per regime |
| `harness:run:{run_id}:status` | JSON String | `86400s` | Run heartbeat `{mode, status, progress_pct, active_bots, heartbeat_ts}` |
| `harness:arena:{run_id}:leaderboard` *(Stage 2)* | Redis **ZSET** | `86400s` | Live arena ranking (`member=bot_id`, `score=risk_adjusted_fitness`) updated every `5s` |
| `harness:bot:{run_id}:{bot_id}:portfolio` | JSON String | `86400s` | Fast dashboard view of `{cash, reserved_cash, equity, hwm, floor, positions, net_pnl_today}` |
| `harness:bot:{run_id}:{bot_id}:risk` | JSON String | `86400s` | Bot risk status `{risk_state, daily_pnl_pct, drawdown_pct, consec_losses, cooldown_until}` |
| `harness:llm:spend:{YYYY-MM-DD}` *(Stage 2)* | Hash / Float | `172800s` | Daily cumulative LLM spend counter in INR/USD enforcing hard budget caps |
| `harness:killswitch:global` | String + Hash | Persistent (`NO TTL`) | `"0"` or `"1"` + reason/actor metadata; checked atomically before **every** live order |
| `harness:live:unlock` | JSON String | `28800s` (`8h` max) | Time-bounded operator lease `{proof_id, genome_id, cap_inr, stage, armed_by}` required by `KiteLiveBroker` |

---

## 7. Unified Verification & CI Acceptance Matrix

| Gate | Scope | Automated Verification Checks |
|---|---|---|
| **CI Unit & Contract Suite** | `app/*`, `sim/*`, `risk/*`, `harness/*` | All 10 Day-1 tests updated cleanly + delta-volume, IST->UTC (`tzdata`), integer token sub, `Decimal` tick quantization, `ZerodhaNSECostModel` (`exact` & `contract_note` + `reconcile_same_day_cnc`), `SessionFSM` (incl. Aug–Dec 2026 CAS replay) |
| **Property-Based Zero-Debt Fuzz** | `PortfolioLedger` + `RiskGovernor` + `SimulatedBroker` | `Hypothesis` 10,000 randomized gap/LC/partial-fill/cancel-race sequences assert `cash >= ₹500`, `equity >= 0`, zero net-short flips under Cancel-Before-Flatten OCO |
| **Anti-Overfitting Null Gate** | `validation/*` | Synthetic random-walk / coin-flip strategies rejected (`DSR < 0.50`, `PBO >= 0.50`, `p_SPA > 0.20`); `N_eff <= 1` and `fisher=False` unit tests |
| **Sandbox Integration Smoke** | `KiteLiveBroker` vs `https://sandbox.kite.trade` | `/oms` prefix, `&user_id=` WS URL, `LIMIT`-only + `market_protection`, `4`-lock rejection on missing lock, Dual-View reconciliation `HARD_HALT` on post-grace `1`-share mismatch |

---

## 8. Prioritized Engineering Backlog (Deliverable #10 — Gated Two-Stage)

```mermaid
flowchart LR
    P0["Phase 0: Research Approval\n& Licensed 5+ Yr OHLCV Pack"] --> S1A["Stage 1A (PR-1..PR-3)\nDay-1 Fixes, Schema & Data"]
    S1A --> S1B["Stage 1B (PR-4..PR-6)\nSim, Risk, OHLCV Backtester & Baselines"]
    S1B --> S1C["Stage 1C (PR-7)\nMode 3 Shadow & Mode 4 Canary Gate"]
    S1C --> GATE{"MVP Go/No-Go Gate\nOOS Sharpe >= 1.2 & Capital >= ₹15L+?"}
    GATE -- "Yes" --> S2["Stage 2 Conditional Expansion (PR-8..PR-15)\nML Meta-Labeler, ModelRouter, PRISM-QD, L2 Overlay"]
    GATE -- "No (Hold)" --> STAY["Operate Lean MVP or Pivot Strategy"]
```

### Phase 0 — Pre-Purchase & Data Acquisition Gate (Prerequisite)
- Sign off Deliverables #1–#11 ([`docs/README.md`](./README.md#1-research-approval-gate-checklist-11-deliverables)).
- Acquire bounded TrueData (1-month historical pull `~₹3,067`) or GFDL IEOD pack + free NSE Bhavcopy/corporate-action/NIFTY-constituent archives (`>= 5` years / `>= 1,250` trading days).

### Stage 1 — OHLCV-First, Zero-LLM Deterministic MVP *(Committed Scope — `~28–38` Person-Days)*

| PR | Effort | Dependencies | Exact File Allowlist (`Create` / `Modify` / `Delete`) & Scope | Acceptance Gate |
|---|---|---|---|---|
| **PR-1: Core P0/P1 Codebase & Container Fixes** | `3–4d` | Phase 0 | **Modify:** `app/config.py`, `app/models.py`, `app/adapters.py`, `app/kite_auth.py`, `app/state_manager.py`, `app/candle_engine.py`, `app/service.py`, `app/main.py`, `requirements.txt`, `pyproject.toml`, `Dockerfile`, `docker-compose.yml`, `start.sh`, `.env.example`, `AGENTS.md`, `tests/test_market_data.py`. **Create:** `.dockerignore`. **Delete:** `apps/api/__init__.py`, `apps/market_data/__init__.py`. Fix `P0-1`..`P0-9` & `P1-1`..`P1-6` (`tzdata`, `kiteconnect>=5.2.2`, `lifespan`, Fernet Redis session, bearer auth, `clock` injection). | All updated baseline + new unit tests pass (`pytest -q`); Docker builds clean with non-root user & `tzdata`. |
| **PR-2: Schema Migration & Pooled Harness Store** | `3–4d` | PR-1 | **Create:** `storage/postgres/001_phase1_mvp.sql` (per [09 §3](./09-database-schema-and-adr.md#3-target-postgresql-schema-specification-deliverable-5)). **Modify:** `storage/postgres/schema.sql`, `app/storage.py` (add `PostgresHarnessStore` w/ `psycopg_pool` + `COPY`), `tests/test_storage.py`. | Idempotent schema migration on fresh & existing DB; `test_postgres_candle_store_executes_upsert` preserved; `positions`/`fills`/`roundtrip_trades`/`corporate_actions`/`universe_membership` tested. |
| **PR-3: 5+ Year Licensed Data Loader & `08:30` Sync** | `3–4d` | PR-2 | **Modify:** `scripts/backfill.py` (vendor CSV/Parquet loader + `corporate_actions` + `universe_membership` + `<= 3 req/s` Kite session helper + daily `08:30 IST` `/instruments` sync). **Create:** `tests/test_backfill.py`. | `>= 5` years (`>= 1,250d`) OHLCV (`RAW` + `ADJUSTED`), `market_holidays`, and historical NIFTY constituents loaded and verified. |
| **PR-4: 2026 NSE `SessionFSM`, Tick Grid & Cost Engine** | `3–4d` | PR-2 | **Create:** `app/sim/__init__.py`, `app/sim/session_fsm.py`, `app/sim/tick_size.py`, `app/sim/costs.py`, `tests/test_sim_costs.py`. | Exact `₹26.57`/`₹26.32` (`₹25k` MIS), `₹82.68` (`₹1L` MIS), `₹70.96`/`₹70.97` (`₹25k` CNC), `reconcile_same_day_cnc`, and Aug–Dec 2026 CAS replay verified. |
| **PR-5: Harness Core, OHLCV `FeatureEngine` & `SimulatedBroker`** | `5–7d` | PR-3, PR-4 | **Create:** `app/harness/__init__.py`, `app/harness/clock.py`, `app/harness/events.py`, `app/harness/feeds.py`, `app/harness/features.py` (OHLCV `v1_ohlcv`), `app/harness/genome.py`, `app/harness/ledger.py`, `app/sim/broker_sim.py`, `tests/test_simulator.py`. | Bit-identical `SimClock` determinism; zero same-tick lookahead; pessimistic SL-before-TP tie-break; LC refusal; partial-fill reserve adjustment. |
| **PR-6: 10-Layer `RiskGovernor`, Validation Suite & Baseline Alpha Benchmark** | `6–8d` | PR-5 | **Create:** `app/risk/__init__.py`, `app/risk/limits.py`, `app/risk/governor.py`, `app/risk/kill_switch.py`, `app/harness/runner.py`, `app/validation/__init__.py`, `app/validation/cv.py`, `app/validation/stats.py`, `app/validation/stress.py`, `app/routes/harness_routes.py`, `app/routes/risk_routes.py`, `tests/test_risk_governor.py`, `tests/test_validation.py`. | 10,000-draw `Hypothesis` zero-debt fuzz passes; OCO Cancel-Before-Flatten verified; 3–5 simple OHLCV baselines (`MIS` vs `CNC`) benchmarked across 5+ yr CPCV/WFO/DSR/PBO/SPA. |
| **PR-7: Mode 3 Ephemeral Shadow, Promotion Evaluator & 4-Lock `KiteLiveBroker`** | `5–7d` | PR-6 | **Create:** `app/harness/promotion.py`, `app/execution/__init__.py`, `app/execution/broker_kite.py`, `app/routes/live_routes.py`, `tests/test_live_gate.py`. | EOD raw-tick purge verified; `sandbox.kite.trade` dry-run passes; 4-lock guard & Dual-View reconciliation (`BrokerMarginMirror` + grace + `HARD_HALT`) verified; `LIVE_TRADING_ENABLED=false` default. |

**Hard MVP Go/No-Go Alpha Gate (Before Stage 2 or Live Capital):**
1. At least one OHLCV rule baseline clears **all 7 statistical stages** (`CPCV median Sharpe >= 1.2` under `1.5×` stress, `0` losing paths, `WFE >= 0.50`, `DSR >= 0.95` with `MinTRL`, `PBO < 0.20`, `p_SPA < 0.05`) on 5+ year survivorship-free data, AND clears Mode 3 live-tick shadow parity (`>= 20` sessions, `>= 50` trades, `phi_slip <= 1.35×`, `0` breaches).
2. **Stage 2 Unlock Rule (`ADR-008`)**: Do **not** start PR-8..PR-15 unless MVP clears Gate 1 AND active capital reaches `>= ₹15L–₹25L+` (keeping any Stage 2 data/LLM burn `<= 0.15%/mo` of active capital).

### Stage 2 — Conditional Future Expansion *(Uncommitted Until MVP Gate Passes)*
- **PR-8 (`4–5d`)**: Loop 1 ML (`app/ml/{labels.py, regime.py, meta_labeler.py}` — single calibrated LightGBM/ONNX Meta-Labeler + 6-state Regime/Vol on OHLCV; verify incremental OOS lift over PR-6 baselines).
- **PR-9 (`4–5d`)**: Dual-Protocol `ModelRouter` (`app/llm/{schemas.py, cache.py, router.py, providers/}`, `app/routes/llm_routes.py`, `storage/postgres/002_stage2_prism_qd.sql`, `REPLAY_STRICT` CI determinism).
- **PR-10 (`3–4d`)**: Event-Driven Tier-2 Fail-Open Supervisory Veto + PIT Corporate-Announcement Feed.
- **PR-11 (`4–5d`)**: `StrategyGenome` AST Mutators & `pyribs`/`cma` MAP-Elites Archive (`app/evolution/{archive.py, workers.py, fitness.py, prism_qd.py}`).
- **PR-12 (`4–5d`)**: Mode 2 Shared-`mmap` `ProcessPoolExecutor` Multi-Bot Arena (`app/harness/runner.py`, `app/sim/synthetic.py` stress tool).
- **PR-13 (`4–5d`)**: Tier-B L2 Execution Micro-Controller (`app/ml/ofi.py` + `v2_ohlcv_l2`, unlocked ONLY after `>= 6–12` months of licensed L2 depth exists).
- **PR-14–PR-15 (`6–8d`)**: Multi-Elite Mode 4 Portfolio Allocation + Optional `ML-Stage 2` Offline IQL Exit/Sizing & GRPO SLM Hooks (`>= 50,000` shadow trades / `>= ₹50L+` AUM).
