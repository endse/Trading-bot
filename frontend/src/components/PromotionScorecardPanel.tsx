import { useEffect, useState } from "react";
import { Award, CheckCircle2, XCircle } from "lucide-react";
import {
  evaluatePromotion,
  fetchGenomes,
  fetchPromotions,
  type BenchmarkRowItem,
  type GenomeItem,
  type PromotionProofItem,
} from "../api";

interface PromotionScorecardPanelProps {
  seedBaseline?: BenchmarkRowItem | null;
  onProofCreated?: (proof: PromotionProofItem) => void;
}

function formatIst(raw: string): string {
  const d = new Date(raw);
  if (Number.isNaN(d.getTime())) return raw;
  return `${new Intl.DateTimeFormat("en-IN", {
    timeZone: "Asia/Kolkata",
    dateStyle: "medium",
    timeStyle: "short",
    hour12: false,
  }).format(d)} IST`;
}

export function PromotionScorecardPanel({ seedBaseline, onProofCreated }: PromotionScorecardPanelProps) {
  const [genomes, setGenomes] = useState<GenomeItem[]>([]);
  const [proofs, setProofs] = useState<PromotionProofItem[]>([]);
  const [activeProof, setActiveProof] = useState<PromotionProofItem | null>(null);

  const [genomeId, setGenomeId] = useState<string>(seedBaseline?.genome_id || "");
  const [backtestRunId, setBacktestRunId] = useState<string>(
    seedBaseline?.run_id || "00000000-0000-0000-0000-000000000001"
  );
  const [cpcvSharpe, setCpcvSharpe] = useState<string>(String(seedBaseline?.cpcv_median_sharpe_15x ?? 0));
  const [cpcvLosing, setCpcvLosing] = useState<string>(String(seedBaseline?.cpcv_losing_paths ?? 1));
  const [dsr, setDsr] = useState<string>(String(seedBaseline?.dsr ?? 0));
  const [pbo, setPbo] = useState<string>(String(seedBaseline?.pbo ?? 1));
  const [spaP, setSpaP] = useState<string>(String(seedBaseline?.spa_p_value ?? 1));
  const [wfe, setWfe] = useState<string>(String(seedBaseline?.wfe ?? 0));
  const [shadowSessions, setShadowSessions] = useState<string>("0");
  const [shadowTrades, setShadowTrades] = useState<string>("0");
  const [shadowRegimes, setShadowRegimes] = useState<string>("0");
  const [shadowBreaches, setShadowBreaches] = useState<string>("0");
  const [shadowPnl, setShadowPnl] = useState<string>("0");
  const [shadowDd, setShadowDd] = useState<string>("0.01");
  const [shadowSlip, setShadowSlip] = useState<string>("2.0");
  const [btSlip, setBtSlip] = useState<string>("2.0");
  const [shadowSource, setShadowSource] = useState<string>("BROKER_EPHEMERAL");

  const [busy, setBusy] = useState<boolean>(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    let active = true;
    Promise.all([fetchGenomes(), fetchPromotions()])
      .then(([gList, pList]) => {
        if (!active) return;
        setGenomes(gList);
        setProofs(pList);
        if (pList.length > 0) setActiveProof((prev) => prev || pList[0]);
        if (!seedBaseline && gList.length > 0) {
          setGenomeId((prev) => prev || gList[0].genome_id);
        }
      })
      .catch((err) => {
        if (!active) return;
        setError(err instanceof Error ? err.message : "Failed loading promotion data");
      });
    return () => {
      active = false;
    };
  }, [seedBaseline]);

  const handleEvaluate = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!genomeId) {
      setError("Select a genome first");
      return;
    }
    setBusy(true);
    setError(null);
    try {
      const created = await evaluatePromotion(genomeId, {
        backtest_run_id: backtestRunId.trim(),
        paper_run_ids: [],
        cpcv_median_sharpe_15x: Number(cpcvSharpe),
        cpcv_losing_paths: Number(cpcvLosing),
        dsr: Number(dsr),
        pbo: Number(pbo),
        spa_p_value: Number(spaP),
        wfe: Number(wfe),
        shadow_data_sources: shadowSource.trim() ? [shadowSource.trim()] : [],
        shadow_sessions: Number(shadowSessions),
        shadow_trades_count: Number(shadowTrades),
        shadow_distinct_regimes: Number(shadowRegimes),
        shadow_hard_breaches: Number(shadowBreaches),
        shadow_net_pnl_inr: Number(shadowPnl),
        shadow_max_dd_pct: Number(shadowDd),
        shadow_avg_slippage_bps: Number(shadowSlip),
        backtest_modeled_slippage_bps: Number(btSlip),
      });
      setActiveProof(created);
      setProofs((prev) => [created, ...prev.filter((p) => p.proof_id !== created.proof_id)]);
      onProofCreated?.(created);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Evaluation failed");
    } finally {
      setBusy(false);
    }
  };

  return (
    <section className="panel" aria-label="Promotion Proof Scorecard">
      <div className="panel-header">
        <span className="panel-title">
          <Award size={14} color="#38bdf8" />
          Promotion Proof Scorecard (8 Deterministic Gates)
        </span>
        {activeProof && (
          <span className={`badge ${activeProof.passed ? "badge-fresh" : "badge-danger"}`}>
            {activeProof.passed ? "PROOF PASSED" : "PROOF REJECTED"}
          </span>
        )}
      </div>

      <form className="form-grid" onSubmit={handleEvaluate}>
        <label className="field">
          <span className="stat-label">Genome</span>
          <select className="input input-compact" value={genomeId} onChange={(e) => setGenomeId(e.target.value)}>
            {genomes.map((g) => (
              <option key={g.genome_id} value={g.genome_id}>
                {g.name}
              </option>
            ))}
          </select>
        </label>
        <label className="field">
          <span className="stat-label">Backtest Run UUID</span>
          <input className="input input-compact num" value={backtestRunId} onChange={(e) => setBacktestRunId(e.target.value)} />
        </label>
        <label className="field">
          <span className="stat-label">CPCV 1.5× / Losing</span>
          <div className="toolbar-group">
            <input className="input input-xs num" type="number" step="0.01" value={cpcvSharpe} onChange={(e) => setCpcvSharpe(e.target.value)} />
            <input className="input input-xs num" type="number" value={cpcvLosing} onChange={(e) => setCpcvLosing(e.target.value)} />
          </div>
        </label>
        <label className="field">
          <span className="stat-label">DSR / PBO</span>
          <div className="toolbar-group">
            <input className="input input-xs num" type="number" step="0.01" value={dsr} onChange={(e) => setDsr(e.target.value)} />
            <input className="input input-xs num" type="number" step="0.01" value={pbo} onChange={(e) => setPbo(e.target.value)} />
          </div>
        </label>
        <label className="field">
          <span className="stat-label">SPA p / WFE</span>
          <div className="toolbar-group">
            <input className="input input-xs num" type="number" step="0.01" value={spaP} onChange={(e) => setSpaP(e.target.value)} />
            <input className="input input-xs num" type="number" step="0.01" value={wfe} onChange={(e) => setWfe(e.target.value)} />
          </div>
        </label>
        <label className="field">
          <span className="stat-label">Shadow Source</span>
          <select className="input input-compact" value={shadowSource} onChange={(e) => setShadowSource(e.target.value)}>
            <option value="BROKER_EPHEMERAL">BROKER_EPHEMERAL</option>
            <option value="SYNTHETIC">SYNTHETIC (Rejected)</option>
          </select>
        </label>
        <label className="field">
          <span className="stat-label">Sessions / Trades / Regimes</span>
          <div className="toolbar-group">
            <input className="input input-xs num" type="number" value={shadowSessions} onChange={(e) => setShadowSessions(e.target.value)} />
            <input className="input input-xs num" type="number" value={shadowTrades} onChange={(e) => setShadowTrades(e.target.value)} />
            <input className="input input-xs num" type="number" value={shadowRegimes} onChange={(e) => setShadowRegimes(e.target.value)} />
          </div>
        </label>
        <label className="field">
          <span className="stat-label">Breaches / Net PnL / DD</span>
          <div className="toolbar-group">
            <input className="input input-xs num" type="number" value={shadowBreaches} onChange={(e) => setShadowBreaches(e.target.value)} />
            <input className="input input-xs num" type="number" step="10" value={shadowPnl} onChange={(e) => setShadowPnl(e.target.value)} />
            <input className="input input-xs num" type="number" step="0.001" value={shadowDd} onChange={(e) => setShadowDd(e.target.value)} />
          </div>
        </label>
        <label className="field">
          <span className="stat-label">Shadow / BT Slip (bps)</span>
          <div className="toolbar-group">
            <input className="input input-xs num" type="number" step="0.1" value={shadowSlip} onChange={(e) => setShadowSlip(e.target.value)} />
            <input className="input input-xs num" type="number" step="0.1" value={btSlip} onChange={(e) => setBtSlip(e.target.value)} />
          </div>
        </label>
        <div className="form-actions">
          <button type="submit" className="btn btn-active" disabled={busy}>
            {busy ? "Evaluating…" : "Evaluate Promotion Proof"}
          </button>
        </div>
      </form>

      {error && <div className="error-line">{error}</div>}

      {activeProof && (
        <div className="proof-box">
          <div className="proof-meta num">
            <span>proof_id: {activeProof.proof_id}</span>
            <span>expires: {formatIst(activeProof.expires_at)}</span>
            <span>phi_slip: {String(activeProof.metrics.phi_slip ?? "—")}×</span>
          </div>
          <div className="checks-grid">
            {Object.entries(activeProof.checks).map(([key, ok]) => (
              <div key={key} className={`check-card ${ok ? "check-ok" : "check-fail"}`}>
                {ok ? <CheckCircle2 size={14} /> : <XCircle size={14} />}
                <span className="num">{key}</span>
              </div>
            ))}
          </div>
        </div>
      )}

      {proofs.length > 0 && (
        <div className="table-wrap">
          <table className="watchlist-table data-table">
            <thead>
              <tr>
                <th>Proof ID</th>
                <th>Status</th>
                <th>Expires (IST)</th>
              </tr>
            </thead>
            <tbody>
              {proofs.map((p) => (
                <tr
                  key={p.proof_id}
                  className={`watchlist-row ${activeProof?.proof_id === p.proof_id ? "selected" : ""}`}
                  onClick={() => setActiveProof(p)}
                >
                  <td className="num">{p.proof_id}</td>
                  <td>
                    <span className={`badge ${p.passed ? "badge-fresh" : "badge-danger"}`}>
                      {p.passed ? "PASS" : "FAIL"}
                    </span>
                  </td>
                  <td className="num">{formatIst(p.expires_at)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </section>
  );
}
