import { useCallback, useEffect, useState } from "react";
import { ShieldAlert, RefreshCw } from "lucide-react";
import { fetchRiskEvents, fetchRiskStatus, type RiskEventItem, type RiskStatusData } from "../api";

const SEVERITIES = ["ALL", "CRITICAL_HALT", "BLOCK", "WARN", "INFO"] as const;

function formatIstTimestamp(raw?: string): string {
  if (!raw) return "—";
  const d = new Date(raw);
  if (Number.isNaN(d.getTime())) return raw;
  return `${new Intl.DateTimeFormat("en-IN", {
    timeZone: "Asia/Kolkata",
    month: "short",
    day: "2-digit",
    hour: "2-digit",
    minute: "2-digit",
    second: "2-digit",
    hour12: false,
  }).format(d)} IST`;
}

function severityBadgeClass(sev: string): string {
  const s = sev.toUpperCase();
  if (s === "CRITICAL_HALT") return "badge badge-danger";
  if (s === "BLOCK" || s === "WARN") return "badge badge-stale";
  return "badge badge-fresh";
}

export function RiskAuditPanel() {
  const [status, setStatus] = useState<RiskStatusData | null>(null);
  const [events, setEvents] = useState<RiskEventItem[]>([]);
  const [severity, setSeverity] = useState<string>("ALL");
  const [loading, setLoading] = useState<boolean>(false);
  const [error, setError] = useState<string | null>(null);

  const loadData = useCallback(async (sev: string) => {
    setLoading(true);
    setError(null);
    try {
      const [st, evs] = await Promise.all([
        fetchRiskStatus(),
        fetchRiskEvents({ severity: sev, limit: 150 }),
      ]);
      setStatus(st);
      setEvents(evs);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed loading risk status");
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    let active = true;
    Promise.all([fetchRiskStatus(), fetchRiskEvents({ severity, limit: 150 })])
      .then(([st, evs]) => {
        if (!active) return;
        setStatus(st);
        setEvents(evs);
        setError(null);
      })
      .catch((err) => {
        if (!active) return;
        setError(err instanceof Error ? err.message : "Failed loading risk status");
      });
    return () => {
      active = false;
    };
  }, [severity]);

  const hl = status?.hard_limits || {};

  return (
    <div className="stage-stack">
      <section className="panel" aria-label="Deterministic Risk Limits and Session Status">
        <div className="panel-header">
          <span className="panel-title">
            <ShieldAlert size={14} color="#38bdf8" />
            10-Layer Non-Bypassable RiskGovernor &amp; Two-Bucket Floor
          </span>
          <div className="toolbar-group">
            <span className="pill num">
              {status?.session?.phase || "LOADING"} · {status?.session?.ist_time || "—"} IST
            </span>
            <button type="button" className="btn btn-sm" onClick={() => void loadData(severity)} disabled={loading}>
              <RefreshCw size={12} />
              Refresh
            </button>
          </div>
        </div>

        <div className="ops-grid">
          <div className="stat-box">
            <span className="stat-label">Zero-Debt Cash Reserve Floor</span>
            <span className="stat-val num" style={{ color: "#10b981" }}>
              ₹{String(hl.min_cash_reserve_inr ?? "500.00")}
            </span>
            <span className="brand-sub">1× cash-only · leverage &lt;= {String(hl.max_leverage ?? "1.0")}×</span>
          </div>
          <div className="stat-box">
            <span className="stat-label">Daily Loss / DD Halt Ladder</span>
            <span className="stat-val num" style={{ color: "#f59e0b" }}>
              -{Number(hl.daily_loss_halt_pct ?? 0.01) * 100}% / -{Number(hl.drawdown_hard_halt_pct ?? 0.05) * 100}%
            </span>
            <span className="brand-sub">Half-size at -{Number(hl.drawdown_degrade_pct ?? 0.03) * 100}% HWM</span>
          </div>
          <div className="stat-box">
            <span className="stat-label">CPPI Floor &amp; Edge Hurdle</span>
            <span className="stat-val num">
              {Number(hl.cppi_floor_ratio ?? 0.95) * 100}% · {String(hl.min_edge_to_cost_ratio ?? "3.0")}× RT
            </span>
            <span className="brand-sub">+0.5R breakeven lock enabled</span>
          </div>
          <div className="stat-box">
            <span className="stat-label">SEBI / Bot Order Throttle</span>
            <span className="stat-val num">
              &lt;= {String(hl.max_orders_per_sec ?? 5)} OPS · {String(hl.max_trades_per_day ?? 25)}/d
            </span>
            <span className="brand-sub">
              MIS flatten 15:15 IST · Halts: {status?.active_bot_halts?.length ?? 0}
            </span>
          </div>
        </div>

        {status && status.active_bot_halts.length > 0 && (
          <div className="error-line">
            Active bot halts:{" "}
            {status.active_bot_halts.map((h) => `${h.bot_id} (${h.risk_state})`).join(", ")}
          </div>
        )}
        {error && <div className="error-line">{error}</div>}
      </section>

      <section className="panel" aria-label="Risk Events Audit Trail">
        <div className="panel-header">
          <span className="panel-title">Risk Events Audit Log ({events.length})</span>
          <div className="toolbar-group" role="group" aria-label="Filter risk event severity">
            {SEVERITIES.map((sev) => (
              <button
                key={sev}
                type="button"
                className={`chip ${severity === sev ? "chip-active" : ""}`}
                onClick={() => setSeverity(sev)}
              >
                {sev}
              </button>
            ))}
          </div>
        </div>

        <div className="table-wrap">
          <table className="watchlist-table data-table">
            <thead>
              <tr>
                <th>Time (IST)</th>
                <th>Severity</th>
                <th>Rule Code</th>
                <th>Symbol</th>
                <th>Decision</th>
                <th>Reason / Detail</th>
              </tr>
            </thead>
            <tbody>
              {events.length === 0 ? (
                <tr>
                  <td colSpan={6} className="empty-cell">
                    No risk events recorded for filter {severity}. Run a backtest or benchmark to populate audit logs.
                  </td>
                </tr>
              ) : (
                events.map((ev, idx) => (
                  <tr key={`${ev.event_ts || ev.ts || idx}-${ev.rule_code}-${idx}`} className="watchlist-row">
                    <td className="num">{formatIstTimestamp(ev.event_ts || ev.ts)}</td>
                    <td>
                      <span className={severityBadgeClass(ev.severity)}>{ev.severity}</span>
                    </td>
                    <td>
                      <span className="badge badge-code">{ev.rule_code}</span>
                    </td>
                    <td className="num">{ev.symbol || "—"}</td>
                    <td>{ev.decision}</td>
                    <td className="muted-cell">{ev.reason || JSON.stringify(ev.detail || {})}</td>
                  </tr>
                ))
              )}
            </tbody>
          </table>
        </div>
      </section>
    </div>
  );
}
