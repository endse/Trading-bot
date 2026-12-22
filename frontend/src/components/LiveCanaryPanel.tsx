import { useCallback, useEffect, useRef, useState } from "react";
import { Lock, RefreshCw, ShieldOff, Unlock } from "lucide-react";
import { armLive, disarmLive, fetchLiveStatus, type LiveStatusData } from "../api";

const LOCK_LABELS = [
  "ENV_LIVE_TRADING_ENABLED",
  "ENV_CAPITAL_CAP",
  "REDIS_LIVE_UNLOCK_LEASE",
  "MODE_AND_PROMOTION_PROOF",
] as const;

interface LiveCanaryPanelProps {
  suggestedProofId?: string;
  onStatusUpdated?: (status: LiveStatusData) => void;
}

function formatIst(raw: string | null | undefined): string {
  if (!raw) return "—";
  const d = new Date(raw);
  if (Number.isNaN(d.getTime())) return raw;
  return `${new Intl.DateTimeFormat("en-IN", {
    timeZone: "Asia/Kolkata",
    dateStyle: "medium",
    timeStyle: "medium",
    hour12: false,
  }).format(d)} IST`;
}

export function LiveCanaryPanel({ suggestedProofId, onStatusUpdated }: LiveCanaryPanelProps) {
  const [status, setStatus] = useState<LiveStatusData | null>(null);
  const [proofId, setProofId] = useState<string>(suggestedProofId || "");
  const [capInr, setCapInr] = useState<string>("25000");
  const [ttlSec, setTtlSec] = useState<string>("3600");
  const [holdPct, setHoldPct] = useState<number>(0);
  const [holdAction, setHoldAction] = useState<"ARM" | "DISARM" | null>(null);
  const [busy, setBusy] = useState<boolean>(false);
  const [error, setError] = useState<string | null>(null);
  const holdTimerRef = useRef<number | null>(null);
  const holdStartRef = useRef<number>(0);

  const loadStatus = useCallback(async () => {
    try {
      const data = await fetchLiveStatus();
      setStatus(data);
      onStatusUpdated?.(data);
      setError(null);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed loading live lock status");
    }
  }, [onStatusUpdated]);

  useEffect(() => {
    let active = true;
    fetchLiveStatus()
      .then((data) => {
        if (!active) return;
        setStatus(data);
        onStatusUpdated?.(data);
      })
      .catch((err) => {
        if (!active) return;
        setError(err instanceof Error ? err.message : "Failed loading live lock status");
      });
    return () => {
      active = false;
    };
  }, [onStatusUpdated]);

  const clearHold = () => {
    if (holdTimerRef.current !== null) {
      window.clearInterval(holdTimerRef.current);
      holdTimerRef.current = null;
    }
    setHoldPct(0);
    setHoldAction(null);
  };

  const executeAction = async (action: "ARM" | "DISARM") => {
    setBusy(true);
    setError(null);
    try {
      const next =
        action === "ARM"
          ? await armLive({
              proof_id: (proofId || suggestedProofId || "").trim(),
              capital_cap_inr: Math.max(1, Number(capInr) || 0),
              ttl_seconds: Math.max(60, Math.min(28800, Math.floor(Number(ttlSec) || 3600))),
              armed_by: "operator",
            })
          : await disarmLive();
      setStatus(next);
      onStatusUpdated?.(next);
    } catch (err) {
      setError(err instanceof Error ? err.message : `${action} failed`);
    } finally {
      setBusy(false);
    }
  };

  const startHold = (action: "ARM" | "DISARM") => {
    if (busy) return;
    clearHold();
    setHoldAction(action);
    holdStartRef.current = performance.now();
    const HOLD_MS = 1200;
    holdTimerRef.current = window.setInterval(() => {
      const pct = Math.min(100, ((performance.now() - holdStartRef.current) / HOLD_MS) * 100);
      setHoldPct(pct);
      if (pct >= 100) {
        clearHold();
        void executeAction(action);
      }
    }, 30);
  };

  const locks = status?.unlock.locks || {};
  const openCount = LOCK_LABELS.filter((k) => Boolean(locks[k])).length;

  return (
    <section className="panel" aria-label="4-Lock Mode 4 Live Canary Gate">
      <div className="panel-header">
        <span className="panel-title">
          {status?.unlock.all_locks_open ? <Unlock size={14} color="#10b981" /> : <ShieldOff size={14} color="#f59e0b" />}
          4-Lock Mode 4 Live Canary Gate ({openCount}/4 Locks Open)
        </span>
        <div className="toolbar-group">
          <span className={`badge ${status?.unlock.all_locks_open ? "badge-fresh" : "badge-stale"}`}>
            {status?.unlock.all_locks_open ? "ARMED" : "HARD DISABLED"}
          </span>
          <button type="button" className="btn btn-sm" onClick={() => void loadStatus()}>
            <RefreshCw size={12} />
            Refresh
          </button>
        </div>
      </div>

      <div className="checks-grid" style={{ padding: "12px" }}>
        {LOCK_LABELS.map((key) => {
          const isOpen = Boolean(locks[key]);
          return (
            <div key={key} className={`check-card ${isOpen ? "check-ok" : "check-fail"}`}>
              {isOpen ? <Unlock size={14} /> : <Lock size={14} />}
              <span className="num">
                {key}: {isOpen ? "OPEN" : "LOCKED"}
              </span>
            </div>
          );
        })}
      </div>

      <div className="ops-grid">
        <div className="stat-box">
          <span className="stat-label">Effective Capital Cap</span>
          <span className="stat-val num">₹{status?.unlock.effective_capital_cap_inr ?? "0.00"}</span>
          <span className="brand-sub num">env cap: ₹{status?.live_capital_cap_inr ?? "0"}</span>
        </div>
        <div className="stat-box">
          <span className="stat-label">Lease Expiry</span>
          <span className="stat-val num" style={{ fontSize: 12 }}>
            {formatIst(status?.unlock.lease_expires_at)}
          </span>
          <span className="brand-sub num">proofs stored: {status?.stored_proofs_count ?? 0}</span>
        </div>
        <div className="stat-box">
          <span className="stat-label">Dual-View Reconciliation</span>
          <span className="stat-val num" style={{ fontSize: 13 }}>
            {status?.last_reconciliation ? (status.last_reconciliation.ok ? "SYNCED" : "DIVERGED") : "IDLE"}
          </span>
          <span className="brand-sub num">
            drift: ₹{status?.last_reconciliation?.cash_drift_inr ?? "0.00"}
          </span>
        </div>
        <div className="stat-box">
          <span className="stat-label">Canary Ramp States</span>
          <span className="stat-val num">{status?.canary_states.length ?? 0}</span>
          <span className="brand-sub">Stage 1: 10% -&gt; 25% -&gt; 50% -&gt; 100%</span>
        </div>
      </div>

      <div className="form-grid" style={{ borderTop: "1px solid var(--border-subtle)" }}>
        <label className="field">
          <span className="stat-label">Passing Proof UUID</span>
          <input
            className="input input-compact num"
            value={proofId || suggestedProofId || ""}
            onChange={(e) => setProofId(e.target.value)}
            placeholder="proof_id from Scorecard"
          />
        </label>
        <label className="field">
          <span className="stat-label">Requested Cap (₹)</span>
          <input className="input input-xs num" type="number" value={capInr} onChange={(e) => setCapInr(e.target.value)} />
        </label>
        <label className="field">
          <span className="stat-label">Lease TTL (s, max 28800)</span>
          <input className="input input-xs num" type="number" value={ttlSec} onChange={(e) => setTtlSec(e.target.value)} />
        </label>
        <div className="form-actions">
          <button
            type="button"
            className="kill-hold-btn"
            style={{ borderColor: "var(--accent-warn)", background: "rgba(245, 158, 11, 0.14)", color: "#fef3c7" }}
            onPointerDown={() => startHold("ARM")}
            onPointerUp={clearHold}
            onPointerLeave={clearHold}
            onPointerCancel={clearHold}
            onKeyDown={(e) => {
              if ((e.key === " " || e.key === "Enter") && !e.repeat) startHold("ARM");
            }}
            onKeyUp={clearHold}
            disabled={busy}
            aria-label="Hold 1.2 seconds to arm live canary lease"
          >
            {holdAction === "ARM" && <span className="kill-progress-fill" style={{ width: `${holdPct}%`, background: "rgba(245, 158, 11, 0.45)" }} />}
            <Unlock size={14} />
            <span>{holdAction === "ARM" ? `HOLD TO ARM ${Math.round(holdPct)}%` : "HOLD TO ARM (1.2s)"}</span>
          </button>

          <button
            type="button"
            className="kill-hold-btn"
            onPointerDown={() => startHold("DISARM")}
            onPointerUp={clearHold}
            onPointerLeave={clearHold}
            onPointerCancel={clearHold}
            onKeyDown={(e) => {
              if ((e.key === " " || e.key === "Enter") && !e.repeat) startHold("DISARM");
            }}
            onKeyUp={clearHold}
            disabled={busy}
            aria-label="Hold 1.2 seconds to disarm live canary lease"
          >
            {holdAction === "DISARM" && <span className="kill-progress-fill" style={{ width: `${holdPct}%` }} />}
            <Lock size={14} />
            <span>{holdAction === "DISARM" ? `HOLD TO DISARM ${Math.round(holdPct)}%` : "HOLD TO DISARM (1.2s)"}</span>
          </button>
        </div>
      </div>

      {error && <div className="error-line">{error}</div>}
    </section>
  );
}
