import { useEffect, useRef, useState } from "react";
import { AlertTriangle, CheckCircle2, Clock, KeyRound, OctagonAlert, Radio, RotateCcw, X } from "lucide-react";
import type { KillSwitchState, KiteSessionStatus } from "../api";

interface TopSafetyRailProps {
  sseStatus: "connecting" | "live" | "disconnected";
  killSwitch: KillSwitchState;
  lastEventTs: string | null;
  kiteSession: KiteSessionStatus | null;
  oauthNotice: { kind: "connected" | "error"; message: string } | null;
  onDismissOauthNotice: () => void;
  onActivateKillSwitch: () => Promise<void>;
  onResetKillSwitch: () => Promise<void>;
}

function getIstSessionInfo(now: Date): { phase: string; tone: "live" | "warn" | "disc"; note: string } {
  const istParts = new Intl.DateTimeFormat("en-GB", {
    timeZone: "Asia/Kolkata",
    weekday: "short",
    hour: "2-digit",
    minute: "2-digit",
    second: "2-digit",
    hour12: false,
  }).formatToParts(now);

  const map: Record<string, string> = {};
  for (const p of istParts) map[p.type] = p.value;
  const day = map.weekday || "";
  if (day === "Sat" || day === "Sun") {
    return { phase: "HOLIDAY_WEEKEND", tone: "disc", note: "NSE Closed (Weekend)" };
  }
  const hh = Number(map.hour || 0);
  const mm = Number(map.minute || 0);
  const mins = hh * 60 + mm;

  if (mins < 540) return { phase: "CLOSED_PRE", tone: "warn", note: "OAuth Window (<09:00 IST)" };
  if (mins < 555) return { phase: "PRE_OPEN", tone: "warn", note: "09:00–09:15 Observe Only" };
  if (mins < 905) {
    const left = 905 - mins;
    return { phase: "CONTINUOUS_ACTIVE", tone: "live", note: `MIS Window (${left}m to 15:05)` };
  }
  if (mins < 915) return { phase: "NO_NEW_MIS", tone: "warn", note: "15:15 MIS Force-Flatten Next" };
  if (mins < 925) return { phase: "MIS_FORCE_SQUAREOFF", tone: "warn", note: "Ahead of 15:25 RMS" };
  if (mins < 940) return { phase: "CLOSING_AUCTION_CAS", tone: "warn", note: "CAS Closing Match" };
  return { phase: "CLOSED_POST", tone: "disc", note: "15:45+ EOD Reconciliation" };
}

export function TopSafetyRail({
  sseStatus,
  killSwitch,
  lastEventTs,
  kiteSession,
  oauthNotice,
  onDismissOauthNotice,
  onActivateKillSwitch,
  onResetKillSwitch,
}: TopSafetyRailProps) {
  const [now, setNow] = useState<Date>(() => new Date());
  const [holdPct, setHoldPct] = useState<number>(0);
  const [busy, setBusy] = useState<boolean>(false);
  const holdTimerRef = useRef<number | null>(null);
  const holdStartRef = useRef<number>(0);

  useEffect(() => {
    const id = window.setInterval(() => setNow(new Date()), 1000);
    return () => window.clearInterval(id);
  }, []);

  const clearHold = () => {
    if (holdTimerRef.current !== null) {
      window.clearInterval(holdTimerRef.current);
      holdTimerRef.current = null;
    }
    setHoldPct(0);
  };

  const startHold = () => {
    if (busy || killSwitch.active) return;
    clearHold();
    holdStartRef.current = performance.now();
    const HOLD_MS = 1200;
    holdTimerRef.current = window.setInterval(() => {
      const elapsed = performance.now() - holdStartRef.current;
      const pct = Math.min(100, (elapsed / HOLD_MS) * 100);
      setHoldPct(pct);
      if (pct >= 100) {
        clearHold();
        setBusy(true);
        void onActivateKillSwitch().finally(() => setBusy(false));
      }
    }, 30);
  };

  const handleReset = async () => {
    setBusy(true);
    try {
      await onResetKillSwitch();
    } finally {
      setBusy(false);
    }
  };

  const istClock = new Intl.DateTimeFormat("en-IN", {
    timeZone: "Asia/Kolkata",
    hour: "2-digit",
    minute: "2-digit",
    second: "2-digit",
    hour12: false,
  }).format(now);

  const session = getIstSessionInfo(now);

  return (
    <>
      <header className="safety-rail">
        <div className="rail-brand">
          <span className="brand-mark">TB</span>
          <div>
            <div className="brand-title">TRADING-BOT // NSE OPERATOR COCKPIT</div>
            <div className="brand-sub">STAGE 1B PAPER &amp; MARKET-DATA · 1× CASH-ONLY · MODE 4 LOCKED</div>
          </div>
        </div>

        <div className="rail-telemetry">
          <span className="pill num" title="Asia/Kolkata Wall Clock">
            <Clock size={13} />
            {istClock} IST
          </span>

          <span
            className={`pill ${
              session.tone === "live" ? "pill-live" : session.tone === "warn" ? "pill-warn" : ""
            }`}
            title={session.note}
          >
            <span className={`dot ${session.tone === "live" ? "dot-pulse" : ""}`} />
            {session.phase}
          </span>

          <span
            className={`pill ${
              sseStatus === "live" ? "pill-live" : sseStatus === "connecting" ? "pill-warn" : "pill-danger"
            }`}
            title={lastEventTs ? `Last stream frame: ${lastEventTs}` : "Waiting for SSE frame"}
          >
            <Radio size={13} />
            SSE: {sseStatus.toUpperCase()}
          </span>
        </div>

        <div className="rail-actions">
          <a
            className={kiteSession?.connected ? "btn pill-live" : "btn"}
            href="/api/v1/auth/login"
            title={
              kiteSession?.connected
                ? `Connected (${kiteSession.mode || "live"}) · persisted in Redis until 05:55 IST (use /api/v1/auth/login?force=true to force re-auth)`
                : "Start Daily Kite OAuth Session"
            }
          >
            <KeyRound size={14} />
            {kiteSession?.connected ? `Kite: ${kiteSession.user_id || "CONNECTED"}` : "Kite OAuth Login"}
          </a>

          {!killSwitch.active ? (
            <button
              type="button"
              className="kill-hold-btn"
              onPointerDown={startHold}
              onPointerUp={clearHold}
              onPointerLeave={clearHold}
              onPointerCancel={clearHold}
              onKeyDown={(e) => {
                if (e.key === " " || e.key === "Enter") {
                  if (!e.repeat) startHold();
                }
              }}
              onKeyUp={clearHold}
              disabled={busy}
              aria-label="Hold 1.2 seconds to activate emergency kill switch"
            >
              <span className="kill-progress-fill" style={{ width: `${holdPct}%` }} />
              <OctagonAlert size={16} />
              <span>{holdPct > 0 ? `HOLD TO KILL ${Math.round(holdPct)}%` : "HOLD KILL SWITCH (1.2s)"}</span>
            </button>
          ) : (
            <button
              type="button"
              className="kill-active-btn"
              onClick={handleReset}
              disabled={busy}
              aria-label="Reset global kill switch"
            >
              <RotateCcw size={14} style={{ verticalAlign: "text-bottom", marginRight: 6 }} />
              HALT ACTIVE · CLICK TO RESET
            </button>
          )}
        </div>
      </header>

      {killSwitch.active && (
        <div className="hazard-banner hazard-banner-danger" role="alert">
          <span>
            <OctagonAlert size={15} style={{ verticalAlign: "text-bottom", marginRight: 8 }} />
            GLOBAL KILL-SWITCH ARMED (harness:killswitch:global = &quot;1&quot;) — {killSwitch.reason}
          </span>
          <span className="num">{killSwitch.updated_at || ""}</span>
        </div>
      )}

      {sseStatus === "disconnected" && (
        <div className="hazard-banner hazard-banner-warn" role="status">
          <span>
            <AlertTriangle size={15} style={{ verticalAlign: "text-bottom", marginRight: 8 }} />
            DATA FEED / SSE DISCONNECTED — ASSUME BLIND RISK UNTIL HEARTBEAT RECOVERS
          </span>
        </div>
      )}

      {oauthNotice && (
        <div
          className={`hazard-banner ${oauthNotice.kind === "error" ? "hazard-banner-danger" : "pill-live"}`}
          role={oauthNotice.kind === "error" ? "alert" : "status"}
          style={
            oauthNotice.kind === "connected"
              ? { background: "rgba(16, 185, 129, 0.12)", borderBottom: "1px solid rgba(16, 185, 129, 0.35)" }
              : undefined
          }
        >
          <span>
            {oauthNotice.kind === "connected" ? (
              <CheckCircle2 size={15} style={{ verticalAlign: "text-bottom", marginRight: 8 }} />
            ) : (
              <AlertTriangle size={15} style={{ verticalAlign: "text-bottom", marginRight: 8 }} />
            )}
            {oauthNotice.message}
          </span>
          <button
            type="button"
            className="btn btn-sm"
            onClick={onDismissOauthNotice}
            aria-label="Dismiss Kite OAuth notice"
          >
            <X size={13} />
          </button>
        </div>
      )}
    </>
  );
}
