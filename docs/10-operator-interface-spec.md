# 10 — Operator Interface & Real-Time Cockpit Specification

> **Document Suite**: [Documentation Hub](./README.md) · **Related**: [04 — Trading Harness & Simulator](./04-trading-harness-simulator.md) · [05 — Risk Engine & Capital Preservation](./05-risk-engine-capital-preservation.md) · [06 — Codebase Audit & Roadmap](./06-codebase-audit-and-roadmap.md) · [07 — Operations Runbook](./07-operations-runbook.md) · [09 — Database Schema & ADRs](./09-database-schema-and-adr.md)
>
> **Scope**: Defines the **Phase 1B Single-Operator Web Cockpit** backed by FastAPI `/api/v1/*` and `GET /api/v1/stream` (SSE), adhering to the `< ₹2,000/mo` VPS ceiling (`ADR-005`), `ADR-003` Kite ToS non-archival rules, and `NSE/INSP/77559` personal white-box boundaries.

---

## 1. Architecture & Stack Selection (`0 MB` Extra VPS Overhead)

| Layer | Selected Choice | Extra VPS RAM | Rationale & Rejected Alternatives |
|---|---|---:|---|
| **Frontend Runtime** | **Static React + Vite + TypeScript SPA** (`frontend/dist/` served by FastAPI `StaticFiles` / Nginx) | **0 MB** | Next.js SSR adds `150–300+ MB` Node.js overhead with zero SEO benefit behind a private VPN wall; Streamlit consumes `300 MB–1 GB+` per session and reruns scripts synchronously. |
| **Charting Engine** | **KLineCharts v9** (**Apache 2.0**, HTML5 Canvas) | `0 MB` | Native multi-pane candlesticks + built-in indicators (`EMA`, `BOLL`, `VOL`, `RSI`, `MACD`), interactive drawing tools, IST crosshair formatting, and imperative updates avoiding React Virtual DOM churn. |
| **Real-Time Transport** | **Server-Sent Events (`GET /api/v1/stream`)** + REST `POST /api/v1/*` commands | `< 1 MB` | Plain HTTP `text/event-stream` (`Cache-Control: no-cache`, `X-Accel-Buffering: no`) with `Last-Event-ID` replay + `@microsoft/fetch-event-source` sending `Authorization: Bearer`. Bidirectional WebSockets deferred to Stage 2 L2 depth (`>10–50 msg/s`). |
| **Auth & Network Access** | **`127.0.0.1:8000` Private Bind** (SSH tunnel / Tailscale VPN) + Timing-Safe `HARNESS_ADMIN_TOKEN` Bearer | `0 MB` | Preserves single-operator personal trading boundary under `NSE/INSP/77559` (no multi-tenant logins, no public exposure, no raw tick CSV export per `ADR-003`). |

---

## 2. Backend Streaming & Safety Endpoints (`/api/v1/*`)

| Method & Path | Auth | Behavior & Contract |
|---|---|---|
| `GET /api/v1/stream` | Optional read *(or Bearer when configured)* | `StreamingResponse` (`text/event-stream`) emitting immediate `event: snapshot` (`states`, `kill_switch`, `ephemeral_ticks`), live `event: tick`, `event: killswitch`, and `15s` `event: heartbeat` events (`?once=true` for single-snapshot health probe). |
| `GET /api/v1/kill-switch` | Read | Returns `{active, reason, updated_at, source}` backed by Redis `harness:killswitch:global` + in-process atomic flag. |
| `POST /api/v1/kill-switch` | **Bearer (`write_guard`) + Rate Limit** | Body `{action: "ACTIVATE" \| "RESET", reason}`; updates `harness:killswitch:global` (`"1"`/`"0"`) and `harness:killswitch:meta` in Redis, sets atomic in-memory halt flag, and broadcasts `killswitch` event to all SSE streams. |
| `GET /` & `/assets/*` | Local / VPN | Serves compiled `frontend/dist/index.html` and hashed JS/CSS assets only when built; preserves `/api/v1/*`, `/docs`, `/openapi.json`, and all 8 legacy routes. |

---

## 3. Design System & Safety Ergonomics

- **Visual Direction**: *Industrial Utilitarian Dark Cockpit* (`#0b0e13` canvas, `#11161f` panels, crisp `1px` structural borders `#1e293b`), asymmetric semantic accents (`#10b981` `FRESH`/up, `#f59e0b` `STALE`/caution, `#ef4444` `DISCONNECTED`/`HARD_HALT`/down, `#38bdf8` active selection).
- **Numeric Stability**: All watchlists, prices, spreads, volumes, and pool telemetry enforce `font-variant-numeric: tabular-nums` and right-alignment to prevent horizontal column jitter during `~1 Hz` updates.
- **IST Temporal Alignment**: Underlying candles and ticks remain UTC ISO-8601 end-to-end; UI labels format wall clock, `SessionPhase` countdowns (`15:05 IST NO_NEW_MIS`, `15:15 IST MIS_FORCE_SQUAREOFF`, `08:55 IST OAuth`), and chart crosshairs in `Asia/Kolkata` (`en-IN`).
- **Safety Controls**:
  - **Pinned Top Safety Rail**: Permanent `>= 44px` **Hold-to-Kill (`1.2s` press-and-hold SVG progress ring)** preventing accidental twitch-clicks without slow confirmation modals.
  - **Stale Feed Visibility**: Disconnected SSE or `DISCONNECTED > 300s` renders a full-width top warning banner (**`DATA FEED STALE — ASSUME BLIND RISK`**); individual stale symbols dim to `40%` opacity with an inline age badge.
  - **Circuit Lock Semantics**: Symbols with `is_circuit_locked == true` display an explicit amber **`CIRCUIT LOCKED`** badge (`spread: 0.00`).
  - **Kite ToS Guard (`ADR-003`)**: UI renders live session buffers in memory only; zero CSV/Parquet raw-tick download buttons exist.

---

## 4. Rollout Phases (Cockpit Tabs)

1. **Phase 1A (`Market Terminal`, Delivered)**: Top Safety Rail (IST clock, `SessionPhase`, SSE heartbeat, Kite OAuth link, Hold-to-Kill), NSE Watchlist (w/ dev demo-tick injector), **KLineCharts v9** Candlestick + Volume Terminal (`1m`/`5m`/`15m`, `include_forming`, `ADJUSTED`/`RAW`), and System & Pool Operations Panel (live 4-lock readout).
2. **Stage 1B–1C Tabs (Delivered)**: **`Harness & Benchmark`** (`HarnessRunsPanel`: run launcher w/ date/timeframe/basis filters, 5-baseline Stage 1 benchmark table, stop controls, `PortfolioSnapshot` round-trip trades), **`Risk & Floor`** (`RiskAuditPanel`: `SessionFSM`, `HardRiskLimits` cards, severity-filterable `risk_events`), and **`Promotion & Canary`** (`PromotionScorecardPanel` + `LiveCanaryPanel` w/ 4 individual lock badges and 1.2s Hold-to-Confirm Arm/Disarm).
