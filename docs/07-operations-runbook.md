# 07 — Production Operations, Compliance & Incident Runbook

> **Document Suite**: [Documentation Hub](./README.md) · **Related**: [Market Microstructure, Kite & SEBI](./01-market-microstructure-kite-sebi.md) · [Multi-Model Architecture](./03-multi-model-architecture.md) · [Trading Harness & Simulator](./04-trading-harness-simulator.md) · [Risk Engine & Capital Preservation](./05-risk-engine-capital-preservation.md) · [Codebase Audit & Roadmap](./06-codebase-audit-and-roadmap.md)
>
> **Safety Posture**: **Mode 1–3 (Backtest / Arena / Live-Tick Paper Shadow) ONLY by default.** Mode 4 (`LIVE` capital execution) is **hard-disabled** (`LIVE_TRADING_ENABLED=false`) and cannot run unless all 4 simultaneous unlock locks and the automated `promotion_proofs` gate pass.

---

## 1. Operational Baseline & Harmonized Guardrails

This runbook governs day-to-day deployment, daily IST market operations, SEBI/NSE compliance maintenance, incident triage, emergency kill-switching, and Mode 4 Canary capital control for `Trading-bot`:

| Control Parameter | Harmonized Production Setting | Enforcing Component / Reference |
|---|---|---|
| **Target Mandate (D1)** | Long-only 1× cash-backed NSE Equity `MIS` (`5–15 RT/day`, `5m–30m` horizons) + optional `CNC` sleeve | `app/risk/limits.py` · [`app/config.py`](../app/config.py#L15-L28) |
| **Client Order Throttle** | **`<= 5 OPS`** (`<= 300 OPM`, `<= 4,000 orders/day`, strictly under Kite `10 OPS / 400 OPM / 5,000/day`) | `app/risk/governor.py` · [01-market-microstructure](./01-market-microstructure-kite-sebi.md#24-rest-rate-limits-order-quotas--historical-lookbacks) |
| **Capital Preservation (D2)** | `95%` ratcheting CPPI (`0.97` HWM lock), **`-1.0%` daily kill-switch**, `-3.0%` half-size / **`-5.0%` hard DD halt**, `+0.5R` breakeven lock, `>= 3.0×` RT cost edge gate | `app/risk/governor.py` · [05-risk-engine](./05-risk-engine-capital-preservation.md) |
| **MIS Flatten Cutoff** | `15:05 IST` `NO_NEW_MIS` · **`15:15 IST` Force-Flatten** · `15:20 IST` Pager Alarm *(10m/5m ahead of Zerodha `15:25 IST` `₹59` RMS square-off)* | `app/sim/session_fsm.py` · `session:nse:state` |
| **Broker Reconciliation** | Every **`15s`** + every WebSocket postback (`on_order_update`); **`qty != 0`** or **`cash > ₹10`** triggers `HALT` | `app/sim/broker_kite.py` |
| **Tier-2 LLM Fail-Safe** | `180s` Redis TTL on `harness:regime:latest` → timeout/outage degrades to `FAIL_SAFE_HOLD`; daily spend cap **`₹250/day`** *(nominal `~₹193–₹212/day`)* | `app/llm/router.py` · [03-multi-model-architecture](./03-multi-model-architecture.md) |

---

## 2. Production Topology: AWS Mumbai (`ap-south-1`) Static-IP Deployment

### 2.1 Reference Infrastructure Architecture

```mermaid
flowchart TB
    subgraph AWS["AWS Mumbai (ap-south-1) Private VPC + Static EIP"]
        EIP["Elastic IPv4 (Primary Static IP)\n+ Optional Standby EIP (Max 2 IPs, 1 Change/Wk)"]
        subgraph DOCKER["Docker Compose Stack (Host Network Egress via EIP)"]
            APP["tradingbot-app (Single WS Process)\nFastAPI + MarketDataService + HarnessRunner\n+ RiskGovernor + KiteLiveBroker (Gated)"]
            RD[("tradingbot-redis\n127.0.0.1:6379 (AOF Enabled)\nHot State + Kill-Switch + Unlock TTL")]
            PG[("tradingbot-postgres\n127.0.0.1:5432 (WAL + Daily Backup)\nCandles + Genomes + Ledger + Audits")]
            PARQ[("EBS Volume (/data/parquet)\nDaily L2 MODE_FULL Tick Archive")]
            APP <--> RD
            APP <--> PG
            APP --> PARQ
        end
        MON["Prometheus / CloudWatch / Pager Alerts\n(Health, Feed Age, Slippage, 15:20 MIS Alarm)"]
        APP --> MON
        APP --> EIP
    end

    EIP -- "HTTPS REST (~45-55ms RTT;\n80-120ms Expiry)" --> KITE_REST["Zerodha Kite REST\nhttps://api.kite.trade"]
    KITE_WS["Zerodha KiteTicker WS\nwss://ws.kite.trade (MODE_FULL 184B)"] -- "~1 Hz Binary Ticks\n+ Order Postbacks" --> APP
    APP -. "Tier-1 Offline / Tier-2 Async\n(US Jev: 190-235ms until mid-Jan 2027)" .-> LLM["Cloud Model Gateways\n(Opus 5.5 / Fable 5.2 / Sol / Carbon / Jev 1.16)"]
```

### 2.2 Latency & Network Reality from `ap-south-1`
- **Zerodha Kite Connect (`ap-south-1` → Kite)**: **`45–55 ms`** normal REST order RTT, spiking to **`80–120 ms`** on volatile or Tuesday expiry bars.
- **Tier-2 System-One (`Jev 1.16.0` / `gemini-decision-2`)**: **`190–235 ms`** India → US RTT (`370–470 ms` E2E P50; `550–2,700 ms` P95; `api.typesafe.ai` remains US-only until at least **mid-January 2027**, then drops to `~63 ms` Singapore RTT). Therefore Tier-2 **must** run asynchronously off the tick thread and never gate stop-loss/flatten exits.
- **Local Mumbai GPU / CPU (`Tier 3`)**: `ONNX` / `LightGBM` meta-labelers and compiled `StrategyGenome` ASTs run in **`<1 ms`** (`0 ms` network hop); optional self-hosted `Nemotron 3.5 Decision 8B` (`7.09 GB NVFP4`) on a Mumbai L4/4090 runs at `<1 ms` LAN RTT (`~70–115 ms` E2E w/ Kite).

### 2.3 Hardening Gaps Over Current Repo Deployment Files

Inspecting the existing Day 1 files in this repository reveals specific production gaps that **must** be hardened before running Mode 3 Shadow or Mode 4 Live:

| Repo File | Current Day 1 State | Required Production Hardening |
|---|---|---|
| [`requirements.txt`](../requirements.txt#L8) & [`pyproject.toml`](../pyproject.toml#L15) | Pins `kiteconnect==5.0.0` (lacks `market_protection`, `algo_id`, `place_autoslice_order`) | Upgrade to **`kiteconnect>=5.2.2`** (`psycopg_pool`, `pyarrow` for Parquet, `onnxruntime` as harness phases roll out) |
| [`app/config.py`](../app/config.py#L7-L31) & [`.env.example`](../.env.example#L1-L4) | Static `@dataclass` defaults; never reads `os.environ` or `.env`; lacks live/risk/LLM settings | Implement `Settings.from_env()` reading `KITE_API_KEY`, `KITE_API_SECRET`, `KITE_REDIRECT_URL`, `LIVE_TRADING_ENABLED=false`, `LIVE_CAPITAL_CAP_INR`, `MAX_OPS=5`, `PARQUET_DIR`, and Tier-1/Tier-2 API keys (use encrypted/IAM secrets manager in production) |
| [`docker-compose.yml`](../docker-compose.yml#L1-L23) | Exposes `6379:6379` & `5432:5432` on `0.0.0.0` with default `tradingbot:tradingbot` password; no `app` service, no Redis persistence, no healthchecks | Bind DB/Redis to **`127.0.0.1`** or private Docker bridge only; rotate strong passwords; enable Redis `--appendonly yes`; add `app` service with `restart: unless-stopped`, `TZ=Asia/Kolkata` (while keeping UTC internal timestamps), and persistent `/data/parquet` mount |
| [`Dockerfile`](../Dockerfile#L12) & [`start.sh`](../start.sh#L13-L14) | `start.sh` runs `pip install` on every boot & launches `uvicorn --reload`; no process-lock guard | Remove `--reload` and boot-time `pip install` in prod; run **strictly 1 worker (`--workers 1`)** for the WebSocket ingestion + `HarnessRunner` process so duplicate processes do not exhaust Zerodha's `3` WS connection limit or fork `MarketStateManager` RAM |
| [`app/main.py`](../app/main.py#L95-L109) | Uses deprecated `@app.on_event("startup")` and unauthenticated `POST /tick` | Migrate to FastAPI `lifespan`, protect `/harness/*` and `/tick` behind bearer/mTLS/localhost firewall, and disable raw public exposure on port `8000` (front with Nginx/ALB or VPN/SSH tunnel) |

---

## 3. Kite Developer Console Static-IP & `NSE/INSP/77559` Checklist

### 3.1 Static IP Whitelisting Procedure (Mandatory Since 1 April 2026)

1. **Allocate Static Elastic IP(s) in `ap-south-1`**:
   - Attach **1 Primary IPv4 Elastic IP** to the production NAT Gateway or EC2 instance hosting `tradingbot-app`.
   - Optionally reserve **1 Secondary IPv4 EIP** (disaster-recovery standby only). **Limit**: Kite Developer Console allows **max `2` IPs** at the account level and **max `1` IP change per calendar week**.
2. **Verify Exact Egress IP Family**:
   - From inside the running `tradingbot-app` container, verify outbound IPv4 and confirm no accidental IPv6 leakage:
     ```bash
     curl -4 -s https://ifconfig.me && echo ""
     # Must equal Primary EIP; if IPv6 is unwhitelisted, force IPv4 or disable IPv6 egress on VPC subnet
     ```
3. **Register on Kite Developer Console**:
   - Log in to the Zerodha Kite Developer Console → App Settings → Static IP Configuration → enter Primary EIP (and optional Secondary EIP) matching the exact IP family (`IPv4`).
   - Confirm account-level sharing rules: API keys and whitelisted IPs may be used **only** for own-account or immediate-family trading (spouse, dependent children, dependent parents).

### 3.2 `NSE/INSP/77559` (Nov 20, 2026) Tech-Savvy Retail Client Compliance Checklist

Verify every item below **before** switching from Mode 3 Paper to Mode 4 Live:

- [ ] **Written Undertaking Executed**: Broker's mandatory `NSE/INSP/77559` undertaking signed, confirming self-authored algorithmic code and **waiving Exchange Investor Grievance recourse** for losses arising from own algo logic.
- [ ] **SDK & Order-Type Compliance**: `pykiteconnect >= 5.2.2` installed; `KiteLiveBroker` (`app/sim/broker_kite.py`) emits **collared `LIMIT` orders only** (or passes `market_protection=-1` / `>0..100` if explicit emergency protection is ever needed — **never** naked `MARKET` or `SL-M`).
- [ ] **Rate & OTR Guardrails**: Client-side token bucket fixed at **`<= 5 OPS`**, `<= 300 OPM`, `<= 4,000 orders/day` (below SEBI's `10 OPS` exchange registration ceiling and Zerodha's `400 OPM / 5,000/day` caps); passive-limit TTL prevents OTR-spam loops.
- [ ] **Personal / White-Box Boundary**: Zero external signal broadcasting, zero copy-trading, zero third-party capital. (Any third-party distribution triggers Black-Box NSE empanelment + SEBI RA registration.)

### 3.3 Kite Official Sandbox (`sandbox.kite.trade`) Pre-Flight Verification

Before deploying code updates, run API serialization & contract checks against Zerodha's official sandbox (never use sandbox for PnL/backtest simulation):

- REST root: `https://sandbox.kite.trade` (all REST SDK paths prefixed with **`/oms`** except `/instruments`)
- WebSocket root: `wss://ws-sandbox.kite.trade` (append **`&user_id=<user_id>`** to `KiteTicker.socket_url`)
- Shared credentials: `api_key="sandboxdemo"`, `api_secret="sandboxdemo-secret"`
- Reminder: Only `LIMIT` orders are supported; GTT, margin/virtual-contract-note endpoints, and historical candles may be disabled.

---

## 4. Daily Operational Schedule (`IST`)

### 4.1 Daily Lifecycle Flow

```mermaid
flowchart LR
    T0600["06:00 IST\nToken Flush &\nOAuth+TOTP Refresh"] --> T0815["08:15 IST\nTier-1 Playbook &\nHoliday Check"]
    T0815 --> T0830["08:30 IST\nGET /instruments\nTokens & Tick Sizes"]
    T0830 --> T0900["09:00-09:15 IST\nSplit Pre-Open\n(Observe Only)"]
    T0900 --> T0915["09:15-15:05 IST\nCONTINUOUS_ACTIVE\nTier-3 + Tier-2 + 15s Recon"]
    T0915 --> T1505["15:05-15:15 IST\nNO_NEW_MIS\nExits & CNC Only"]
    T1505 --> T1515["15:15 IST\nMIS_FORCE_SQUAREOFF\n(15:20 Alarm; 15:25 RMS)"]
    T1515 --> T1530["15:30-15:40 IST\nCLOSING_AUCTION_CAS\n(Observe F&O Stocks)"]
    T1530 --> T1545["15:45+ IST\nEOD Recon, Post-Mortem\n& PRISM-QD Loop 2"]
```

### 4.2 Checkpoint-by-Checkpoint Operator Runbook

#### `06:00 IST` *(Flush Window `05:00–07:30 IST`)* — Daily OAuth + 2FA/TOTP Session Refresh
- **Why**: Zerodha flushes all Kite `access_token`s daily around `06:00 IST` (raising `TokenException` / HTTP `403`). Retail accounts receive `refresh_token == ""`, so daily interactive OAuth + 2FA/TOTP login is mandatory under SEBI rules.
- **Procedure**:
  1. Receive automated `06:15 IST` pre-market login alert (Telegram/Slack/Pager).
  2. Operator opens `/auth/login` (served by [`auth_login`](../app/main.py#L33-L41) → [`KiteAuthClient.login_url`](../app/kite_auth.py#L17-L23)), completes Zerodha password + TOTP/App 2FA, and completes `/auth/callback`.
  3. **Verify Real Session (Critical Bug Watch)**: Confirm session mode is `"live"`, **NOT `"mock"`** (current [`exchange_request_token`](../app/kite_auth.py#L55-L75) silently returns `"demo_access_token"` on exceptions — treat `"mode": "mock"` as a **hard P0 failure** once fixed/hardened!).
  4. Verify encrypted `access_token` persistence in Redis/Postgres and run sanity probe (`kite.profile()` and `kite.margins()`).

#### `08:15 IST` — Tier-1 Slow Brain Playbook & Holiday Check
- **Automated Job**:
  1. Query Postgres `market_holidays` for today's date (`IST`):
     - If `kind == 'HOLIDAY'`: transition `session:nse:state` to `HOLIDAY`, skip market entry, keep data/backtest idle.
     - If `kind == 'SPECIAL_SESSION'` (e.g., Diwali Muhurat): override `open_time`, `close_time`, and `mis_squareoff_time` dynamically.
  2. Invoke **Tier-1 Frontier Analyst** (`Claude Opus 5.5` / `Fable 5.2` / `GPT-6.2 Sol` / `Gemini 4 Carbon`, ~10 calls/day) with macro calendar (RBI policy, CPI/GDP, index rebalancing, stock-specific earnings/corporate actions) to produce signed `DailyRegimePlaybook` JSON (`symbol_allowlist`, `event_blackout_windows`, `risk_budget_scalar <= 1.0`).

#### `08:30 IST` — Daily `/instruments` CSV Sync & `tick_size` Refresh
- **Automated Job** (`GET /instruments` gzip CSV, **once daily**):
  1. Download NSE (`segment="NSE"`) master CSV and upsert into Postgres `instruments`.
  2. Refresh `(exchange, tradingsymbol) -> instrument_token` lookup for all [`settings.instruments`](../app/config.py#L15-L28) (fixing [`KiteMarketDataAdapter`](../app/adapters.py#L74-L101) integer token mapping).
  3. Refresh NSE monthly **price-tiered `tick_size`** (`<₹250: 0.01`, `₹250–1k: 0.05`, `>₹1k–5k: 0.10`, `>₹5k–10k: 0.50`, `>₹10k–20k: 1.00`, `>₹20k: 5.00`) in `app/sim/tick_size.py` — **never assume `0.05`**.
  4. Verify whether any symbol in the universe enters ASM/GSM surveillance or revised `10%` dynamic circuit limits.

#### `08:45–08:59 IST` — Pre-Flight System Readiness Check
Verify every pre-market health indicator before `09:00 IST`:
```bash
curl -fsS http://127.0.0.1:8000/health | jq .
curl -fsS http://127.0.0.1:8000/status/data | jq .
redis-cli GET harness:killswitch:global   # MUST be "0"
redis-cli GET harness:live:unlock         # Confirm nil (Mode 3) unless intentionally armed
```
- Confirm `KiteTicker` connects cleanly (`wss://ws.kite.trade`), subscribes all integer `instrument_token`s in `MODE_FULL` (`184 bytes`), and receives 1-byte heartbeats or pre-open packets.
- Confirm EBS `/data/parquet` has `> 20%` free disk space and Postgres WAL/pool health is green.

#### `09:00–09:15 IST` — Split Pre-Open Session (`Observe Only`)
- `09:00–09:05`: `PRE_OPEN_ALL` (`MKT + LMT` entry/mod/cancel on exchange).
- `09:05–09:10`: `PRE_OPEN_LIMIT` (`LMT`-only; random close `09:08–09:10`).
- `09:10–09:15`: `PRE_OPEN_MATCH_BUF` (`09:10–09:12` equilibrium open match; `09:12–09:15` buffer).
- **Bot Action**: **Zero orders emitted.** `FeatureEngine` ingests opening imbalance, bid/ask spread, and indicative equilibrium price into ring buffers.

#### `09:15–15:05 IST` — `CONTINUOUS_ACTIVE` Trading Window
- Optional `09:15–09:20 IST` opening-volatility entry guard (blocks noisy open-spread entries while letting indicators stabilize).
- **Tier-3 Reflex Loop (`<1 ms`)**: Ingests `~1 Hz` `MODE_FULL` ticks → computes delta volume, L2 OBI/micro-price, VWAP, ATR → evaluates compiled `StrategyGenome` AST + `ONNX` meta-labeler → routes `OrderIntent` through **10-layer `RiskGovernor`** (`>= 3.0×` cost gate, `95%` CPPI floor, `+0.5R` breakeven lock, `<= 5 OPS`).
- **Tier-2 Supervisory Loop (Async `1m–15m` / Event-Driven)**: Evaluates batched `settings.instruments` via `Jev 1.16.0` / `gemini-decision-2` / local `Nemotron 3.5 Decision` and updates Redis `harness:regime:latest` (`180s` TTL). Monitor daily LLM spend (`~₹193–₹212/day` target, **`₹250/day` hard cap**).
- **Mode 3 / Mode 4 Recording**: All ticks flushed incrementally to daily L2 Parquet; Mode 4 runs continuous **15s Broker Reconciliation**.

#### `15:05–15:15 IST` — `NO_NEW_MIS` Pre-Close Gate
- `session:nse:state` transitions to `NO_NEW_MIS`.
- `RiskGovernor` blocks **all new `MIS` entry orders**; existing `MIS` exits, `+0.5R` breakeven locks, trailing stops, and `CNC` swing actions remain permitted.

#### `15:15–15:25 IST` — `MIS_FORCE_SQUAREOFF` *(Hard Flatten + `15:20` Alarm)*
- **Exactly at `15:15:00 IST`**:
  1. Cancel all open/partially filled `MIS` orders.
  2. Submit collared marketable-limit exit orders (`<= 5 OPS`) for every non-zero `MIS` position.
  3. **Operator Pager Alarm (`15:20 IST`)**: If `PortfolioLedger` or `kite.positions()` shows **any** non-zero `MIS` quantity or resting `MIS` order at **`15:20 IST`**, fire a **CRITICAL** pager alert (giving a 5-minute manual safety buffer before Zerodha's **`15:25 IST`** Equity RMS auto-square-off and **`₹59` (`₹50 + 18% GST`) per-order penalty**!).

#### `15:25–15:30 IST` — `CONTINUOUS_CNC_ONLY`
- Confirm `MIS` exposure is strictly `0` across both `PortfolioLedger` and `kite.positions()`. Only `CNC` swing positions (if enabled) persist.

#### `15:30–15:40 IST` — `CLOSING_AUCTION_CAS` *(Observe Only)*
- Effective **December 7, 2026**, all F&O-eligible cash equities (all 10 symbols in [`app/config.py`](../app/config.py#L15-L28)) enter CAS:
  - `15:30–15:31`: Exchange computes reference price (`15:15–15:30` VWAP, `±3%` band).
  - `15:31–15:36`: `MKT + LMT` order collection.
  - `15:36–15:38/15:40`: `LMT`-only, SL banned, random close (`15:38–15:40`), match `15:40–15:45`.
- **Bot Action**: **Observe only (`NO ORDERS`)** by default; record official closing price for `daily_pnl` mark-to-market. *(Historical replay note: sessions between Aug 3 and Dec 4, 2026 ended continuous F&O equity trading at `15:15 IST`.)*

#### `15:45+ IST` — `CLOSED_POST` EOD Settlement, Post-Mortem & Evolution
1. **Reconciliation & Fee Audit**: Compare Postgres `trades` / `daily_pnl` against Zerodha EOD margins, positions, and contract-note charges (`ZerodhaNSECostModel` check).
2. **Data Archival**: Seal and checksum today's L2 `MODE_FULL` Parquet file (`candles_1m/5m/15m` parity check).
3. **Mode 4 Daily Disarm**: Expire or explicitly `POST /harness/live/disarm` any active live lease unless configured for multi-day `CNC` oversight.
4. **Tier-1 Post-Mortem & PRISM-QD Loop 2**: Run frontier LLM Post-Mortem Analyst on losing/high-slippage trades, then run nightly MAP-Elites/CMA-MAE evolution + CPCV/DSR/PBO/SPA validation gates (`<= ₹250/day` budget).

---

## 5. Emergency Kill-Switch Procedures (3-Layer Redundancy)

Trigger the kill-switch immediately upon: (a) daily loss hitting **`-1.0%`**, (b) rolling HWM drawdown hitting **`-5.0%`**, (c) broker reconciliation divergence (`qty != 0` or `cash > ₹10`), (d) rogue order-loop / unexpected slippage, or (e) infrastructure/connectivity loss during open `MIS` exposure.

### Layer 1 — FastAPI Kill-Switch Endpoint (Primary Automated / Operator Path)
```bash
# Activate global kill-switch (cancels all open orders, flattens MIS, sets HALT)
curl -X POST http://127.0.0.1:8000/harness/risk/kill-switch \
  -H "Content-Type: application/json" \
  -H "Authorization: Bearer $HARNESS_ADMIN_TOKEN" \
  -d '{"action": "ACTIVATE", "reason": "Manual operator emergency flatten"}'

# Inspect risk state and confirm all orders cancelled / positions flat
curl -s http://127.0.0.1:8000/harness/risk/status | jq .
```
- **Mechanism** (`app/risk/kill_switch.py`): Sets `harness:killswitch:global = "1"` in Redis and in-process atomic flag, rejects all new `OrderIntent`s in `RiskGovernor` & `KiteLiveBroker`, cancels every open order, submits collared marketable-limit flatten orders for open `MIS` positions, logs `CRITICAL_HALT` in Postgres `risk_events`, and sets `risk_state = 'HARD_HALT'`.

### Layer 2 — Direct Redis & Docker CLI Override *(If FastAPI Is Unresponsive / Frozen)*
```bash
# 1. Flip persistent Redis kill-switch & revoke live unlock lease immediately
redis-cli SET harness:killswitch:global "1"
redis-cli DEL harness:live:unlock

# 2. Disarm live gate / stop app container cleanly so no rogue loop places orders
docker compose stop tradingbot-app

# 3. Verify Redis kill-switch persists across container restarts
redis-cli GET harness:killswitch:global   # Must return "1"
```
- Because `KiteLiveBroker` checks Redis `harness:killswitch:global` **atomically before every order** AND requires `harness:live:unlock` to exist, deleting `harness:live:unlock` and setting `harness:killswitch:global = "1"` prevents order placement even if the container restarts. **Then immediately execute Layer 3 below to verify and flatten open exchange positions manually!**

### Layer 3 — Manual Zerodha Kite Web / Mobile Out-of-Band Fallback *(VPS Down / Kite API Degraded)*
When the VPS is unreachable, Kite REST returns `5xx`/`403`, or positions remain unflattened at `15:20 IST`:
1. Open **`https://kite.zerodha.com`** (or Zerodha Kite Mobile app) using a **separate device/network** (not dependent on `ap-south-1`).
2. **Orders → Open Orders**: Click **`Cancel all`** to clear every pending/trigger-pending limit or SL order.
3. **Positions**: Select all open **`MIS`** holdings → click **`Exit`** (use Limit within 1–2 ticks or Market with protection via Kite UI to ensure immediate fill).
4. **If a Rogue Loop Is Suspected**: Go to **My Profile → Password & Security → Clear Active Sessions / Log out everywhere** (this immediately invalidates the day's Kite `access_token` at Zerodha's edge, raising `TokenException (403)` for any misbehaving API process).

### Post-Incident Recovery & Safe `RESET` Checklist
Never reset the kill-switch until **all 4 items** are confirmed:
1. `kite.orders()` shows **0** open orders and `kite.positions()` shows **0** unintended net quantity.
2. Root cause diagnosed in Postgres `risk_events`, `simulated_orders`, and `trades` (and code/config bug patched).
3. If `HARD_HALT` (`-5.0%` DD) or reconciliation divergence occurred, re-run shadow verification (`Mode 3`) before re-arming `Mode 4`.
4. Issue explicit reset:
   ```bash
   curl -X POST http://127.0.0.1:8000/harness/risk/kill-switch \
     -H "Content-Type: application/json" \
     -H "Authorization: Bearer $HARNESS_ADMIN_TOKEN" \
     -d '{"action": "RESET", "reason": "Post-mortem #INC-XXX verified flat and patched"}'
   ```

---

## 6. Broker Reconciliation Loop & Divergence Triage

### 6.1 Continuous Reconciliation Protocol (Mode 4)
`KiteLiveBroker` (`app/sim/broker_kite.py`) executes a deterministic **Reconciliation Loop**:
- **Trigger Cadence**: Every **`15 seconds`** on a background timer **AND immediately** on every WebSocket `on_order_update` postback.
- **Comparison Scope**: Diffs internal `PortfolioLedger` against live broker state from `kite.positions()`, `kite.orders()`, and `kite.margins()`.
- **Divergence Halt Rule**:
  - **`abs(broker_net_qty - ledger_net_qty) != 0`** for any symbol, **OR**
  - **`abs(broker_available_cash - ledger_expected_cash) > ₹10.00`** unexplained by pending unbilled intraday charges
  - **Action**: Immediate **`HARD_HALT`** (`harness:killswitch:global = "1"`), block all entries, disarm Mode 4 (`DEL harness:live:unlock`), and page the operator.

### 6.2 Incident & Divergence Triage Matrix

| Failure / Divergence Mode | Symptom / Telemetry Signal | Automated Immediate Action | Operator Triage & Resolution Steps |
|---|---|---|---|
| **1. Dropped / Delayed WS Postback** | Order filled on NSE, `on_order_update` missed; `15s` timer detects `qty` mismatch | Immediate `HALT` if `15s` poll catches mismatch before postback | Query `kite.orders()` & `kite.trades()` via REST; confirm fill timestamp & avg price; replay fill into `PortfolioLedger` via recovery script; verify WS reconnect health before reset |
| **2. Cancel-Race Partial Fill** | Cancel issued at $t_c$, partial fill occurred in $[t_c, t_c + \Delta t)$; ledger assumes `CANCELLED` `0` qty | `qty != 0` triggers `HALT` | Inspect `filled_quantity` & `cancelled_quantity` in `kite.order_history(order_id)`; reconcile exact partial qty & pro-rata fees; manually flatten residual if in `NO_NEW_MIS` or unwanted side |
| **3. Manual Kite Web Trade or `15:25` Zerodha RMS Square-Off** | Unexpected `position == 0` or sudden `₹59` (`₹50+GST`) debit; cash drift `> ₹10` | `HALT` + `CRITICAL` alarm | Pull `kite.orders()` for `tag`/`placed_by="RMS"` or manual UI order; investigate why `15:15` bot flatten failed (`15:20` alarm missed? LC lock?); log incident before next session |
| **4. Fee / STT Rounding or Unlogged `CNC` DP Charge** | Small cash delta at EOD (`₹1–₹9` STT rounding vs `₹15.34` DP sell fee) | `<= ₹10` logs `WARN` (no intraday halt); `> ₹10` halts | Check if `CNC` sell triggered `₹15.34` CDSL DP fee in `ZerodhaNSECostModel` or STT rupee rounding; calibrate `CostModel` tolerance vs contract note |
| **5. `TokenException (403)`, HTTP `429`, Stale Feed, or Lower Circuit Lock** | `market_data_status != "FRESH"`, `403`, `429` burst, or `bids == []` on exit | `STALE`/`DISCONNECTED` freezes entries; `429` backs off (`<= 5 OPS`); LC refuses fantasy SL | `403`: Re-auth via `/auth/login` (check master logout). `429`: Inspect `simulated_orders` rate & client token bucket. **LC Lock**: Manually monitor Kite depth/auctions via Kite Web; convert `MIS` to `CNC` **only** if zero-debt 1× cash covers overnight delivery and risk committee approves |
| **6. Tier-2 LLM Outage or Redis/Postgres Degradation** | `harness:regime:latest` expired (`>180s`), provider timeout, or DB pool error | Tier-2 drops to `FAIL_SAFE_HOLD` (no new entries; exits/stops stay active!); DB outage halts entries | Check provider status (`api.typesafe.ai` / Gemini / Anthropic / OpenAI); verify `DecisionToGenFallbackAdapter` (`Haiku 5.5` / `GPT-6 Luna` / local `Nemotron`); inspect `docker compose ps` & disk space |

---

## 7. Mode 4 Live Canary Unlock, Stage Ramp & Disarm Runbook

### 7.1 Four Simultaneous Unlock Locks

`KiteLiveBroker` **cannot be instantiated** unless **ALL 4 locks** evaluate true simultaneously:
1. **Env Lock**: `LIVE_TRADING_ENABLED=true` (hard default: `false`).
2. **Capital Cap Lock**: Valid positive `LIVE_CAPITAL_CAP_INR` matching verified free cash in `kite.margins()["equity"]["available"]["live_balance"]` (1× cash-backed; zero MTF/margin borrowing).
3. **Time-Bounded Operator Lease**: Redis key `harness:live:unlock` (`LIVE_UNLOCK_TOKEN`) signed by operator with strict session TTL (e.g., `EX 28800` — max 8 hours, expiring automatically after NSE close!).
4. **Explicit Mode Confirmation**: Run launched explicitly with `mode="LIVE"` referencing a valid, unexpired `proof_id` from Postgres `promotion_proofs`.

### 7.2 Pre-Flight `promotion_proofs` Verification & Arming Sequence

```bash
# Step 1: Run automated Promotion Proof Gate evaluator against Mode 1 Backtest + Mode 3 Shadow runs
curl -X POST http://127.0.0.1:8000/harness/genomes/${GENOME_ID}/evaluate-promotion \
  -H "Content-Type: application/json" \
  -H "Authorization: Bearer $HARNESS_ADMIN_TOKEN" \
  -d "{\"backtest_run_id\": \"${BT_RUN_ID}\", \"paper_run_id\": \"${SHADOW_RUN_ID}\"}" | jq .
```

**Verify ALL Mandatory Gate Checks in Response (`passed == true`)**:
- **Out-of-Sample Robustness**: Walk-Forward `WFE >= 0.50`, `CPCV` (`N=10, k=2`) median net Sharpe `>= 1.2` (and `0` losing paths), `DSR >= 0.95`, `PBO < 0.20`, Hansen SPA `p < 0.05` under **`1.5×–2.0×` fee/slippage stress**.
- **Mode 3 Live-Tick Shadow Proof**: Minimum **`>= 15–20` live NSE trading sessions**, **`>= 50` completed round-trip paper trades**, across **`>= 2` volatility regimes**, net realized paper PnL `> 0` after full 2026 Zerodha costs, paper max drawdown `<= 50%` of live halt (`<= 2.5%`), and **Execution Fidelity Ratio** ($\text{Shadow Slippage} / \text{Backtest Slippage}$) **`<= 1.35×–1.50×`**.
- **Zero Risk Violations**: **`0`** `RiskGovernor` invariant breaches (`DEBT_INVARIANT`, `UNSQUARED_MIS`, `MARGIN_NEGATIVE`).

```bash
# Step 2: Arm Mode 4 Canary (creates time-bounded Redis harness:live:unlock key)
curl -X POST http://127.0.0.1:8000/harness/live/arm \
  -H "Content-Type: application/json" \
  -H "Authorization: Bearer $HARNESS_ADMIN_TOKEN" \
  -d "{
    \"proof_id\": \"${PROOF_ID}\",
    \"genome_id\": \"${GENOME_ID}\",
    \"capital_cap_inr\": 250000,
    \"canary_stage\": 1,
    \"ttl_seconds\": 28800,
    \"armed_by\": \"operator_id\"
  }" | jq .

# Step 3: Launch Mode 4 Run (only after Step 2 succeeds and killswitch == 0)
curl -X POST http://127.0.0.1:8000/harness/runs \
  -H "Content-Type: application/json" \
  -H "Authorization: Bearer $HARNESS_ADMIN_TOKEN" \
  -d "{\"mode\": \"LIVE\", \"genome_id\": \"${GENOME_ID}\", \"proof_id\": \"${PROOF_ID}\"}" | jq .
```

### 7.3 Canary Capital Ramp & Automatic Demotion Rules

| Canary Stage | Capital Allocation Rule | Minimum Graduation Requirement | Automatic Demotion Trigger → Revert to Mode 3 Shadow |
|---|---|---|---|
| **Stage 1 (Initial Canary)** | **`10%`** of `LIVE_CAPITAL_CAP_INR` (**hard-capped at `₹25,000`**) | **`>= 5` profitable NSE sessions** (or `20+` live trades with positive net PnL & zero invariant breaches) | **Any** of:<br>1. Live DD from HWM **`>= 3.0%`** *(Note: `-1.0%` daily / `-5.0%` HWM fires full halt)*<br>2. Realized slippage **`> 2.0×`** paper estimate over `10` trades *(or `> 1.5×` sustained)*<br>3. One-sided CUSUM expectancy drift alarm<br>4. **Any** broker reconciliation divergence (`qty != 0` or `cash > ₹10`) |
| **Stage 2** | **`25%`** of `LIVE_CAPITAL_CAP_INR` | `20+` profitable live trades & slippage drift `<= 1.35×` | Same automatic demotion rules |
| **Stage 3** | **`50%`** of `LIVE_CAPITAL_CAP_INR` | `20+` profitable live trades & positive rolling Sortino | Same automatic demotion rules |
| **Stage 4 (Full Cap)** | **`100%`** of `LIVE_CAPITAL_CAP_INR` *(inside `95%` ratcheting CPPI floor)* | Continuous compliance; monthly re-certification via Loop 2/3 | Same automatic demotion rules |

### 7.4 Clean Disarm Procedure (`POST /harness/live/disarm`)
Run at EOD (`15:45 IST`), before maintenance deploys, or whenever pausing live trading:
```bash
curl -X POST http://127.0.0.1:8000/harness/live/disarm \
  -H "Content-Type: application/json" \
  -H "Authorization: Bearer $HARNESS_ADMIN_TOKEN" \
  -d '{"reason": "Scheduled EOD disarm / revert to Mode 3 Paper"}' | jq .

curl -s http://127.0.0.1:8000/harness/live/status | jq .
```
Disarming cleanly cancels open live orders, flattens open `MIS` positions, deletes `harness:live:unlock` from Redis, and keeps Mode 3 Live-Tick Shadow running safely so telemetry and Parquet collection continue uninterrupted.

---

## 8. Observability Reference: Endpoints, Redis Keys & Alerting SLIs

### 8.1 Operational Endpoints (Existing & Planned Additive Routes)

| Status | Endpoint | Purpose in Operations |
|---|---|---|
| **Existing** ([`app/main.py`](../app/main.py#L23-L92)) | `GET /health` · `GET /status/data` · `GET /status/instruments` · `GET /market/{symbol}` · `GET /candles/{symbol}` | Core DB/Redis health, feed freshness counts (`FRESH`/`STALE`/`DISCONNECTED`), and symbol state |
| **Existing** ([`app/main.py`](../app/main.py#L33-L59)) | `GET /auth/login` · `GET /auth/callback` | Daily `06:00 IST` Kite OAuth + 2FA/TOTP session refresh |
| **Planned** (`app/routes/harness_routes.py`) | `POST/GET /harness/runs` · `POST /harness/runs/{run_id}/stop` · `GET /harness/arena/{run_id}/leaderboard` · `POST /harness/genomes/{genome_id}/evaluate-promotion` · `GET /harness/portfolios/{run_id}/{bot_id}` · `GET /harness/llm/decisions` | Lifecycle control for Mode 1–4 runs, Shadow leaderboard, promotion gate proofs, and LLM spend/replay inspection |
| **Planned** (`app/routes/risk_routes.py`) | `GET /harness/risk/status` · `GET /harness/risk/events` · `POST /harness/risk/kill-switch` | Live `session:nse:state`, CPPI floor distance, audit trail, and emergency kill-switch trigger/reset |
| **Planned** (`app/routes/live_routes.py`) | `GET /harness/live/status` · `POST /harness/live/arm` · `POST /harness/live/disarm` | Strictly gated Mode 4 Canary arming, status check, and immediate disarm |

### 8.2 Hot Redis Keyspace & Alerting SLIs

| Redis Key | Expected Live Value / TTL | Alert Threshold (Page / Action) |
|---|---|---|
| `market:{symbol}` *(existing)* | `market_data_status == "FRESH"`, tick age `<= 30s` | Page `WARN` if `STALE` (`> 30s`) during `09:15–15:30 IST`; `CRITICAL` if `DISCONNECTED` (`> 300s`) |
| `session:nse:state` | Matches current IST phase (`CONTINUOUS_ACTIVE`, `NO_NEW_MIS`, etc.) | `CRITICAL` if phase mismatch vs wall clock or `holiday` misconfiguration |
| `harness:killswitch:global` | `"0"` during normal operation; `"1"` on halt | Immediate `CRITICAL` notification on transition `0 -> 1` |
| `harness:regime:latest` | Valid JSON overlay (`TTL 180s`) | `WARN` on `FAIL_SAFE_HOLD` fallback if Tier-2 misses 2 consecutive updates |
| `harness:bot:{run_id}:{bot_id}:risk` | `risk_state == "ACTIVE"`, `daily_pnl_pct > -1.0%`, `drawdown_pct < 5.0%` | `WARN` at `-0.6%` daily / `-3.0%` DD (`0.5×` degrade); `CRITICAL` at `-1.0%` daily / `-5.0%` DD |
| `harness:live:unlock` | Present only when Mode 4 armed (`TTL <= 28800s`) | `CRITICAL` if present outside trading hours (`> 15:45 IST`) or if `LIVE_TRADING_ENABLED=false` |
| `harness:run:{run_id}:status` | `heartbeat_ts` updated `<= 5s` ago | `CRITICAL` if `heartbeat_ts` age `> 15s` while `status == "RUNNING"` |
