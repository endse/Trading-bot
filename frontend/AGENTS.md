---
description: Frontend Operator Cockpit architecture, safety UX, SSE, and verification rules for frontend/.
---

# Operator Cockpit Rules (`frontend/`)

## 1. Stack & Architecture (`docs/10-operator-interface-spec.md`)
- React 19 + TypeScript (`strict: true`) + Vite 6 + **KLineCharts v9 (Apache-2.0)**.
- Keep API calls strictly typed through `ApiEnvelope<T>` in `src/api.ts`; do not duplicate envelope parsing or `fetch` auth logic inside components.
- Keep dark operator-cockpit aesthetic consistent with `src/styles.css` and existing components (`TopSafetyRail`, `WatchlistPanel`, `CandleTerminal`, `SystemOpsPanel`).

## 2. Safety & Security Ergonomics
- **Read-only default posture**: Destructive or live-state actions (kill-switch activation/reset, live canary arm/disarm) must require explicit operator confirmation (e.g., 1.2s Hold-to-Kill on the global kill-switch) and display active lock state unmistakably.
- **Token storage**: Store the operator bearer token **only** in `window.sessionStorage` via `getOperatorToken()` / `setOperatorToken()` (`src/api.ts`). Never persist tokens in `localStorage`, query strings, or source code.
- **Zero raw-tick archiving**: Frontend displays ephemeral live ticks/bars from `/api/v1/stream` and rolled-up candles from `/api/v1/candles/{symbol}` (`RAW` / `ADJUSTED` basis explicitly labeled).

## 3. Charting & SSE Resilience
- Format all chart crosshairs, axes, and event audit timestamps in **IST (`Asia/Kolkata`)**.
- Consume `/api/v1/stream` via `@microsoft/fetch-event-source`, handling `snapshot`, `tick`, `killswitch`, and `15s` `heartbeat` events gracefully with reconnect/stale indicators.
- Memoize high-frequency chart/watchlist updates so ~1 Hz tick streams do not trigger full-app re-renders.

## 4. Required Frontend Verification Gate
Before committing changes under `frontend/`:
```powershell
cd frontend
npm run lint
npm test
npx tsc --noEmit
npm run build
```
- Keep `npm audit --audit-level=high` clean (exit code 0).
- Use Vitest (`src/**/*.test.ts(x)`) for unit/component checks and Chrome DevTools MCP for visual/a11y checks on live UI changes.
