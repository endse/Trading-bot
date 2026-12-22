import { useCallback, useEffect, useRef, useState } from "react";
import {
  connectSseStream,
  fetchAllStates,
  fetchCandles,
  fetchHealth,
  fetchInstruments,
  fetchKillSwitch,
  fetchLiveStatus,
  fetchStatusData,
  postKillSwitch,
  postTick,
  type BenchmarkRowItem,
  type CandleItem,
  type HealthData,
  type KillSwitchState,
  type KiteSessionStatus,
  type LiveStatusData,
  type MarketStateItem,
  type PromotionProofItem,
  type StatusData,
} from "./api";
import { CandleTerminal } from "./components/CandleTerminal";
import { HarnessRunsPanel } from "./components/HarnessRunsPanel";
import { LiveCanaryPanel } from "./components/LiveCanaryPanel";
import { PromotionScorecardPanel } from "./components/PromotionScorecardPanel";
import { RiskAuditPanel } from "./components/RiskAuditPanel";
import { SystemOpsPanel } from "./components/SystemOpsPanel";
import { TopSafetyRail } from "./components/TopSafetyRail";
import { WatchlistPanel } from "./components/WatchlistPanel";

type CockpitTab = "terminal" | "harness" | "risk" | "canary";

export default function App() {
  const [activeTab, setActiveTab] = useState<CockpitTab>("terminal");
  const [liveStatus, setLiveStatus] = useState<LiveStatusData | null>(null);
  const [seedBaseline, setSeedBaseline] = useState<BenchmarkRowItem | null>(null);
  const [lastProofId, setLastProofId] = useState<string>("");
  const [sseStatus, setSseStatus] = useState<"connecting" | "live" | "disconnected">("connecting");
  const [streamGeneration, setStreamGeneration] = useState<number>(0);
  const [lastEventTs, setLastEventTs] = useState<string | null>(null);
  const [killSwitch, setKillSwitch] = useState<KillSwitchState>({
    active: false,
    reason: "Normal operation",
    updated_at: null,
    source: "operator",
  });
  const [health, setHealth] = useState<HealthData | null>(null);
  const [kiteSession, setKiteSession] = useState<KiteSessionStatus | null>(null);
  const [statusData, setStatusData] = useState<StatusData | null>(null);
  const [configuredSymbols, setConfiguredSymbols] = useState<string[]>([]);
  const [states, setStates] = useState<Record<string, MarketStateItem>>({});
  const [ephemeralTicks, setEphemeralTicks] = useState<number>(0);

  const [selectedSymbol, setSelectedSymbol] = useState<string>("RELIANCE");
  const [timeframe, setTimeframe] = useState<"1m" | "5m" | "15m">("5m");
  const [includeForming, setIncludeForming] = useState<boolean>(true);
  const [priceBasis, setPriceBasis] = useState<"ADJUSTED" | "RAW">("ADJUSTED");
  const [candles, setCandles] = useState<CandleItem[]>([]);
  const [candlesLoading, setCandlesLoading] = useState<boolean>(false);
  const [candlesError, setCandlesError] = useState<string | null>(null);
  const [oauthNotice, setOauthNotice] = useState<{ kind: "connected" | "error"; message: string } | null>(null);

  useEffect(() => {
    const params = new URLSearchParams(window.location.search);
    const kiteAuth = params.get("kite_auth");
    if (kiteAuth === "connected") {
      const uid = params.get("user_id") || "";
      const reused = params.get("reused") === "1";
      setOauthNotice({
        kind: "connected",
        message: reused
          ? `Kite session already active (${uid || "CONNECTED"}) — persisted in Redis until 05:55 IST`
          : uid
            ? `Kite session connected (${uid})`
            : "Kite session connected",
      });
      window.history.replaceState({}, document.title, window.location.pathname);
    } else if (kiteAuth === "error") {
      const reason = params.get("reason") || "unknown";
      setOauthNotice({
        kind: "error",
        message: `Kite OAuth failed (${reason}) — please retry Kite OAuth Login.`,
      });
      window.history.replaceState({}, document.title, window.location.pathname);
    }
  }, []);

  const chartFilterRef = useRef({ selectedSymbol, timeframe, includeForming, priceBasis });
  const candleLoadSeqRef = useRef<number>(0);
  useEffect(() => {
    chartFilterRef.current = { selectedSymbol, timeframe, includeForming, priceBasis };
  }, [selectedSymbol, timeframe, includeForming, priceBasis]);

  const loadSystemSnapshot = useCallback(async () => {
    try {
      const [h, s, inst, ks] = await Promise.all([
        fetchHealth(),
        fetchStatusData(),
        fetchInstruments(),
        fetchKillSwitch(),
      ]);
      setHealth(h);
      if (h.kite_session) {
        setKiteSession(h.kite_session);
      }
      setStatusData(s);
      setEphemeralTicks(s.ephemeral_ticks);
      setKillSwitch(ks);
      setConfiguredSymbols(inst.configured);
      if (inst.symbols.length > 0) {
        const fetched = await fetchAllStates(inst.symbols);
        setStates((prev) => ({ ...prev, ...fetched }));
      }
      try {
        const ls = await fetchLiveStatus();
        setLiveStatus(ls);
      } catch {
        // Optional live gate poll stays silent on transient error
      }
    } catch {
      // Transient backend poll error surfaced via SSE banner / health status
    }
  }, []);

  const loadCandles = useCallback(async () => {
    const seq = ++candleLoadSeqRef.current;
    setCandles([]);
    setCandlesLoading(true);
    setCandlesError(null);
    try {
      const rows = await fetchCandles({
        symbol: selectedSymbol,
        timeframe,
        includeForming,
        priceBasis,
      });
      if (candleLoadSeqRef.current === seq) {
        setCandles(rows);
      }
    } catch (err) {
      if (candleLoadSeqRef.current === seq) {
        setCandlesError(err instanceof Error ? err.message : "Failed loading candles");
      }
    } finally {
      if (candleLoadSeqRef.current === seq) {
        setCandlesLoading(false);
      }
    }
  }, [selectedSymbol, timeframe, includeForming, priceBasis]);

  useEffect(() => {
    void loadSystemSnapshot();
    const id = window.setInterval(() => void loadSystemSnapshot(), 15000);
    return () => window.clearInterval(id);
  }, [loadSystemSnapshot]);

  useEffect(() => {
    void loadCandles();
  }, [loadCandles]);

  useEffect(() => {
    const ctrl = new AbortController();
    connectSseStream(
      {
        onStatusChange: setSseStatus,
        onSnapshot: (snap) => {
          setLastEventTs(snap.timestamp);
          setStates((prev) => ({ ...prev, ...snap.states }));
          setKillSwitch(snap.kill_switch);
          setEphemeralTicks(snap.ephemeral_ticks);
          if (snap.kite_session) {
            setKiteSession(snap.kite_session);
          }
        },
        onTick: (tickEvt) => {
          setLastEventTs(tickEvt.state.timestamp);
          setStates((prev) => ({ ...prev, [tickEvt.symbol]: tickEvt.state }));
          setEphemeralTicks(tickEvt.ephemeral_ticks);
          const { selectedSymbol: sym, timeframe: tf, includeForming: incForm, priceBasis: basis } =
            chartFilterRef.current;
          if (tickEvt.symbol === sym) {
            const matching = tickEvt.candles.filter((c) => c.timeframe === tf && c.price_basis === basis);
            if (matching.length > 0) {
              setCandles((prev) => {
                const map = new Map<string, CandleItem>();
                for (const c of prev) map.set(c.ts, c);
                for (const c of matching) {
                  if (c.is_closed || incForm) {
                    map.set(c.ts, c);
                  }
                }
                return Array.from(map.values()).sort((a, b) => a.ts.localeCompare(b.ts));
              });
            }
          }
        },
        onKillSwitch: (ks) => {
          setKillSwitch(ks);
        },
        onHeartbeat: (hb) => {
          setLastEventTs(hb.timestamp);
          setEphemeralTicks(hb.ephemeral_ticks);
        },
      },
      ctrl.signal
    );
    return () => ctrl.abort();
  }, [streamGeneration]);

  const handleActivateKillSwitch = async () => {
    const updated = await postKillSwitch("ACTIVATE", "Operator cockpit emergency hold-to-kill");
    setKillSwitch(updated);
  };

  const handleResetKillSwitch = async () => {
    const updated = await postKillSwitch("RESET", "Operator reset from cockpit");
    setKillSwitch(updated);
  };

  const handleInjectDemoTick = async (symbol: string, currentPrice?: number) => {
    const base = currentPrice || 1300.0;
    const jitter = Number(((Math.random() - 0.45) * 4.5).toFixed(2));
    const ltp = Number(Math.max(10.0, base + jitter).toFixed(2));
    const deltaVol = Math.floor(50 + Math.random() * 250);
    await postTick({
      symbol,
      instrument_token: states[symbol]?.instrument_token || 738561,
      ltp,
      volume: (states[symbol]?.volume || 1000) + deltaVol,
      volume_delta: deltaVol,
      timestamp: new Date().toISOString(),
      bid: Number((ltp - 0.1).toFixed(2)),
      ask: Number((ltp + 0.1).toFixed(2)),
    });
  };

  return (
    <div className="app-shell">
      <TopSafetyRail
        sseStatus={sseStatus}
        killSwitch={killSwitch}
        lastEventTs={lastEventTs}
        kiteSession={kiteSession ?? health?.kite_session ?? null}
        oauthNotice={oauthNotice}
        onDismissOauthNotice={() => setOauthNotice(null)}
        onActivateKillSwitch={handleActivateKillSwitch}
        onResetKillSwitch={handleResetKillSwitch}
      />

      <nav className="tab-bar" aria-label="Operator cockpit sections">
        {(
          [
            ["terminal", "Market Terminal"],
            ["harness", "Harness & Benchmark"],
            ["risk", "Risk & Floor"],
            ["canary", "Promotion & Canary"],
          ] as const
        ).map(([id, label]) => (
          <button
            key={id}
            type="button"
            className={`tab-btn ${activeTab === id ? "tab-btn-active" : ""}`}
            onClick={() => setActiveTab(id)}
            aria-current={activeTab === id ? "page" : undefined}
          >
            {label}
          </button>
        ))}
      </nav>

      {activeTab === "terminal" && (
        <main className="cockpit-grid">
          <WatchlistPanel
            configuredSymbols={configuredSymbols}
            states={states}
            selectedSymbol={selectedSymbol}
            onSelectSymbol={setSelectedSymbol}
            onInjectDemoTick={handleInjectDemoTick}
          />

          <CandleTerminal
            symbol={selectedSymbol}
            timeframe={timeframe}
            includeForming={includeForming}
            priceBasis={priceBasis}
            candles={candles}
            loading={candlesLoading}
            error={candlesError}
            onTimeframeChange={setTimeframe}
            onIncludeFormingChange={setIncludeForming}
            onPriceBasisChange={setPriceBasis}
          />

          <SystemOpsPanel
            health={health}
            statusData={statusData}
            ephemeralTicks={ephemeralTicks}
            liveStatus={liveStatus}
            onTokenSaved={() => {
              setStreamGeneration((g) => g + 1);
              void loadSystemSnapshot();
            }}
          />
        </main>
      )}

      {activeTab === "harness" && (
        <main className="stage-container">
          <HarnessRunsPanel
            onSelectBenchmarkBaseline={(row) => {
              setSeedBaseline(row);
              setActiveTab("canary");
            }}
          />
        </main>
      )}

      {activeTab === "risk" && (
        <main className="stage-container">
          <RiskAuditPanel />
        </main>
      )}

      {activeTab === "canary" && (
        <main className="stage-container">
          <div className="stage-stack">
            <PromotionScorecardPanel
              key={seedBaseline ? `${seedBaseline.genome_id}-${seedBaseline.run_id}` : "default"}
              seedBaseline={seedBaseline}
              onProofCreated={(proof: PromotionProofItem) => setLastProofId(proof.proof_id)}
            />
            <LiveCanaryPanel
              suggestedProofId={lastProofId}
              onStatusUpdated={setLiveStatus}
            />
          </div>
        </main>
      )}
    </div>
  );
}
