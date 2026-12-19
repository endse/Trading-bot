---
name: operator-cockpit-ui
description: >-
  Guides development of Stage 1B-1C Operator Cockpit UI panels in frontend/ using
  React 19, TypeScript strict mode, Vite 6, KLineCharts v9, and SSE streaming against
  /api/v1/harness/*, /api/v1/risk/*, /api/v1/live/*, and /api/v1/stream. Use when
  adding or updating dashboard tabs, charts, risk audits, promotion scorecards,
  canary lock controls, or frontend tests.
---

# Operator Cockpit UI Runbook (`frontend/`)

Reference: `docs/10-operator-interface-spec.md`.

## 1. Architecture & API Contract Reuse
- Reuse `ApiEnvelope<T>`, `getOperatorToken()`, and `setOperatorToken()` in `frontend/src/api.ts`.
- Keep all operator tokens strictly in `window.sessionStorage` (never `localStorage` or URL params).
- Target backend endpoints (all bearer-protected except `GET /api/v1/health`):
  - **Runs & Genomes**: `GET/POST /api/v1/harness/runs`, `GET /api/v1/harness/genomes`, `POST /api/v1/harness/genomes/{id}/evaluate-promotion`, `GET /api/v1/harness/portfolios/{run_id}/{bot_id}`
  - **Risk Audit**: `GET /api/v1/risk/status`, `GET /api/v1/risk/events`, `POST /api/v1/risk/kill-switch`
  - **4-Lock Canary**: `GET /api/v1/live/status`, `POST /api/v1/live/arm`, `POST /api/v1/live/disarm`
  - **Live SSE**: `GET /api/v1/stream` (`snapshot`, `tick`, `killswitch`, `15s` `heartbeat`) via `@microsoft/fetch-event-source`

## 2. Stage 1B–1C Panel Checklists
1. **Risk & Two-Bucket Floor Panel**: Display active `SessionFSM` phase, global kill-switch status, cash/reserve (`₹500` floor), daily drawdown / HWM ladder, and filterable `risk_events` table with `rule_code` badges.
2. **Harness Runs & Backtest Viewer**: List runs by mode (`BACKTEST`, `PAPER_LIVE`), seed, status, and summary metrics; allow launching/stopping runs with clear validation errors.
3. **Promotion Scorecard**: Show all 7 statistical checks (`WFE`, `CPCV` Sharpe @ `1.5×`, `DSR`, `MinTRL`, `PBO`, `SPA p`, shadow sessions/trades/slippage ratio) with pass/fail indicators and expiry timestamps.
4. **4-Lock Canary Arm/Disarm**: Display each lock individually (`ENV_LIVE_TRADING_ENABLED`, `ENV_CAPITAL_CAP`, `REDIS_LIVE_UNLOCK_LEASE`, `MODE_AND_PROMOTION_PROOF`). Require explicit multi-step / hold confirmation before invoking `/arm` or `/disarm`, and keep the 1.2s Hold-to-Kill global button accessible in `TopSafetyRail`.

## 3. Charting, Performance & Accessibility
- Render candlestick charts with **KLineCharts v9 (Apache-2.0)** and built-in indicators (`EMA`, `BOLL`, `VOL`, `RSI`, `MACD`).
- Format crosshairs and event timestamps in `Asia/Kolkata` (IST).
- Clearly display `RAW` vs `ADJUSTED` price basis and `FRESH` / `STALE` / `DISCONNECTED` badges.
- Memoize symbol rows and chart update handlers so ~1 Hz tick updates stay smooth; maintain WCAG contrast and keyboard accessibility.

## 4. Verification Workflow
```powershell
cd frontend
npm run lint
npm test
npx tsc --noEmit
npm run build
npm audit --audit-level=high
```
For live UI verification, start FastAPI + `scripts/sim_feed.py` (or Vite proxy on `:5173`) and inspect console errors, SSE stream health, responsive layout, and dark-theme contrast via Chrome DevTools / browser testing.
