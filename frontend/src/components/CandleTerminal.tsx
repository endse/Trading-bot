import { useEffect, useRef } from "react";
import {
  CandlestickSeries,
  ColorType,
  HistogramSeries,
  createChart,
  type IChartApi,
  type ISeriesApi,
  type UTCTimestamp,
} from "lightweight-charts";
import { CandlestickChart } from "lucide-react";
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

const IST_FORMATTER = new Intl.DateTimeFormat("en-IN", {
  timeZone: "Asia/Kolkata",
  hour: "2-digit",
  minute: "2-digit",
  hour12: false,
});

function toUtcTimestamp(iso: string): UTCTimestamp {
  return Math.floor(new Date(iso).getTime() / 1000) as UTCTimestamp;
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
  const chartRef = useRef<IChartApi | null>(null);
  const candleSeriesRef = useRef<ISeriesApi<"Candlestick"> | null>(null);
  const volumeSeriesRef = useRef<ISeriesApi<"Histogram"> | null>(null);

  useEffect(() => {
    const el = hostRef.current;
    if (!el) return;

    const chart = createChart(el, {
      width: el.clientWidth || 640,
      height: el.clientHeight || 410,
      layout: {
        background: { type: ColorType.Solid, color: "#0b0e13" },
        textColor: "#94a3b8",
        fontFamily: "JetBrains Mono, Consolas, monospace",
        fontSize: 11,
      },
      grid: {
        vertLines: { color: "rgba(30, 41, 59, 0.55)" },
        horzLines: { color: "rgba(30, 41, 59, 0.55)" },
      },
      timeScale: {
        timeVisible: true,
        secondsVisible: false,
        borderColor: "#1e293b",
        tickMarkFormatter: (time: number) => IST_FORMATTER.format(new Date(time * 1000)),
      },
      rightPriceScale: {
        borderColor: "#1e293b",
      },
      localization: {
        timeFormatter: (time: number) => `${IST_FORMATTER.format(new Date(time * 1000))} IST`,
      },
    });

    const candleSeries = chart.addSeries(
      CandlestickSeries,
      {
        upColor: "#10b981",
        downColor: "#ef4444",
        borderVisible: false,
        wickUpColor: "#10b981",
        wickDownColor: "#ef4444",
      },
      0
    );

    const volumeSeries = chart.addSeries(
      HistogramSeries,
      {
        color: "#38bdf8",
        priceFormat: { type: "volume" },
      },
      1
    );

    const panes = chart.panes();
    if (panes[1]) {
      panes[1].setHeight(96);
    }

    chartRef.current = chart;
    candleSeriesRef.current = candleSeries;
    volumeSeriesRef.current = volumeSeries;

    const observer = new ResizeObserver((entries) => {
      for (const entry of entries) {
        chart.applyOptions({
          width: Math.max(240, Math.floor(entry.contentRect.width)),
          height: Math.max(300, Math.floor(entry.contentRect.height)),
        });
      }
    });
    observer.observe(el);

    return () => {
      observer.disconnect();
      chart.remove();
      chartRef.current = null;
      candleSeriesRef.current = null;
      volumeSeriesRef.current = null;
    };
  }, []);

  useEffect(() => {
    const cs = candleSeriesRef.current;
    const vs = volumeSeriesRef.current;
    const chart = chartRef.current;
    if (!cs || !vs || !chart) return;

    const dedup = new Map<number, CandleItem>();
    for (const c of candles) {
      dedup.set(toUtcTimestamp(c.ts), c);
    }
    const sorted = Array.from(dedup.entries()).sort((a, b) => a[0] - b[0]);

    cs.setData(
      sorted.map(([t, c]) => ({
        time: t as UTCTimestamp,
        open: c.open,
        high: c.high,
        low: c.low,
        close: c.close,
      }))
    );

    vs.setData(
      sorted.map(([t, c]) => ({
        time: t as UTCTimestamp,
        value: c.volume,
        color: c.close >= c.open ? "rgba(16, 185, 129, 0.55)" : "rgba(239, 68, 68, 0.55)",
      }))
    );

    if (sorted.length > 0) {
      chart.timeScale().fitContent();
    }
  }, [candles]);

  return (
    <section className="panel terminal-panel" aria-label="Candlestick Terminal">
      <div className="panel-header">
        <span className="panel-title">
          <CandlestickChart size={15} color="#38bdf8" />
          {symbol} · Multi-Pane OHLCV Terminal (TradingView Lightweight Charts v5)
        </span>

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

      {error && <div className="error-line">{error}</div>}

      <div className="chart-host" ref={hostRef}>
        {candles.length === 0 && (
          <div className="chart-empty">
            <div className="num">
              {loading
                ? `Loading ${symbol} ${timeframe} bars...`
                : `No ${timeframe} (${priceBasis}) bars yet for ${symbol}`}
            </div>
            <div className="brand-sub">
              Use &quot;Inject Live Demo Tick&quot; in the watchlist or stream Kite ticks into /api/v1/ticks.
            </div>
          </div>
        )}
      </div>
    </section>
  );
}
