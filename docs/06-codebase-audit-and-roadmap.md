# Codebase Audit, Target Contracts & Phase 1–5 Roadmap

> **Audit Baseline:** `/home/antigravity/endse/Trading-bot` (Day 1 Market-Data PoC, verified line-by-line against `HEAD` `9e8a264` and `pytest -q`: **10/10 tests passing**).
> **Purpose:** Document every P0/P1 defect and architectural gap in the existing Day 1 code, define zero-breakage remediation strategies that preserve all 10 baseline tests, lock the target `app/` module layout, REST contracts, and Redis keyspace, and specify the Phase 1–5 implementation PR roadmap.

---

## 1. Existing Repository Inventory

Every tracked source, config, schema, script, and test file in the repository was inspected directly:

| Component | File | Lines | Current Role & Status |
|---|---|---:|---|
| FastAPI App | [`app/main.py`](../app/main.py) | 109 | Exposes 8 Day 1 routes; global singletons; deprecated `@app.on_event("startup")`; blocks on sync DB writes in `POST /tick` |
| Configuration | [`app/config.py`](../app/config.py) | 31 | Static `@dataclass` `Settings` with 10 NIFTY large-caps; does **not** load `.env` or `os.environ` |
| Domain Models | [`app/models.py`](../app/models.py) | 45 | Pydantic `Tick`, `MarketState`, `Candle`; lacks `volume_delta`, depth `orders` count, VWAP/OI/OHLC, and circuit bands |
| Broker Adapters | [`app/adapters.py`](../app/adapters.py) | 172 | `MarketDataAdapter`, `KiteMarketDataAdapter`, `MockZerodhaAdapter`; string subscription bug & naive timestamps |
| Auth Client | [`app/kite_auth.py`](../app/kite_auth.py) | 75 | `KiteAuthClient` OAuth helper; silent mock fallback on errors; leaks `api_secret` into session dict |
| State Manager | [`app/state_manager.py`](../app/state_manager.py) | 68 | `MarketStateManager` with `RLock`; contains `> 7 days = FRESH` test hack & naive-datetime crash |
| Candle Engine | [`app/candle_engine.py`](../app/candle_engine.py) | 89 | `CandleAggregator` (`1m`/`5m`/`15m`); sums cumulative volume per tick; unbounded RAM; no closed-bar emission |
| Storage | [`app/storage.py`](../app/storage.py) | 142 | `RedisStateStore` (no TTL) + `PostgresCandleStore` (unpooled `psycopg.connect` per candle; false `True` if `psycopg is None`) |
| Service Wrapper | [`app/service.py`](../app/service.py) | 37 | `MarketDataService` class combining adapter, state manager, and aggregator; **completely unused** by `app/main.py` |
| Placeholder Pkg | [`apps/api/__init__.py`](../apps/api/__init__.py), [`apps/market_data/__init__.py`](../apps/market_data/__init__.py) | 2 | Unused empty placeholder packages creating structural ambiguity vs `app/` |
| Backfill Script | [`scripts/backfill.py`](../scripts/backfill.py) | 34 | Hardcoded 10-tick `RELIANCE` sample generator printing to stdout; no Kite Historical API client |
| DB Schema | [`storage/postgres/schema.sql`](../storage/postgres/schema.sql) | 355 | Originally 72 lines (6 Day 1 tables); now extended idempotently with candle indexes + 11 PRISM-QD/Harness/Risk tables |
| Tests | [`tests/test_market_data.py`](../tests/test_market_data.py), [`tests/test_storage.py`](../tests/test_storage.py) | 272 | 10 unit/API tests (8 market-data + 2 storage); all pass today, with 3 subtle mock/test-coupling traps noted below |
| Packaging & Env | [`requirements.txt`](../requirements.txt), [`pyproject.toml`](../pyproject.toml), [`.env.example`](../.env.example), [`docker-compose.yml`](../docker-compose.yml), [`Dockerfile`](../Dockerfile), [`start.sh`](../start.sh) | — | Pins outdated `kiteconnect==5.0.0`; Redis 7 + Postgres 16 Compose services; no `.gitignore` existed prior to this blueprint |

---

## 2. Critical Bugs & Gaps (8 P0 + 5 P1) with Zero-Breakage Fixes

### 2.1 P0 Defects (Crash, Data Corruption, Secret Exposure, or April 2026 Compliance Failure)

| ID | Defect & Exact Location | Production Impact | Zero-Breakage Fix Strategy (Preserving All 10 Existing Tests) |
|---|---|---|---|
| **P0-1** | **Cumulative Day Volume Summed Per Tick**<br>[`app/candle_engine.py#L62`](../app/candle_engine.py#L62), [`#L72`](../app/candle_engine.py#L72); [`app/adapters.py#L122`](../app/adapters.py#L122) | `normalize_tick()` maps Kite's cumulative intraday `volume_traded` into `Tick.volume`, and `CandleAggregator.apply_tick()` runs `candle.volume += tick.volume` on every ~1 Hz tick — inflating `1m`/`5m`/`15m` volumes by **60×–10,000×** and corrupting VWAP/volume-weighted features. | Keep `CandleAggregator(..., volume_mode="delta")` as the default so [`test_candle_aggregator_rolls_up_minute_candles`](../tests/test_market_data.py#L46-L73) (`volume=10+offset`) stays green. Add optional `volume_delta: int \| None = None` on `Tick` and track per-symbol `(trading_day, last_cum_volume)` in the live Kite normalizer / `volume_mode="cumulative"` aggregator to accumulate `max(0, V_t - V_{t-1})`. |
| **P0-2** | **WebSocket Subscribes to String Symbols Instead of Integer Tokens**<br>[`app/adapters.py#L74-L78`](../app/adapters.py#L74-L78), [`#L92-L101`](../app/adapters.py#L92-L101) | `_on_connect()` passes `list(self.symbol_names)` (`["RELIANCE", ...]`) to `ws.subscribe(...)` and `ws.set_mode(ws.MODE_FULL, ...)`. `KiteTicker` requires `list[int]` `instrument_token`s and fails on strings. Meanwhile `subscribe()` uses an `O(N^2)` lookup, fails before WS connect, and forgets `set_mode(MODE_FULL)`. | Build an `O(1)` reverse map `self._symbol_to_token = {sym.upper(): tok for tok, sym in self.instrument_lookup.items()}` at init. Resolve `tokens = [self._symbol_to_token[s.upper()] for s in self.symbol_names if ...]` inside both `_on_connect()` and `subscribe()`, call `ws.subscribe(tokens)` + `ws.set_mode(ws.MODE_FULL, tokens)` only when connected, and retain `self.symbol_names` so pre-connect calls apply automatically on connect. |
| **P0-3** | **Deadly `> 7 Days Old = FRESH` Bypass**<br>[`app/state_manager.py#L54-L55`](../app/state_manager.py#L54-L55); [`tests/test_market_data.py#L21-L22`](../tests/test_market_data.py#L21-L22) | `if dt < now - timedelta(days=7): return "FRESH"` was added so `2024-01-02` unit-test ticks report `"FRESH"`. In live trading, a week-old dead feed reports `"FRESH"` and bypasses `RiskGovernor` staleness halts! | Add `clock: Callable[[], datetime] \| None = None` to `MarketStateManager.__init__()` (defaulting to `lambda: datetime.now(timezone.utc)`). **Critical test coupling:** [`test_market_state_manager_tracks_latest_tick`](../tests/test_market_data.py#L20-L44) calls `MarketStateManager()` with no args and a `2024-01-02` tick; update that test in PR-1 to inject `clock=lambda: ts` at the exact same time the 7-day bypass is removed. |
| **P0-4** | **Naive vs. Aware Datetime `TypeError` Crash on First Live Tick**<br>[`app/adapters.py#L109`](../app/adapters.py#L109), [`#L123`](../app/adapters.py#L123); [`app/state_manager.py#L52-L53`](../app/state_manager.py#L52-L53) | `pykiteconnect` `KiteTicker` decodes `exchange_timestamp` and `last_trade_time` as **timezone-naive `datetime`s** (IST). `normalize_tick()` returns them unchanged, and `_status_for_tick()` computes `datetime.now(timezone.utc) - dt`, raising `TypeError: can't subtract offset-naive and offset-aware datetimes`. | Add a helper `_ensure_utc(dt: datetime) -> datetime` (interpreting naive Kite timestamps as `ZoneInfo("Asia/Kolkata")` and converting `.astimezone(timezone.utc)`). Normalize in both `KiteMarketDataAdapter.normalize_tick()` and defensively at the top of `MarketStateManager._status_for_tick()`. |
| **P0-5** | **Outdated `kiteconnect==5.0.0` Breaks 1 April 2026 SEBI Order Compliance**<br>[`requirements.txt#L8`](../requirements.txt#L8); [`pyproject.toml#L15`](../pyproject.toml#L15) | `5.0.0` (Oct 2023) lacks `market_protection` (`v5.1.0`, **mandatory since 1 Apr 2026** under `NSE/MSD/67753` because naked `MARKET`/`SL-M` orders are rejected), `place_autoslice_order` (`v5.2.0`), and `algo_id` (`v5.2.1`). | Upgrade to `kiteconnect>=5.2.2` in both `requirements.txt` and `pyproject.toml`. Enforce collared `LIMIT` orders by default (`KiteLiveBroker` in Phase 5) and require `market_protection=-1` (auto) or explicit `%` whenever any protective market/exit order is placed. |
| **P0-6** | **Zero Environment Variable / `.env` Loading**<br>[`app/config.py#L7-L31`](../app/config.py#L7-L31); [`.env.example#L1-L4`](../.env.example#L1-L4) | `Settings` is a plain `@dataclass` with empty Kite creds and hardcoded `localhost` / `tradingbot` defaults. `.env` and container environment variables (`REDIS_URL`, `POSTGRES_URL`, `STALE_THRESHOLD_SECONDS`, `INSTRUMENTS`) are completely ignored at runtime. | Add `Settings.from_env()` (or migrate to `pydantic-settings` `BaseSettings` while preserving every field name and default value so `Settings()` still works identically in tests). Parse `INSTRUMENTS` CSV into a stripped uppercase list, add `HarnessSettings`, and keep `HardRiskLimits` loaded from immutable server constants/env (never from genomes/LLMs). |
| **P0-7** | **Unpooled DB Connect-Per-Tick & Blocking Sync Writes in `POST /tick`**<br>[`app/storage.py#L60-L66`](../app/storage.py#L60-L66), [`#L100-L142`](../app/storage.py#L100-L142); [`app/main.py#L102-L109`](../app/main.py#L102-L109) | `PostgresCandleStore.save_candle()` opens & closes a brand-new TCP + Postgres auth session on every call, and `save_many()` loops `save_candle()`. `POST /tick` runs 3 sync writes per tick (`30 TCP connects/sec` for 10 symbols) directly on the HTTP handler. | **Critical test coupling:** [`test_postgres_candle_store_executes_upsert`](../tests/test_storage.py#L59-L85) monkeypatches `app.storage.psycopg.connect` and asserts `connect_timeout` is passed! Keep `PostgresCandleStore` backward-compatible for Day 1 tests, and add `PostgresHarnessStore` backed by `psycopg_pool.ConnectionPool` + batched `executemany`/`COPY`, flushing only finalized candles (or async background queues) off the tick/HTTP path. |
| **P0-8** | **Broken Kite Auth, Secret Exposure, Silent Mock Downgrade & No `06:00 IST` Recovery**<br>[`app/kite_auth.py#L17-L75`](../app/kite_auth.py#L17-L75); [`app/main.py#L33-L59`](../app/main.py#L33-L59) | `exchange_request_token()` catches `Exception` and silently returns `"demo_access_token"` / `"mode":"mock"`, reads nonexistent `data.get("user")`, embeds `api_secret` in the returned dict, leaks `access_token` in `/auth/callback` HTTP JSON, holds sessions only in volatile RAM, never starts `KiteMarketDataAdapter`, and ignores Kite's `06:00 IST` daily token flush (`TokenException`). | **Critical test coupling:** [`test_kite_auth_url_and_session_exchange`](../tests/test_market_data.py#L161-L176) calls `exchange_request_token("abc123")` with `"demo_key"`/`"demo_secret"` and expects a non-empty `access_token`, and checks `redirect_uri` in `login_url()`. Gate mock fallback explicitly behind `allow_mock_auth=True` (default `False` in prod, `True` in explicit dev/test mode), strip `api_secret` and `access_token` from HTTP JSON responses, extract real `user_id`/`user_name`, persist session securely in Redis with TTL until next `05:55 IST`, and add `TokenException` alert + re-auth workflow. |

---

### 2.2 P1 Reliability, Microstructure & Schema Gaps

| ID | Gap & Exact Location | Impact | Zero-Breakage Fix Strategy |
|---|---|---|---|
| **P1-1** | **Single `root` for REST & WebSocket + Sandbox URL Quirks**<br>[`app/adapters.py#L32`](../app/adapters.py#L32), [`#L50`](../app/adapters.py#L50), [`#L55-L58`](../app/adapters.py#L55-L58) | `KiteConnect` expects `https://...` (`https://sandbox.kite.trade` with `/oms` prefix) whereas `KiteTicker` expects `wss://...` (`wss://ws-sandbox.kite.trade` + `&user_id=<id>`). Passing one `root` breaks sandbox/custom endpoints. | Split optional `rest_root: str \| None = None` and `ws_root: str \| None = None` (keeping `root` as legacy fallback) plus `sandbox_mode: bool = False` in `KiteMarketDataAdapter`. |
| **P1-2** | **Twisted Reactor Blocking, Silent WS Callbacks & Missing `MODE_FULL` Fields**<br>[`app/adapters.py#L64-L90`](../app/adapters.py#L64-L90), [`#L103-L130`](../app/adapters.py#L103-L130), [`#L158-L160`](../app/adapters.py#L158-L160) | `_on_ticks` executes inline on Twisted reactor thread; `_on_close`/`_on_error` return `None` silently; missing `on_reconnect`/`on_noreconnect`/`on_order_update`; line 107 calls `.upper()` on non-strings (`AttributeError`); checks `"total_volume_traded"` before `"volume_traded"`; drops `orders` count, `buy_quantity`/`sell_quantity`, `average_traded_price`, `ohlc`, `oi`, and circuit bands; keeps `(0.0, 0)` placeholder depth levels on circuit lock; `MockZerodhaAdapter` uses salted `hash(symbol)`. | Enqueue raw ticks onto a bounded `queue.Queue`/`asyncio.Queue` from `_on_ticks`; wire structured logging + `FEED_HEALTH` events on WS lifecycle & `on_order_update`; fix line 106–107 `str(symbol).upper()`; check `"volume_traded"` first with fallback to `"total_volume_traded"` (preserving [`test_kite_tick_normalization`](../tests/test_market_data.py#L132-L158)); filter `price > 0 and qty > 0` depth levels; add optional defaulted fields on [`Tick` and `MarketState`](../app/models.py#L9-L32); use `zlib.crc32` in `MockZerodhaAdapter`. |
| **P1-3** | **Circuit-Lock Bid/Ask Masking, Lock-Unsafe State & Ignored Threshold**<br>[`app/state_manager.py#L18`](../app/state_manager.py#L18), [`#L32-L33`](../app/state_manager.py#L32-L33), [`#L37`](../app/state_manager.py#L37), [`#L40-L68`](../app/state_manager.py#L40-L68); [`app/main.py#L16`](../app/main.py#L16) | `tick.bid or state.bid` retains stale non-zero bid/ask when a stock locks at Lower/Upper Circuit (`0.0`); `apply_tick` keys without `.upper()`; `get_state()`/`all_states()` return live mutable objects outside `RLock`; `main.py` omits `stale_threshold_seconds=settings.stale_threshold_seconds`. | Use `tick.bid if tick.bid is not None else state.bid`; normalize `symbol = tick.symbol.upper()`; return `state.model_copy(deep=True)` inside `RLock`; wire `settings.stale_threshold_seconds` in `app/main.py`. |
| **P1-4** | **Candle Repainting, Unbounded RAM, IST Bucketing & `instrument_token=0`**<br>[`app/candle_engine.py#L14-L43`](../app/candle_engine.py#L14-L43), [`#L45-L75`](../app/candle_engine.py#L45-L75) | `self._candles` grows without eviction; open forming bars are indistinguishable from finalized closed bars (causing lookahead/repainting); naive minute modulo breaks on `60m`/`1d` NSE sessions (`09:15 IST`) and ingests pre-open/CAS ticks; `build_candle()` hardcodes `instrument_token=0` colliding with Postgres `UNIQUE (instrument_token, timeframe, ts)`. | Separate `forming_candle` from `closed_candles` (emit `BAR_CLOSE` events only when a bucket advances or session closes); bound RAM with per-`(symbol, timeframe)` `deque(maxlen=2000)`; bucket in `Asia/Kolkata` and route pre-open/CAS ticks per `SessionFSM`; accept optional `instrument_token` in `build_candle()` with `0` default. |
| **P1-5** | **Storage, Schema, Dead Modules & Dummy Backfill Defects**<br>[`storage/postgres/schema.sql#L1-L7`](../storage/postgres/schema.sql#L1-L7), [`app/storage.py#L36-L53`](../app/storage.py#L36-L53), [`#L97-L102`](../app/storage.py#L97-L102), [`app/main.py#L88-L99`](../app/main.py#L88-L99), [`app/service.py`](../app/service.py), [`scripts/backfill.py`](../scripts/backfill.py), [`apps/`](../apps/api/__init__.py) | `RedisStateStore.set_state` has no TTL and `get_state` lacks `try/except`; `PostgresCandleStore` returns `True` when `psycopg is None` and interpolates `f"candles_{timeframe}"`; `GET /candles/{symbol}` ignores Postgres & hardcodes `2024-01-01`; `@app.on_event("startup")` is deprecated; `POST /tick` is unauthenticated; `app/service.py` and `apps/` are unused; `scripts/backfill.py` is a hardcoded 10-tick stub; `instruments` lacks `tick_size` & `(exchange, symbol)` uniqueness. | **Critical test coupling:** [`FakeRedisClient.set(self, key, value)`](../tests/test_storage.py#L12-L14) accepts only 2 args (`key, value`) — pass `ex=ttl_seconds` ONLY when `ttl_seconds is not None` (preserving default `None` for Day 1 callers while prod callers pass TTL). Validate `_table_name()` against `{"1m", "5m", "15m"}`; migrate `@app.on_event("startup")` to FastAPI `lifespan`; retire empty `apps/` and wire `app/service.py`; replace `scripts/backfill.py` with chunked Kite Historical API (`<= 3 req/s`) + daily `08:30 IST` `/instruments` CSV sync. |

---

## 3. PostgreSQL Schema Evolution & P1 `instruments` Migration Note

The updated [`storage/postgres/schema.sql`](../storage/postgres/schema.sql) preserves all 6 existing Day 1 tables completely intact (`instruments`, `market_sessions`, `candles_1m`, `candles_5m`, `candles_15m`, `data_quality_events`) and idempotently (`IF NOT EXISTS`) appends:
- Missing `(symbol, ts DESC)` query indexes on `candles_1m`, `candles_5m`, and `candles_15m`.
- All **11 PRISM-QD / Harness / Risk tables** ordered in **strict topological foreign-key order**: `market_holidays` -> `genomes` -> `runs` -> `virtual_portfolios` (with DB-level `CHECK (cash >= 0)` and `CHECK (equity >= 0)`) -> `llm_decisions` (supporting both harness tiers and deterministic replay cache keys) -> `generation_lineage` (`llm_decision_id BIGINT REFERENCES llm_decisions(id)`) -> `simulated_orders` -> `trades` -> `daily_pnl` -> `risk_events` -> `promotion_proofs`.

> [!NOTE]
> **Deferred P1 `instruments` Migration (Zero-Breakage):** Existing [`instruments`](../storage/postgres/schema.sql#L1-L7) uses `instrument_token BIGINT PRIMARY KEY` and `symbol TEXT NOT NULL UNIQUE`, which works for the 10 NSE equity symbols today but violates Kite's `(exchange, tradingsymbol)` keying rule across NSE/BSE or expired F&O tokens and omits NSE's monthly price-tiered `tick_size`. In **Phase 1 (PR-2)**, apply an additive `ALTER TABLE instruments` migration adding `segment TEXT`, `instrument_type TEXT`, `tick_size NUMERIC(10, 4) NOT NULL DEFAULT 0.05`, `expiry DATE`, `strike NUMERIC(12, 2)`, and `last_synced_at TIMESTAMPTZ`, plus replacing `UNIQUE (symbol)` with `UNIQUE (exchange, symbol)` once `/instruments` daily sync lands.

---

## 4. Target `app/` Module Layout

All new runtime code lives under `app/` (retiring the unused `apps/api` and `apps/market_data` stubs in Phase 1). Unimplemented target modules below are shown in backticks:

```text
app/
├── main.py                      # FastAPI lifespan, existing 8 routes (preserved) + /harness/* router mounts
├── config.py                    # Settings.from_env(), HarnessSettings, immutable HardRiskLimits
├── models.py                    # Tick, MarketState, Candle (+ optional L2 depth orders, circuits, volume_delta)
├── adapters.py                  # Fixed KiteMarketDataAdapter (token sub, UTC norm, MODE_FULL, sandbox roots)
├── kite_auth.py                 # KiteAuthClient (explicit mock gate, Redis-persisted session, 06:00 IST handling)
├── state_manager.py             # MarketStateManager (injected Clock, immutable deep copies, circuit 0.0 handling)
├── candle_engine.py             # CandleAggregator (delta volume mode, closed BAR_CLOSE emission, bounded RAM, IST)
├── service.py                   # Wired MarketDataService (shared tick ingestion + Parquet L2 recorder)
├── storage.py                   # Backward-compat PostgresCandleStore/RedisStateStore + pooled PostgresHarnessStore
│
├── sim/                         # NSE Market Microstructure & Cost Simulator (Phase 2)
│   ├── session_fsm.py           # 2026 NSE SessionFSM (Sep-2026 Pre-Open, Dec-2026 CAS, 15:15 MIS, holidays)
│   ├── tick_size.py             # Apr-2025/2026 NSE price-tiered tick quantization (<₹250: 0.01 ... >₹20k: 5.00)
│   ├── costs.py                 # CostModel Protocol + ZerodhaNSECostModel (post-Apr 2026 STT/GST/DP + stress mult)
│   ├── broker_sim.py            # SimulatedBroker (5-level L2 sweep, 35% cap, min-heap latency, FIFO queue, LC lock)
│   └── broker_kite.py           # KiteLiveBroker (HARD-DISABLED; 4-lock gate, pykiteconnect >= 5.2.2, 15s reconcile)
│
├── risk/                        # Non-Bypassable Capital-Preservation Engine (Phase 2)
│   ├── limits.py                # Immutable HardRiskLimits (genomes/LLMs can ONLY tighten, never widen)
│   ├── governor.py              # 10-layer deterministic RiskGovernor + +0.5R breakeven lock + ATR trail + time-stop
│   └── kill_switch.py           # Global Redis/in-process emergency flatten & halt controller
│
├── harness/                     # Unified Event-Driven Harness across Modes 1–4 (Phase 2 & Phase 4)
│   ├── clock.py                 # Clock Protocol: SimClock, WallClock
│   ├── events.py                # MarketEvent, OrderIntent, ApprovedOrder, FillEvent, RiskDecision
│   ├── feeds.py                 # HistoricalBarFeed, HistoricalTickFeed, KiteLiveFeed, ArenaBusFeed
│   ├── features.py              # Shared FeatureEngine (OHLCV, ATR, VWAP, OBI-1/5, micro-price, OFI)
│   ├── genome.py                # StrategyGenome (<= 10 numeric genes, AST depth <= 3) + CompiledPolicy DSL
│   ├── ledger.py                # Double-entry PortfolioLedger (Decimal/paise, atomic cash+fee+₹500 lock)
│   ├── runner.py                # Unified HarnessRunner (Modes 1–4) + ProcessPool mmap arena sharding
│   └── promotion.py             # PromotionProofEvaluator (15–20d shadow, >= 50 trades, DSR/CPCV) + LiveUnlockGuard
│
├── llm/                         # 3-Tier Compile-Don't-Prompt ModelRouter & Replay Cache (Phase 3)
│   ├── schemas.py               # StructuredGenRequest, DecisionRequest/Answer, DailyRegimePlaybook, RegimeOverlay
│   ├── cache.py                 # Content-addressed replay cache + Postgres llm_decisions (LIVE_RECORD / REPLAY_STRICT)
│   ├── router.py                # Dual-protocol ModelRouter (PIT guard, circuit breakers, spend governor)
│   └── providers/
│       ├── anthropic.py         # Opus 5.5, Fable 5.2 (public sibling of restricted Mythos 5.2), Haiku 5.5
│       ├── openai_compat.py     # GPT-6.2 Sol, GPT-6 Luna, Cerebras, Groq, OpenRouter, local vLLM/SGLang
│       ├── gemini.py            # Gemini 4 Carbon/Hydrogen, 3.5 Flash-Lite, Gemini Decision 2
│       └── jev.py               # TypeSafe Jev 1.16.0 pinned adapter + DecisionToGenFallbackAdapter
│
├── ml/                          # Loop 1 Predictive World Models (Phase 3)
│   ├── labels.py                # Cost-adjusted Triple-Barrier labels (>= 3.0× RT cost) + sample uniqueness
│   ├── regime.py                # 6-state Regime & Parkinson Volatility forecaster (HMM + LightGBM -> ONNX)
│   ├── ofi.py                   # L2 OBI, micro-price & OFI drift estimator
│   └── meta_labeler.py          # Calibrated LightGBM/ONNX Meta-Labeler (q_t = P(net_win), isotonic calibration)
│
├── evolution/                   # Loop 2 PRISM-QD Engine (Phase 4)
│   ├── archive.py               # MAP-Elites / CMA-MAE archive (Regime × Horizon × Turnover + CASH_ONLY sentinel)
│   ├── workers.py               # Isolated Explorer (LLM), Connector (LLM), Exploiter (CMA-ES/CMA-MAE)
│   └── fitness.py               # Hard disqualifiers + Pareto & Plateau-Adjusted GT-Score + Postgres trial ledger
│
├── validation/                  # 7-Stage Anti-Overfitting Pipeline (Phase 4)
│   ├── cv.py                    # Purged & Embargoed K-Fold, CPCV (N=10, k=2 -> 9 paths), Anchored WFO + Holdout Vault
│   ├── stats.py                 # Per-period DSR (ONC clustering), CSCV PBO, Hansen SPA, Romano-Wolf, Circular Shift
│   └── stress.py                # 1,000-draw MC stress (latency, 2× slippage, passive dropout, ±10% plateau, NSE shocks)
│
└── routes/                      # Additive FastAPI Routers (Phase 2–5)
    ├── harness_routes.py        # /harness/runs, /harness/arena/*, /harness/genomes/*, /harness/portfolios/*
    ├── llm_routes.py            # /harness/llm/decisions, /harness/regime/overlay
    ├── risk_routes.py           # /harness/risk/*
    └── live_routes.py           # /harness/live/* (4-lock gated; hard-disabled by default)
```

---

## 5. Additive FastAPI REST Contracts

All **8 existing Day 1 endpoints** (`GET /health`, `GET /auth/login`, `GET /auth/callback`, `GET /market/{symbol}`, `GET /status/data`, `GET /status/instruments`, `GET /candles/{symbol}`, `POST /tick`) remain intact (with additive optional query params like `start`, `end`, `limit` on `GET /candles/{symbol}` and bearer/internal guard options on `POST /tick`). New endpoints mount under `/harness`:

| Group | Method & Path | Purpose & Key Contract |
|---|---|---|
| **Runs & Arena** | `POST /harness/runs` | Launch `BACKTEST`, `ARENA`, or `PAPER_LIVE` run (rejects `LIVE` unless 4-lock gate armed) |
| | `GET /harness/runs`, `GET /harness/runs/{run_id}` | List runs or inspect run status, seed, `HardRiskLimits` snapshot, and summary metrics |
| | `POST /harness/runs/{run_id}/stop` | Gracefully stop a running backtest, arena, or paper-live session |
| | `GET /harness/arena/{run_id}/leaderboard?top=25` | Return top-N `virtual_portfolios` ranked by risk-adjusted fitness from Redis ZSET / Postgres |
| **Genomes & Validation** | `GET /harness/genomes`, `GET /harness/genomes/{genome_id}` | List or inspect `StrategyGenome` JSON, status, generation, and archive cell |
| | `GET /harness/genomes/{genome_id}/lineage` | Return full `generation_lineage` genealogy and parent mutation diffs |
| | `POST /harness/genomes/{genome_id}/evaluate-promotion` | Run 7-stage statistical gate + shadow checks and persist `promotion_proofs` record |
| **Portfolios & LLM** | `GET /harness/portfolios/{run_id}/{bot_id}` | Inspect cash, reserved cash, equity, HWM, CPPI floor, open positions, orders, trades, `daily_pnl` |
| | `GET /harness/llm/decisions?run_id=...` | Audit Tier-1/Tier-2 decisions, pinned model IDs, latencies, and token spend (`llm_decisions`) |
| | `GET /harness/regime/overlay` | Inspect active `RegimeOverlay` (`regime`, `long_veto`, `short_veto`, `risk_scale`, TTL remaining) |
| **Risk & Kill-Switch** | `GET /harness/risk/status` | Live `SessionFSM` phase, `harness:killswitch:global` state, active bot halts, and daily spend cap |
| | `GET /harness/risk/events?run_id=...&severity=...` | Query immutable `risk_events` audit log (`DEBT_INVARIANT`, `INSUFFICIENT_EDGE`, `DAILY_LOSS_HALT`, etc.) |
| | `POST /harness/risk/kill-switch` | `{action: "ACTIVATE" \| "RESET", reason}` — instant cancel-all, flatten MIS, and halt |
| **Live Gate (Off)** | `GET /harness/live/status` | Report all 4 lock states, active Canary ramp stage (`10%`/`25%`/`50%`/`100%`), and reconciliation lag |
| | `POST /harness/live/arm` | Validate `LIVE_TRADING_ENABLED=true`, valid `proof_id`, capital cap, and operator lease token |
| | `POST /harness/live/disarm` | Disarm live execution, flatten active MIS exposure, and fall back to Mode 3 Paper Shadow |

---

## 6. Complete Redis Keyspace

Redis stores ephemeral hot state and fail-safe control overlays with explicit TTLs (all authoritative financial records live in PostgreSQL):

| Key Pattern | Type | TTL Policy | Purpose & Fail-Safe Behavior |
|---|---|---|---|
| `market:{symbol}` *(existing)* | JSON String | `300s` (optional in legacy call) | Latest normalized `MarketState` snapshot per NSE symbol |
| `kite:session:active` | Encrypted JSON | Until next `05:55 IST` | Persisted Kite `access_token`, `user_id`, `login_ts` (never returned over HTTP) |
| `session:nse:state` | JSON String | `60s` | Current `SessionFSM` phase, `is_holiday`, `mis_allowed`, `next_transition_ts`, `circuit_halt` |
| `overlay:{symbol}` | JSON String | `180s`–`600s` | Tier-2 `RegimeOverlay` (`regime`, `long_veto`, `short_veto`, `confidence`, `risk_scale`); **expired = `FAIL_SAFE_HOLD`** |
| `harness:regime:latest` | JSON String | `180s` | Global market-wide Tier-2 supervisory snapshot (`regime`, `confidence`, `veto`, `valid_until`) |
| `active_genome:{regime}` | JSON String | `86400s` | Active promoted/shadow `genome_id` + threshold profile per MAP-Elites regime cell |
| `harness:run:{run_id}:status` | JSON String | `86400s` | Run heartbeat `{mode, status, progress_pct, active_bots, heartbeat_ts}` |
| `harness:arena:{run_id}:leaderboard` | Redis **ZSET** | `86400s` | Live arena ranking (`member=bot_id`, `score=risk_adjusted_fitness`) updated every `5s` |
| `harness:bot:{run_id}:{bot_id}:portfolio` | JSON String | `86400s` | Fast dashboard view of `{cash, reserved_cash, equity, hwm, floor, positions, net_pnl_today}` |
| `harness:bot:{run_id}:{bot_id}:risk` | JSON String | `86400s` | Bot risk status `{risk_state, daily_pnl_pct, drawdown_pct, consec_losses, cooldown_until}` |
| `harness:llm:spend:{YYYY-MM-DD}` | Hash / Float | `172800s` | Daily cumulative LLM spend counter in USD/INR enforcing hard Tier-1/Tier-2 budget caps |
| `harness:killswitch:global` | String + Hash | Persistent (`NO TTL`) | `"0"` or `"1"` + reason/actor metadata; checked atomically before **every** live order |
| `harness:live:unlock` | JSON String | `28800s` (`8h` max) | Time-bounded operator lease `{proof_id, genome_id, cap_inr, stage, armed_by}` required by `KiteLiveBroker` |

---

## 7. Phase 1–5 Implementation PR Roadmap

```mermaid
flowchart LR
    P1["Phase 1: Market Data & DB Fixes\n(PR-1 .. PR-3)"] --> P2["Phase 2: NSE Sim & Risk Engine\n(PR-4 .. PR-7)"]
    P2 --> P3["Phase 3: Loop 1 ML & ModelRouter\n(PR-8 .. PR-10)"]
    P3 --> P4["Phase 4: PRISM-QD & Shadow Arena\n(PR-11 .. PR-13)"]
    P4 --> P5["Phase 5: Promotion Gate & Live Canary\n(PR-14 .. PR-15)"]
```

| Phase | PRs | Concrete Scope & Deliverables | Exit / Acceptance Gate |
|---|---|---|---|
| **Phase 1: Market-Data & DB Foundation** | **PR-1** Core P0 Fixes<br>**PR-2** Storage, Schema & Instruments<br>**PR-3** Chunked Kite Backfill | Fix `P0-1`..`P0-8` & `P1-1`..`P1-5`: `Settings.from_env()`, UTC timestamps, token-based WS subscription, delta-volume `CandleAggregator` + closed `BAR_CLOSE` emission, `kiteconnect >= 5.2.2`, `lifespan`, pooled `PostgresHarnessStore`, additive `instruments` migration, real `scripts/backfill.py` (`<= 3 req/s`), `08:30 IST` `/instruments` sync, retire unused `apps/`. | All 10 baseline tests updated cleanly where coupled (`clock` injection on `2024-01-02` test) + new unit tests for delta volume, naive IST conversion, token subscription, and Postgres pool; `schema.sql` idempotent on fresh & existing DB; 200-day historical bars + daily `/instruments` synced. |
| **Phase 2: 2026 NSE Simulator & 10-Layer Risk Engine** | **PR-4** NSE SessionFSM & CostModel<br>**PR-5** L2 `SimulatedBroker` & `PortfolioLedger`<br>**PR-6** Immutable 10-Layer `RiskGovernor`<br>**PR-7** Mode 1 Backtest Runner & Routes | Implement Apr-2026 tick-size table, Sep-2026 Pre-Open + Dec-2026 CAS + `15:15 IST` MIS flatten + `market_holidays`, exact post-Apr 2026 `ZerodhaNSECostModel` (MIS `3.55 bps` floor, CNC `22.25 bps + ₹15.34 DP`, same-day CNC rule), 5-level `MODE_FULL` depth sweep (`35%` cap), min-heap latency (`50–500 ms`), FIFO passive queue, LC/UC locks, `Decimal` double-entry `PortfolioLedger` (`cash >= 0`), 10-layer `RiskGovernor` (`95%` CPPI, `-1.0%` daily / `-5%` DD halt, `+0.5R` BE lock, `>= 3.0×` cost edge), and `POST /harness/runs` (`BACKTEST`). | Zero-debt property-based tests (10,000 randomized order/fill/circuit sequences never violate `cash >= 0` or `equity >= 0`); pessimistic tie-break tests (SL-before-TP); MIS force-flatten tests at `15:15 IST`; exact Zerodha fee calculations verified against reference values (`₹26.57` @ ₹25k MIS, `₹82.68` @ ₹1L MIS, `₹237.82` @ ₹1L CNC). |
| **Phase 3: Loop 1 World Model & 3-Tier `ModelRouter`** | **PR-8** FeatureEngine, Labels & ONNX ML<br>**PR-9** Dual-Protocol `ModelRouter`<br>**PR-10** Tier-2 Async Supervisor | Build incremental `FeatureEngine` (OBI-1/5, micro-price, OFI, ATR, VWAP), Cost-Adjusted Triple-Barrier labeler, 6-state Regime+Vol ONNX model, Calibrated LightGBM/ONNX Meta-Labeler (`< 1 ms`), `ModelRouter` (`AnthropicAdapter`, `OpenAICompatAdapter`, `GeminiAdapter`, pinned `TypeSafeJevAdapter` `jev-1.16.0`), 4 deterministic replay modes (`LIVE_RECORD`, `REPLAY_STRICT`, `MOCK_DETERMINISTIC`, `SHADOW_COMPARE`), PIT anti-leakage guard, and async Tier-2 `RegimeOverlay` Redis publisher (`180s` TTL -> `FAIL_SAFE_HOLD`). | `REPLAY_STRICT` passes CI with zero outbound HTTP calls; PIT guard rejects future-dated contexts; Tier-1/Tier-2 failover & spend governor verified under fault injection; Meta-Labeler calibration (ECE/Brier) logged across Purged K-Fold CV. |
| **Phase 4: PRISM-QD Evolution & Live-Tick Shadow Arena** | **PR-11** `StrategyGenome` DSL & `MAP-Elites`<br>**PR-12** 7-Stage Validation Gate<br>**PR-13** Mode 2 Arena & Mode 3 Shadow Live | Implement bounded `StrategyGenome` (`<= 10` free numeric genes, AST depth `<= 3`, `CASH_ONLY` sentinel), isolated Explorer/Connector/Exploiter workers (`AlphaEvolve`/CMA-MAE style), cumulative `generation_lineage` trial ledger, full 7-stage statistical gate (Purged K-Fold, `N=10, k=2` CPCV, WFO `WFE >= 0.50` + Holdout Vault, per-period `DSR >= 0.95`, CSCV `PBO < 0.20`, Hansen `SPA p < 0.05` + Circular-Shift `p < 0.05`, 1,000-draw MC stress), shared-feature 50–500 bot Mode 2 Arena (`ProcessPool` mmap), and Mode 3 Live-Tick Shadow Paper + L2 Parquet capture. | 500-bot Arena sustains `< 5 ms` per tick fan-out; statistical suite verified on synthetic null strategies (`PBO >= 0.50` / `DSR < 0.50` rejected cleanly); Mode 3 runs full NSE session `09:00–15:45 IST` in AWS Mumbai `ap-south-1` with automated EOD Tier-1 post-mortem & evolution cycle. |
| **Phase 5: Promotion Proof Gate & Canary Live Execution** | **PR-14** Promotion Proof & `KiteLiveBroker`<br>**PR-15** Canary Ramp & Drift Demotion | Implement `PromotionProofEvaluator` (`>= 15–20` live shadow sessions, `>= 50` RT trades, `>= 2` vol regimes, `1.5×–2.0×` fee stress, `0` risk breaches, slippage drift `<= 1.35×–1.5×`), 4-lock `LiveUnlockGuard`, `KiteLiveBroker` (`pykiteconnect >= 5.2.2`, `market_protection`, `<= 5 OPS`, `15s` position/cash reconciliation halt), Canary ramp (`10% -> 25% -> 50% -> 100%`), CUSUM/Page-Hinkley live demotion, and Phase 2+ optional IQL exit sizing / GRPO SLM hooks. | Complete dry-run on `https://sandbox.kite.trade` (`/oms` + `LIMIT`-only); fault-injection tests confirm instant `HALT` on `qty != 0` or `cash > ₹10` reconciliation divergence; 4-lock verification rejects live arming when any single lock or `promotion_proofs` check is missing or expired. |
