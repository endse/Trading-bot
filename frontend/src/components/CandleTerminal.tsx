import { useEffect, useMemo, useRef, useState } from "react";
import {
  dispose,
  init,
  LineType,
  TooltipShowRule,
  TooltipShowType,
  type Chart,
  type KLineData,
} from "klinecharts";
import {
  Activity,
  CandlestickChart,
  Minus,
  MoveUpRight,
  SlidersHorizontal,
  Trash2,
  TrendingUp,
} from "lucide-react";
import type { CandleItem } from "../api";

interface CandleTerminalProps {
  symbol: string;
  timeframe: "1m" | "5m" | "15m";
  includeForming: boolean;
  priceBasis: "ADJUSTED" | "RAW";
  candles: CandleItem[];
  loading: boolean;
  error: string | null;
  onTimeframeChange: (tf: "1m" | "5m" | "15m") => void;
  onIncludeFormingChange: (val: boolean) => void;
  onPriceBasisChange: (val: "ADJUSTED" | "RAW") => void;
}

type OverlayTool = "segment" | "horizontalStraightLine" | "rayLine" | "fibonacciLine";

interface IndicatorToggle {
  name: string;
  label: string;
  pane: "candle_pane" | "sub";
  defaultOn: boolean;
}

const INDICATOR_TOGGLES: IndicatorToggle[] = [
  { name: "EMA", label: "EMA", pane: "candle_pane", defaultOn: true },
  { name: "BOLL", label: "BOLL", pane: "candle_pane", defaultOn: false },
  { name: "VOL", label: "VOL", pane: "sub", defaultOn: true },
  { name: "RSI", label: "RSI", pane: "sub", defaultOn: false },
  { name: "MACD", label: "MACD", pane: "sub", defaultOn: false },
];

const DRAWING_TOOLS: { name: OverlayTool; label: string; icon: "trend" | "hline" | "ray" | "fib" }[] = [
  { name: "segment", label: "Trend", icon: "trend" },
  { name: "horizontalStraightLine", label: "H-Line", icon: "hline" },
  { name: "rayLine", label: "Ray", icon: "ray" },
  { name: "fibonacciLine", label: "Fib", icon: "fib" },
];

function toKLineData(candles: CandleItem[]): KLineData[] {
  const dedup = new Map<number, CandleItem>();
  for (const c of candles) {
    dedup.set(new Date(c.ts).getTime(), c);
  }
  return Array.from(dedup.entries())
    .sort((a, b) => a[0] - b[0])
    .map(([ts, c]) => ({
      timestamp: ts,
      open: c.open,
      high: c.high,
      low: c.low,
      close: c.close,
      volume: c.volume,
    }));
}

export function CandleTerminal({
  symbol,
  timeframe,
  includeForming,
  priceBasis,
  candles,
  loading,
  error,
  onTimeframeChange,
  onIncludeFormingChange,
  onPriceBasisChange,
}: CandleTerminalProps) {
  const hostRef = useRef<HTMLDivElement | null>(null);
  const chartRef = useRef<Chart | null>(null);
  const paneIdsRef = useRef<Record<string, string>>({});
  const lastSeriesKeyRef = useRef<string>("");
  const lastCountRef = useRef<number>(0);
  const lastFirstOpenRef = useRef<number | null>(null);
  const lastFirstTsRef = useRef<number | null>(null);

  const [activeIndicators, setActiveIndicators] = useState<Record<string, boolean>>(() => {
    const initial: Record<string, boolean> = {};
    for (const item of INDICATOR_TOGGLES) {
      initial[item.name] = item.defaultOn;
    }
    return initial;
  });
  const [activeTool, setActiveTool] = useState<OverlayTool | null>(null);

  const filteredCandles = useMemo(
    () =>
      candles.filter(
        (c) =>
          c.symbol.toUpperCase() === symbol.toUpperCase() &&
          c.timeframe === timeframe &&
          c.price_basis === priceBasis &&
          (c.is_closed || includeForming)
      ),
    [candles, symbol, timeframe, priceBasis, includeForming]
  );

  const bars = useMemo(() => toKLineData(filteredCandles), [filteredCandles]);

  const headerStats = useMemo(() => {
    if (bars.length === 0) return null;
    const latest = bars[bars.length - 1];
    const first = bars[0];
    const diff = latest.close - first.open;
    const pct = first.open > 0 ? (diff / first.open) * 100 : 0;
    return {
      ltp: latest.close,
      diff,
      pct,
      up: diff >= 0,
      volume: latest.volume ?? 0,
      bars: bars.length,
    };
  }, [bars]);

  // Mount KLineCharts v9 instance once
  useEffect(() => {
    const el = hostRef.current;
    if (!el) return;

    const chart = init(el, {
      locale: "en-US",
      timezone: "Asia/Kolkata",
      styles: {
        grid: {
          show: true,
          horizontal: {
            show: true,
            size: 1,
            color: "rgba(30, 41, 59, 0.7)",
            style: LineType.Dashed,
            dashedValue: [3, 3],
          },
          vertical: {
            show: true,
            size: 1,
            color: "rgba(30, 41, 59, 0.45)",
            style: LineType.Dashed,
            dashedValue: [3, 3],
          },
        },
        candle: {
          bar: {
            upColor: "#10b981",
            downColor: "#ef4444",
            noChangeColor: "#94a3b8",
            upBorderColor: "#10b981",
            downBorderColor: "#ef4444",
            noChangeBorderColor: "#94a3b8",
            upWickColor: "#10b981",
            downWickColor: "#ef4444",
            noChangeWickColor: "#94a3b8",
          },
          priceMark: {
            show: true,
            high: { show: true, color: "#94a3b8", textSize: 10 },
            low: { show: true, color: "#94a3b8", textSize: 10 },
            last: {
              show: true,
              upColor: "#10b981",
              downColor: "#ef4444",
              noChangeColor: "#94a3b8",
              line: { show: true, style: LineType.Dashed, dashedValue: [4, 4], size: 1 },
              text: { show: true, size: 11, color: "#0b0e13", family: "JetBrains Mono, Consolas, monospace" },
            },
          },
          tooltip: {
            showRule: TooltipShowRule.Always,
            showType: TooltipShowType.Standard,
            text: {
              size: 11,
              family: "JetBrains Mono, Consolas, monospace",
              color: "#cbd5e1",
              marginTop: 6,
              marginLeft: 8,
            },
          },
        },
        indicator: {
          bars: [
            {
              upColor: "rgba(16, 185, 129, 0.55)",
              downColor: "rgba(239, 68, 68, 0.55)",
              noChangeColor: "rgba(148, 163, 184, 0.45)",
            },
          ],
          lines: [
            { style: LineType.Solid, smooth: false, size: 1.5, color: "#38bdf8" },
            { style: LineType.Solid, smooth: false, size: 1.5, color: "#f59e0b" },
            { style: LineType.Solid, smooth: false, size: 1.5, color: "#a78bfa" },
            { style: LineType.Solid, smooth: false, size: 1.5, color: "#2dd4bf" },
          ],
          tooltip: {
            showRule: TooltipShowRule.Always,
            showName: true,
            showParams: true,
            text: {
              size: 10,
              family: "JetBrains Mono, Consolas, monospace",
              color: "#94a3b8",
            },
          },
        },
        xAxis: {
          axisLine: { show: true, color: "#1e293b" },
          tickLine: { show: true, color: "#1e293b" },
          tickText: { color: "#94a3b8", size: 11, family: "JetBrains Mono, Consolas, monospace" },
        },
        yAxis: {
          axisLine: { show: true, color: "#1e293b" },
          tickLine: { show: true, color: "#1e293b" },
          tickText: { color: "#94a3b8", size: 11, family: "JetBrains Mono, Consolas, monospace" },
        },
        separator: {
          size: 1,
          color: "#1e293b",
          activeBackgroundColor: "rgba(56, 189, 248, 0.2)",
        },
        crosshair: {
          show: true,
          horizontal: {
            line: { style: LineType.Dashed, dashedValue: [4, 2], size: 1, color: "#475569" },
            text: { backgroundColor: "#1e293b", color: "#e2e8f0", size: 11, family: "JetBrains Mono, Consolas, monospace" },
          },
          vertical: {
            line: { style: LineType.Dashed, dashedValue: [4, 2], size: 1, color: "#475569" },
            text: { backgroundColor: "#1e293b", color: "#e2e8f0", size: 11, family: "JetBrains Mono, Consolas, monospace" },
          },
        },
      },
    });

    if (!chart) return;
    chart.setOffsetRightDistance(36);
    chart.setBarSpace(16);

    // Enable default indicators (EMA overlay + VOL sub-pane)
    chart.createIndicator("EMA", false, { id: "candle_pane" });
    const volPaneId = chart.createIndicator("VOL", false, { height: 105 });
    if (volPaneId) {
      paneIdsRef.current.VOL = volPaneId;
    }

    chartRef.current = chart;

    const observer = new ResizeObserver(() => {
      chart.resize();
    });
    observer.observe(el);

    return () => {
      observer.disconnect();
      paneIdsRef.current = {};
      chartRef.current = null;
      dispose(el);
    };
  }, []);

  // Push full dataset on series switch, incremental bar update on live SSE ticks
  useEffect(() => {
    const chart = chartRef.current;
    if (!chart) return;

    const seriesKey = `${symbol}|${timeframe}|${priceBasis}|${includeForming}`;
    if (bars.length === 0) {
      chart.clearData();
      lastSeriesKeyRef.current = seriesKey;
      lastCountRef.current = 0;
      lastFirstOpenRef.current = null;
      lastFirstTsRef.current = null;
      return;
    }

    const firstBar = bars[0];
    const isSameSeries =
      lastSeriesKeyRef.current === seriesKey &&
      lastFirstTsRef.current === firstBar.timestamp &&
      lastFirstOpenRef.current === firstBar.open;
    const isIncremental =
      isSameSeries &&
      lastCountRef.current > 0 &&
      bars.length >= lastCountRef.current &&
      bars.length - lastCountRef.current <= 1;

    if (isIncremental) {
      chart.updateData(bars[bars.length - 1]);
    } else {
      chart.applyNewData(bars);
      chart.setBarSpace(bars.length <= 30 ? 22 : bars.length <= 60 ? 14 : 10);
      chart.scrollToRealTime();
    }

    lastSeriesKeyRef.current = seriesKey;
    lastCountRef.current = bars.length;
    lastFirstTsRef.current = firstBar.timestamp;
    lastFirstOpenRef.current = firstBar.open;
  }, [bars, symbol, timeframe, priceBasis, includeForming]);

  const toggleIndicator = (cfg: IndicatorToggle) => {
    const chart = chartRef.current;
    if (!chart) return;
    const currentlyOn = Boolean(activeIndicators[cfg.name]);

    if (currentlyOn) {
      const targetPane = cfg.pane === "candle_pane" ? "candle_pane" : paneIdsRef.current[cfg.name];
      if (targetPane) {
        chart.removeIndicator(targetPane, cfg.name);
      }
      if (cfg.pane === "sub") {
        delete paneIdsRef.current[cfg.name];
      }
      setActiveIndicators((prev) => ({ ...prev, [cfg.name]: false }));
    } else {
      if (cfg.pane === "candle_pane") {
        chart.createIndicator(cfg.name, true, { id: "candle_pane" });
      } else {
        const createdPaneId = chart.createIndicator(cfg.name, false, { height: 96 });
        if (createdPaneId) {
          paneIdsRef.current[cfg.name] = createdPaneId;
        }
      }
      setActiveIndicators((prev) => ({ ...prev, [cfg.name]: true }));
    }
  };

  const selectDrawingTool = (tool: OverlayTool) => {
    const chart = chartRef.current;
    if (!chart) return;
    setActiveTool(tool);
    chart.createOverlay({
      name: tool,
      onDrawEnd: () => {
        setActiveTool(null);
        return true;
      },
    });
  };

  const clearDrawings = () => {
    chartRef.current?.removeOverlay();
    setActiveTool(null);
  };

  return (
    <section className="panel terminal-panel" aria-label="Candlestick Terminal">
      <div className="panel-header terminal-header">
        <div className="terminal-title-group">
          <span className="panel-title">
            <CandlestickChart size={15} color="#38bdf8" />
            <span>{symbol}</span>
          </span>
          {headerStats ? (
            <div className="live-quote-strip num">
              <span className="quote-ltp">{headerStats.ltp.toFixed(2)}</span>
              <span className={`quote-chg ${headerStats.up ? "up" : "down"}`}>
                {headerStats.up ? "+" : ""}
                {headerStats.diff.toFixed(2)} ({headerStats.up ? "+" : ""}
                {headerStats.pct.toFixed(2)}%)
              </span>
              <span className="brand-sub">{headerStats.bars} bars · IST</span>
            </div>
          ) : (
            <span className="brand-sub">KLineCharts v9 · Apache-2.0</span>
          )}
        </div>

        <div className="toolbar-group">
          {(["1m", "5m", "15m"] as const).map((tf) => (
            <button
              key={tf}
              type="button"
              className={`btn btn-sm ${timeframe === tf ? "btn-active" : ""}`}
              onClick={() => onTimeframeChange(tf)}
            >
              {tf}
            </button>
          ))}

          <button
            type="button"
            className={`btn btn-sm ${includeForming ? "btn-active" : ""}`}
            onClick={() => onIncludeFormingChange(!includeForming)}
            title="Include open forming intraday bar"
          >
            Forming: {includeForming ? "ON" : "OFF"}
          </button>

          <button
            type="button"
            className="btn btn-sm"
            onClick={() => onPriceBasisChange(priceBasis === "ADJUSTED" ? "RAW" : "ADJUSTED")}
            title="Switch between corporate-action ADJUSTED and RAW simulation candles"
          >
            Basis: {priceBasis}
          </button>
        </div>
      </div>

      <div className="chart-subbar">
        <div className="toolbar-group">
          <span className="subbar-label">
            <SlidersHorizontal size={12} /> Indicators
          </span>
          {INDICATOR_TOGGLES.map((ind) => (
            <button
              key={ind.name}
              type="button"
              className={`chip ${activeIndicators[ind.name] ? "chip-active" : ""}`}
              onClick={() => toggleIndicator(ind)}
            >
              {ind.label}
            </button>
          ))}
        </div>

        <div className="toolbar-group">
          <span className="subbar-label">
            <Activity size={12} /> Draw
          </span>
          {DRAWING_TOOLS.map((tool) => (
            <button
              key={tool.name}
              type="button"
              className={`chip ${activeTool === tool.name ? "chip-active" : ""}`}
              onClick={() => selectDrawingTool(tool.name)}
              title={`Click chart points to draw ${tool.label}`}
            >
              {tool.icon === "trend" && <TrendingUp size={11} />}
              {tool.icon === "hline" && <Minus size={11} />}
              {tool.icon === "ray" && <MoveUpRight size={11} />}
              {tool.icon === "fib" && <SlidersHorizontal size={11} />}
              {tool.label}
            </button>
          ))}
          <button
            type="button"
            className="chip chip-danger"
            onClick={clearDrawings}
            title="Remove all drawn overlays"
          >
            <Trash2 size={11} /> Clear
          </button>
        </div>
      </div>

      {error && <div className="error-line">{error}</div>}

      <div className="chart-host-wrap">
        <div className="chart-host kline-host" ref={hostRef} />
        {bars.length === 0 && (
          <div className="chart-empty">
            <div className="num">
              {loading
                ? `Loading ${symbol} ${timeframe} bars...`
                : `No ${timeframe} (${priceBasis}) bars yet for ${symbol}`}
            </div>
            <div className="brand-sub">
              Start scripts/sim_feed.py or click &quot;Inject Live Demo Tick&quot; to stream OHLCV bars.
            </div>
          </div>
        )}
      </div>
    </section>
  );
}
