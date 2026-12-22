import { useState } from "react";
import { Database, ShieldCheck, ShieldOff, Unlock } from "lucide-react";
import { getOperatorToken, setOperatorToken, type HealthData, type LiveStatusData, type StatusData } from "../api";

interface SystemOpsPanelProps {
  health: HealthData | null;
  statusData: StatusData | null;
  ephemeralTicks: number;
  liveStatus?: LiveStatusData | null;
  onTokenSaved: () => void;
}

export function SystemOpsPanel({ health, statusData, ephemeralTicks, liveStatus, onTokenSaved }: SystemOpsPanelProps) {
  const [tokenInput, setTokenInput] = useState<string>(() => getOperatorToken());
  const [savedNotice, setSavedNotice] = useState<string>("");

  const poolStats = health?.pool_stats || {};
  const poolStatus = String(poolStats.status ?? (poolStats.pool_size !== undefined ? "open" : "unknown"));
  const poolSize = poolStats.pool_size !== undefined ? String(poolStats.pool_size) : "—";
  const poolAvail = poolStats.pool_available !== undefined ? String(poolStats.pool_available) : "—";

  const locks = liveStatus?.unlock.locks || {};
  const openLocks = Object.values(locks).filter(Boolean).length;
  const isArmed = Boolean(liveStatus?.unlock.all_locks_open);

  const handleSaveToken = (e: React.FormEvent) => {
    e.preventDefault();
    setOperatorToken(tokenInput);
    setSavedNotice(tokenInput.trim() ? "Bearer token stored in sessionStorage" : "Bearer token cleared");
    onTokenSaved();
    window.setTimeout(() => setSavedNotice(""), 2500);
  };

  return (
    <section className="panel ops-panel" aria-label="System Operations & Safety">
      <div className="panel-header">
        <span className="panel-title">
          <Database size={14} color="#38bdf8" />
          Infrastructure, Pool &amp; Execution Safety (ADR-003 / ADR-004)
        </span>
        <span className="brand-sub">NO RAW TICK EXPORT · 4-LOCK PAPER GUARD</span>
      </div>

      <div className="ops-grid">
        <div className="stat-box">
          <span className="stat-label">PostgreSQL 16 Pool</span>
          <span className="stat-val num" style={{ color: health?.postgres ? "#10b981" : "#ef4444" }}>
            {health?.postgres ? "HEALTHY" : "DOWN"} ({poolStatus})
          </span>
          <span className="brand-sub num">
            size={poolSize} · avail={poolAvail}
          </span>
        </div>

        <div className="stat-box">
          <span className="stat-label">Redis 7 Hot State</span>
          <span className="stat-val num" style={{ color: health?.redis ? "#10b981" : "#ef4444" }}>
            {health?.redis ? "PONG" : "DISCONNECTED"}
          </span>
          <span className="brand-sub">
            env={health?.app_env || "dev"} · AOF enabled
          </span>
        </div>

        <div className="stat-box">
          <span className="stat-label">Ephemeral Mode 3 Ring Buffer</span>
          <span className="stat-val num">{ephemeralTicks.toLocaleString("en-IN")} ticks</span>
          <span className="brand-sub">
            Purged EOD 15:45 IST · fresh={statusData?.fresh ?? 0}
          </span>
        </div>

        <div className="stat-box">
          <span className="stat-label">Mode 4 Live Broker</span>
          <span
            className="stat-val"
            style={{ color: isArmed ? "#10b981" : "#f59e0b", display: "flex", alignItems: "center", gap: 6 }}
          >
            {isArmed ? <Unlock size={15} /> : <ShieldOff size={15} />}
            {isArmed ? "4/4 ARMED" : "HARD DISABLED"}
          </span>
          <span className="brand-sub num">
            {liveStatus ? `${openLocks}/4 locks open · cap ₹${liveStatus.unlock.effective_capital_cap_inr}` : "Loading lock status…"}
          </span>
        </div>
      </div>

      <div className="token-bar">
        <form className="token-form" onSubmit={handleSaveToken}>
          <ShieldCheck size={14} color="#94a3b8" />
          <label htmlFor="op-token" className="stat-label">
            Operator Bearer Token:
          </label>
          <input
            id="op-token"
            type="password"
            className="input"
            value={tokenInput}
            onChange={(e) => setTokenInput(e.target.value)}
            placeholder="HARNESS_ADMIN_TOKEN (optional in dev)"
            autoComplete="off"
          />
          <button type="submit" className="btn btn-sm">
            Save in Session
          </button>
          {savedNotice && <span className="brand-sub">{savedNotice}</span>}
        </form>

        <a className="btn btn-sm" href="/docs" target="_blank" rel="noreferrer">
          OpenAPI / Swagger UI
        </a>
      </div>
    </section>
  );
}
