import { useState } from "react";
import { Activity, FlaskConical } from "lucide-react";
import type { MarketStateItem } from "../api";

interface WatchlistPanelProps {
  configuredSymbols: string[];
  states: Record<string, MarketStateItem>;
  selectedSymbol: string;
  onSelectSymbol: (symbol: string) => void;
  onInjectDemoTick: (symbol: string, lastPrice?: number) => Promise<void>;
}

const DEFAULT_BASE_PRICES: Record<string, number> = {
  RELIANCE: 1300.0,
  HDFCBANK: 1740.0,
  ICICIBANK: 1295.0,
  INFY: 1920.0,
  TCS: 4120.0,
  SBIN: 845.0,
  ITC: 475.0,
  LT: 3650.0,
  AXISBANK: 1185.0,
  BHARTIARTL: 1640.0,
};

export function WatchlistPanel({
  configuredSymbols,
  states,
  selectedSymbol,
  onSelectSymbol,
  onInjectDemoTick,
}: WatchlistPanelProps) {
  const [injecting, setInjecting] = useState(false);
  const [errMsg, setErrMsg] = useState<string | null>(null);

  const orderedSymbols = Array.from(new Set([...Object.keys(states), ...configuredSymbols])).sort();

  const handleInject = async () => {
    setInjecting(true);
    setErrMsg(null);
    try {
      const current = states[selectedSymbol];
      const base = current?.ltp || DEFAULT_BASE_PRICES[selectedSymbol] || 1500.0;
      await onInjectDemoTick(selectedSymbol, base);
    } catch (err) {
      setErrMsg(err instanceof Error ? err.message : "Failed injecting tick");
    } finally {
      setInjecting(false);
    }
  };

  return (
    <section className="panel watchlist-panel" aria-label="NSE Symbol Watchlist">
      <div className="panel-header">
        <span className="panel-title">
          <Activity size={14} color="#38bdf8" />
          NSE Watchlist ({orderedSymbols.length})
        </span>
        <span className="brand-sub">TABULAR-NUMS · RIGHT-ALIGNED</span>
      </div>

      <div className="table-wrap">
        <table className="watchlist-table">
          <thead>
            <tr>
              <th>Symbol / Status</th>
              <th className="r">LTP</th>
              <th className="r">Spread</th>
              <th className="r">Vol Δ</th>
            </tr>
          </thead>
          <tbody>
            {orderedSymbols.map((sym) => {
              const st = states[sym];
              const isSelected = sym === selectedSymbol;
              const status = st?.market_data_status || "DISCONNECTED";
              const isStale = status !== "FRESH";
              const spreadBps = st && st.ltp > 0 ? ((st.spread / st.ltp) * 10000).toFixed(1) : null;
              return (
                <tr
                  key={sym}
                  className={`watchlist-row ${isSelected ? "selected" : ""} ${st && isStale ? "stale-dim" : ""}`}
                  onClick={() => onSelectSymbol(sym)}
                  tabIndex={0}
                  onKeyDown={(e) => {
                    if (e.key === "Enter" || e.key === " ") {
                      e.preventDefault();
                      onSelectSymbol(sym);
                    }
                  }}
                >
                  <td>
                    <div className="sym-cell">
                      <span className="sym-name">{sym}</span>
                      <div className="badge-row">
                        <span
                          className={`badge ${
                            status === "FRESH"
                              ? "badge-fresh"
                              : status === "STALE"
                              ? "badge-stale"
                              : "badge-disc"
                          }`}
                        >
                          {st ? status : "NO TICK"}
                        </span>
                        {st?.is_circuit_locked && <span className="badge badge-circuit">CIRCUIT LOCKED</span>}
                      </div>
                    </div>
                  </td>
                  <td className="r num">{st ? st.ltp.toFixed(2) : "—"}</td>
                  <td className="r num">
                    {st ? (
                      <div className="spread-cell">
                        <span>{st.spread.toFixed(2)}</span>
                        {spreadBps && <span className="spread-bps">{spreadBps} bps</span>}
                      </div>
                    ) : (
                      "—"
                    )}
                  </td>
                  <td className="r num">{st ? st.volume_delta.toLocaleString("en-IN") : "—"}</td>
                </tr>
              );
            })}
          </tbody>
        </table>
      </div>

      <div className="panel-footer">
        <button
          type="button"
          className="btn"
          onClick={handleInject}
          disabled={injecting}
          title="Send a synthetic validation tick via POST /api/v1/ticks to verify live SSE and chart updates"
        >
          <FlaskConical size={14} />
          {injecting ? "Sending Tick..." : `Inject Live Demo Tick (${selectedSymbol})`}
        </button>
        {errMsg && <div className="error-line">{errMsg}</div>}
      </div>
    </section>
  );
}
