import { useCallback, useEffect, useState } from "react";
import { Activity, Play, RefreshCw, Square } from "lucide-react";
import {
  createRun,
  fetchGenomes,
  fetchLatestBenchmark,
  fetchPortfolio,
  fetchRuns,
  runBenchmark,
  stopRun,
  type BenchmarkReportData,
  type BenchmarkRowItem,
  type GenomeItem,
  type PortfolioSnapshot,
  type RunSummaryItem,
} from "../api";

interface HarnessRunsPanelProps {
  onSelectBenchmarkBaseline?: (row: BenchmarkRowItem) => void;
}

export function HarnessRunsPanel({ onSelectBenchmarkBaseline }: HarnessRunsPanelProps) {
  const [genomes, setGenomes] = useState<GenomeItem[]>([]);
  const [runs, setRuns] = useState<RunSummaryItem[]>([]);
  const [selectedRun, setSelectedRun] = useState<RunSummaryItem | null>(null);
  const [portfolio, setPortfolio] = useState<PortfolioSnapshot | null>(null);
  const [benchmark, setBenchmark] = useState<BenchmarkReportData | null>(null);

  const [genomeId, setGenomeId] = useState<string>("");
  const [mode, setMode] = useState<"BACKTEST" | "PAPER_LIVE">("BACKTEST");
  const [dataSource, setDataSource] = useState<"SYNTHETIC" | "POSTGRES">("SYNTHETIC");
  const [product, setProduct] = useState<"MIS" | "CNC">("MIS");
  const [timeframe, setTimeframe] = useState<"1m" | "5m" | "15m">("5m");
  const [priceBasis, setPriceBasis] = useState<"ADJUSTED" | "RAW">("ADJUSTED");
  const [initialCash, setInitialCash] = useState<string>("100000");
  const [seed, setSeed] = useState<string>("42");
  const [bars, setBars] = useState<string>("40");
  const [benchSessions, setBenchSessions] = useState<string>("40");
  const [startDate, setStartDate] = useState<string>("");
  const [endDate, setEndDate] = useState<string>("");

  const [busy, setBusy] = useState<boolean>(false);
  const [benchBusy, setBenchBusy] = useState<boolean>(false);
  const [error, setError] = useState<string | null>(null);

  const refreshAll = useCallback(async () => {
    try {
      const [gList, rList, latestBench] = await Promise.all([
        fetchGenomes(),
        fetchRuns(),
        fetchLatestBenchmark(),
      ]);
      setGenomes(gList);
      setRuns(rList);
      setBenchmark(latestBench);
      if (!genomeId && gList.length > 0) {
        setGenomeId(gList[0].genome_id);
      }
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed loading harness state");
    }
  }, [genomeId]);

  useEffect(() => {
    let active = true;
    Promise.all([fetchGenomes(), fetchRuns(), fetchLatestBenchmark()])
      .then(([gList, rList, latestBench]) => {
        if (!active) return;
        setGenomes(gList);
        setRuns(rList);
        setBenchmark(latestBench);
        if (gList.length > 0) {
          setGenomeId((prev) => prev || gList[0].genome_id);
        }
      })
      .catch((err) => {
        if (!active) return;
        setError(err instanceof Error ? err.message : "Failed loading harness state");
      });
    return () => {
      active = false;
    };
  }, []);

  const handleSelectRun = async (run: RunSummaryItem) => {
    setSelectedRun(run);
    setError(null);
    try {
      const snap = await fetchPortfolio(run.run_id, run.bot_id);
      setPortfolio(snap);
    } catch (err) {
      setPortfolio(null);
      setError(err instanceof Error ? err.message : "Failed loading portfolio snapshot");
    }
  };

  const handleLaunchRun = async (e: React.FormEvent) => {
    e.preventDefault();
    setBusy(true);
    setError(null);
    try {
      const created = await createRun({
        mode,
        data_source: dataSource,
        genome_id: genomeId || undefined,
        initial_cash: Math.max(1000, Number(initialCash) || 100000),
        seed: Math.max(0, Math.floor(Number(seed) || 0)),
        bars: Math.max(5, Math.min(500, Math.floor(Number(bars) || 40))),
        product,
        timeframe,
        price_basis: priceBasis,
        start_date: startDate.trim() || undefined,
        end_date: endDate.trim() || undefined,
      });
      await refreshAll();
      await handleSelectRun(created);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed launching harness run");
    } finally {
      setBusy(false);
    }
  };

  const handleStopRun = async (runId: string) => {
    setError(null);
    try {
      await stopRun(runId);
      await refreshAll();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed stopping run");
    }
  };

  const handleRunBenchmark = async () => {
    setBenchBusy(true);
    setError(null);
    try {
      const rep = await runBenchmark({
        data_source: dataSource,
        products: [product],
        timeframe,
        price_basis: priceBasis,
        sessions: Math.max(10, Math.min(500, Math.floor(Number(benchSessions) || 40))),
        initial_cash: Math.max(1000, Number(initialCash) || 100000),
        seed: Math.max(0, Math.floor(Number(seed) || 42)),
        start_date: startDate.trim() || undefined,
        end_date: endDate.trim() || undefined,
      });
      setBenchmark(rep);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Benchmark failed");
    } finally {
      setBenchBusy(false);
    }
  };

  return (
    <div className="stage-stack">
      <section className="panel" aria-label="Launch Deterministic Run or Stage 1 Benchmark">
        <div className="panel-header">
          <span className="panel-title">
            <Activity size={14} color="#38bdf8" />
            Stage 1 OHLCV Harness &amp; 5-Baseline Alpha Benchmark
          </span>
          <button type="button" className="btn btn-sm" onClick={() => void refreshAll()}>
            <RefreshCw size={12} />
            Refresh
          </button>
        </div>

        <form className="form-grid" onSubmit={handleLaunchRun}>
          <label className="field">
            <span className="stat-label">Genome</span>
            <select className="input input-compact" value={genomeId} onChange={(e) => setGenomeId(e.target.value)}>
              {genomes.map((g) => (
                <option key={g.genome_id} value={g.genome_id}>
                  {g.name} ({g.primary_family})
                </option>
              ))}
            </select>
          </label>

          <label className="field">
            <span className="stat-label">Mode</span>
            <select className="input input-compact" value={mode} onChange={(e) => setMode(e.target.value as "BACKTEST" | "PAPER_LIVE")}>
              <option value="BACKTEST">BACKTEST</option>
              <option value="PAPER_LIVE">PAPER_LIVE</option>
            </select>
          </label>

          <label className="field">
            <span className="stat-label">Source</span>
            <select className="input input-compact" value={dataSource} onChange={(e) => setDataSource(e.target.value as "SYNTHETIC" | "POSTGRES")}>
              <option value="SYNTHETIC">SYNTHETIC</option>
              <option value="POSTGRES">POSTGRES</option>
            </select>
          </label>

          <label className="field">
            <span className="stat-label">Product</span>
            <select className="input input-compact" value={product} onChange={(e) => setProduct(e.target.value as "MIS" | "CNC")}>
              <option value="MIS">MIS (Intraday 1×)</option>
              <option value="CNC">CNC (Swing)</option>
            </select>
          </label>

          <label className="field">
            <span className="stat-label">Timeframe / Basis</span>
            <div className="toolbar-group">
              <select className="input input-xs" value={timeframe} onChange={(e) => setTimeframe(e.target.value as "1m" | "5m" | "15m")}>
                <option value="1m">1m</option>
                <option value="5m">5m</option>
                <option value="15m">15m</option>
              </select>
              <select className="input input-xs" value={priceBasis} onChange={(e) => setPriceBasis(e.target.value as "ADJUSTED" | "RAW")}>
                <option value="ADJUSTED">ADJUSTED</option>
                <option value="RAW">RAW</option>
              </select>
            </div>
          </label>

          <label className="field">
            <span className="stat-label">Cash (₹) / Seed</span>
            <div className="toolbar-group">
              <input className="input input-xs num" type="number" value={initialCash} onChange={(e) => setInitialCash(e.target.value)} />
              <input className="input input-xs num" type="number" value={seed} onChange={(e) => setSeed(e.target.value)} />
            </div>
          </label>

          {dataSource === "SYNTHETIC" ? (
            <label className="field">
              <span className="stat-label">Bars / Bench Sessions</span>
              <div className="toolbar-group">
                <input className="input input-xs num" type="number" min={5} max={500} value={bars} onChange={(e) => setBars(e.target.value)} />
                <input className="input input-xs num" type="number" min={10} max={500} value={benchSessions} onChange={(e) => setBenchSessions(e.target.value)} />
              </div>
            </label>
          ) : (
            <label className="field">
              <span className="stat-label">Date Range (Optional)</span>
              <div className="toolbar-group">
                <input className="input input-xs num" type="date" value={startDate} onChange={(e) => setStartDate(e.target.value)} />
                <input className="input input-xs num" type="date" value={endDate} onChange={(e) => setEndDate(e.target.value)} />
              </div>
            </label>
          )}

          <div className="form-actions">
            <button type="submit" className="btn btn-active" disabled={busy}>
              <Play size={13} />
              {busy ? "Running…" : "Launch Run"}
            </button>
            <button type="button" className="btn" onClick={() => void handleRunBenchmark()} disabled={benchBusy}>
              {benchBusy ? "Benchmarking…" : "Run 5-Baseline Benchmark"}
            </button>
          </div>
        </form>

        {error && <div className="error-line">{error}</div>}
      </section>

      {benchmark && (
        <section className="panel" aria-label="Stage 1 Benchmark Results">
          <div className="panel-header">
            <span className="panel-title">
              Latest 5-Baseline Benchmark ({benchmark.data_source} · {benchmark.sessions_evaluated} sessions · {benchmark.n_trials_logged} trials)
            </span>
            <span className={`badge ${benchmark.any_baseline_passed_gate ? "badge-fresh" : "badge-stale"}`}>
              {benchmark.any_baseline_passed_gate ? "GATE PASS" : "NO BASELINE PASSED"}
            </span>
          </div>
          <div className="table-wrap">
            <table className="watchlist-table data-table">
              <thead>
                <tr>
                  <th>Family</th>
                  <th>Prod</th>
                  <th className="r">Trades</th>
                  <th className="r">Net PnL (₹)</th>
                  <th className="r">WFE</th>
                  <th className="r">CPCV 1.5×</th>
                  <th className="r">DSR</th>
                  <th className="r">PBO</th>
                  <th className="r">SPA p</th>
                  <th className="r">Stress SR</th>
                  <th>7-Stage</th>
                  <th>Action</th>
                </tr>
              </thead>
              <tbody>
                {benchmark.rows.map((row) => (
                  <tr key={`${row.genome_id}-${row.product}`} className="watchlist-row">
                    <td className="num">{row.primary_family}</td>
                    <td>{row.product}</td>
                    <td className="r num">{row.trades_count}</td>
                    <td className="r num">{row.net_pnl}</td>
                    <td className="r num">{row.wfe.toFixed(2)}</td>
                    <td className="r num">{row.cpcv_median_sharpe_15x.toFixed(2)}</td>
                    <td className="r num">{row.dsr.toFixed(3)}</td>
                    <td className="r num">{row.pbo.toFixed(3)}</td>
                    <td className="r num">{row.spa_p_value.toFixed(3)}</td>
                    <td className="r num">{row.stress_15x_sharpe.toFixed(2)}</td>
                    <td>
                      <span className={`badge ${row.passed_7_stage_gate ? "badge-fresh" : "badge-danger"}`}>
                        {row.passed_7_stage_gate ? "PASS" : "FAIL"}
                      </span>
                    </td>
                    <td>
                      {onSelectBenchmarkBaseline && (
                        <button type="button" className="btn btn-sm" onClick={() => onSelectBenchmarkBaseline(row)}>
                          Load Scorecard
                        </button>
                      )}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </section>
      )}

      <div className="split-grid">
        <section className="panel" aria-label="Harness Runs List">
          <div className="panel-header">
            <span className="panel-title">Runs ({runs.length})</span>
          </div>
          <div className="table-wrap">
            <table className="watchlist-table data-table">
              <thead>
                <tr>
                  <th>Genome</th>
                  <th>Mode</th>
                  <th>Status</th>
                  <th className="r">Trades</th>
                  <th className="r">Net PnL</th>
                  <th>Stop</th>
                </tr>
              </thead>
              <tbody>
                {runs.length === 0 ? (
                  <tr>
                    <td colSpan={6} className="empty-cell">No runs launched yet.</td>
                  </tr>
                ) : (
                  runs.map((r) => (
                    <tr
                      key={r.run_id}
                      className={`watchlist-row ${selectedRun?.run_id === r.run_id ? "selected" : ""}`}
                      onClick={() => void handleSelectRun(r)}
                    >
                      <td className="num">{r.bot_id}</td>
                      <td>{r.mode}</td>
                      <td>
                        <span className={`badge ${r.status === "COMPLETED" ? "badge-fresh" : "badge-stale"}`}>
                          {r.status}
                        </span>
                      </td>
                      <td className="r num">{r.trades_count}</td>
                      <td className="r num">₹{r.net_pnl}</td>
                      <td>
                        <button
                          type="button"
                          className="btn btn-sm"
                          onClick={(e) => {
                            e.stopPropagation();
                            void handleStopRun(r.run_id);
                          }}
                          aria-label={`Stop run ${r.run_id}`}
                        >
                          <Square size={11} />
                        </button>
                      </td>
                    </tr>
                  ))
                )}
              </tbody>
            </table>
          </div>
        </section>

        <section className="panel" aria-label="Selected Run Portfolio Snapshot">
          <div className="panel-header">
            <span className="panel-title">Portfolio Snapshot {selectedRun ? `· ${selectedRun.bot_id}` : ""}</span>
          </div>
          {!portfolio ? (
            <div className="empty-cell">Select a run row to inspect cash, CPPI floor, positions, and round-trip trades.</div>
          ) : (
            <div className="portfolio-body">
              <div className="ops-grid">
                <div className="stat-box">
                  <span className="stat-label">Cash / Reserved</span>
                  <span className="stat-val num">₹{portfolio.cash}</span>
                  <span className="brand-sub num">res: ₹{portfolio.reserved_cash}</span>
                </div>
                <div className="stat-box">
                  <span className="stat-label">Equity / HWM</span>
                  <span className="stat-val num">₹{portfolio.equity}</span>
                  <span className="brand-sub num">hwm: ₹{portfolio.hwm}</span>
                </div>
                <div className="stat-box">
                  <span className="stat-label">CPPI Floor</span>
                  <span className="stat-val num">₹{portfolio.cppi_floor}</span>
                  <span className="brand-sub">state: {portfolio.risk_state}</span>
                </div>
                <div className="stat-box">
                  <span className="stat-label">Round-Trip Trades</span>
                  <span className="stat-val num">{portfolio.roundtrip_trades.length}</span>
                  <span className="brand-sub">open pos: {portfolio.positions.length}</span>
                </div>
              </div>
              {portfolio.roundtrip_trades.length > 0 && (
                <div className="table-wrap">
                  <table className="watchlist-table data-table">
                    <thead>
                      <tr>
                        <th>Symbol</th>
                        <th className="r">Qty</th>
                        <th className="r">Entry</th>
                        <th className="r">Exit</th>
                        <th className="r">Cost</th>
                        <th className="r">Net PnL</th>
                        <th>Exit Reason</th>
                      </tr>
                    </thead>
                    <tbody>
                      {portfolio.roundtrip_trades.map((t, i) => (
                        <tr key={`${t.symbol}-${i}`} className="watchlist-row">
                          <td className="num">{t.symbol}</td>
                          <td className="r num">{t.qty}</td>
                          <td className="r num">{t.entry_price}</td>
                          <td className="r num">{t.exit_price}</td>
                          <td className="r num">{t.total_cost}</td>
                          <td className="r num" style={{ color: Number(t.net_pnl) >= 0 ? "#10b981" : "#ef4444" }}>
                            {t.net_pnl}
                          </td>
                          <td className="muted-cell">{t.exit_reason}</td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              )}
            </div>
          )}
        </section>
      </div>
    </div>
  );
}
