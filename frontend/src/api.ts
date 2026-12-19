import { fetchEventSource } from "@microsoft/fetch-event-source";

export interface ApiEnvelope<T> {
  success: boolean;
  data: T | null;
  meta: {
    request_id: string;
    timestamp: string;
    next_cursor: string | null;
    has_more: boolean | null;
  };
  error: {
    code: string;
    message: string;
    details?: unknown;
  } | null;
}

export interface KiteSessionStatus {
  connected: boolean;
  user_id: string | null;
  mode: string | null;
}

export interface HealthData {
  status: string;
  timestamp: string;
  app_env: string;
  redis: boolean;
  postgres: boolean;
  pool_stats: Record<string, unknown>;
  kite_session?: KiteSessionStatus;
}

export interface MarketStateItem {
  symbol: string;
  instrument_token: number;
  ltp: number;
  volume: number;
  volume_delta: number;
  timestamp: string | null;
  bid: number;
  ask: number;
  spread: number;
  is_circuit_locked: boolean;
  lower_circuit: number | null;
  upper_circuit: number | null;
  market_data_status: "FRESH" | "STALE" | "DISCONNECTED";
}

export interface CandleItem {
  symbol: string;
  instrument_token: number;
  timeframe: string;
  ts: string;
  open: number;
  high: number;
  low: number;
  close: number;
  volume: number;
  price_basis: "RAW" | "ADJUSTED";
  volume_basis: "DELTA" | "CUMULATIVE";
  is_closed: boolean;
  source: string;
}

export interface KillSwitchState {
  active: boolean;
  reason: string;
  updated_at: string | null;
  source: string;
}

export interface StatusData {
  instruments: number;
  fresh: number;
  stale: number;
  disconnected: number;
  ephemeral_ticks: number;
  redis: boolean;
  postgres: boolean;
}

export interface InstrumentsData {
  symbols: string[];
  configured: string[];
}

const TOKEN_STORAGE_KEY = "tradingbot_operator_token";

export function getOperatorToken(): string {
  try {
    return window.sessionStorage.getItem(TOKEN_STORAGE_KEY) || "";
  } catch {
    return "";
  }
}

export function setOperatorToken(token: string): void {
  try {
    if (token.trim()) {
      window.sessionStorage.setItem(TOKEN_STORAGE_KEY, token.trim());
    } else {
      window.sessionStorage.removeItem(TOKEN_STORAGE_KEY);
    }
  } catch {
    // Ignore storage unavailability
  }
}

function buildHeaders(includeJson = false): Record<string, string> {
  const headers: Record<string, string> = {};
  if (includeJson) {
    headers["Content-Type"] = "application/json";
  }
  const token = getOperatorToken();
  if (token) {
    headers["Authorization"] = `Bearer ${token}`;
  }
  return headers;
}

async function requestApi<T>(path: string, init?: RequestInit): Promise<T> {
  const resp = await fetch(path, init);
  const body = (await resp.json()) as ApiEnvelope<T>;
  if (!resp.ok || !body.success) {
    const errMsg = body?.error ? `${body.error.code}: ${body.error.message}` : `HTTP ${resp.status}`;
    throw new Error(errMsg);
  }
  return body.data as T;
}

export const fetchHealth = () => requestApi<HealthData>("/api/v1/health");
export const fetchStatusData = () => requestApi<StatusData>("/api/v1/status/data");
export const fetchInstruments = () => requestApi<InstrumentsData>("/api/v1/instruments");
export const fetchKillSwitch = () => requestApi<KillSwitchState>("/api/v1/kill-switch");

export async function fetchAllStates(symbols: string[]): Promise<Record<string, MarketStateItem>> {
  const entries = await Promise.all(
    symbols.map(async (sym) => {
      try {
        const st = await requestApi<MarketStateItem>(`/api/v1/markets/${encodeURIComponent(sym)}`);
        return [st.symbol, st] as const;
      } catch {
        return null;
      }
    })
  );
  const map: Record<string, MarketStateItem> = {};
  for (const item of entries) {
    if (item) {
      map[item[0]] = item[1];
    }
  }
  return map;
}

export async function fetchCandles(params: {
  symbol: string;
  timeframe: "1m" | "5m" | "15m";
  includeForming: boolean;
  priceBasis: "ADJUSTED" | "RAW";
}): Promise<CandleItem[]> {
  const qs = new URLSearchParams({
    timeframe: params.timeframe,
    include_forming: String(params.includeForming),
    price_basis: params.priceBasis,
    limit: "500",
  });
  return requestApi<CandleItem[]>(`/api/v1/candles/${encodeURIComponent(params.symbol)}?${qs.toString()}`);
}

export async function postKillSwitch(action: "ACTIVATE" | "RESET", reason: string): Promise<KillSwitchState> {
  return requestApi<KillSwitchState>("/api/v1/kill-switch", {
    method: "POST",
    headers: buildHeaders(true),
    body: JSON.stringify({ action, reason }),
  });
}

export async function postTick(payload: {
  symbol: string;
  instrument_token: number;
  ltp: number;
  volume: number;
  volume_delta: number;
  timestamp: string;
  bid: number;
  ask: number;
}): Promise<{ status: string; symbol: string; ltp: number }> {
  return requestApi("/api/v1/ticks", {
    method: "POST",
    headers: buildHeaders(true),
    body: JSON.stringify(payload),
  });
}

export interface StreamCallbacks {
  onStatusChange: (status: "connecting" | "live" | "disconnected") => void;
  onSnapshot: (payload: {
    timestamp: string;
    states: Record<string, MarketStateItem>;
    kill_switch: KillSwitchState;
    ephemeral_ticks: number;
    kite_session?: KiteSessionStatus;
  }) => void;
  onTick: (payload: {
    symbol: string;
    state: MarketStateItem;
    candles: CandleItem[];
    ephemeral_ticks: number;
  }) => void;
  onKillSwitch: (payload: KillSwitchState) => void;
  onHeartbeat: (payload: { timestamp: string; ephemeral_ticks: number }) => void;
}

export function connectSseStream(callbacks: StreamCallbacks, signal: AbortSignal): void {
  callbacks.onStatusChange("connecting");
  void fetchEventSource("/api/v1/stream", {
    method: "GET",
    headers: buildHeaders(false),
    signal,
    openWhenHidden: true,
    async onopen(resp) {
      if (resp.ok) {
        callbacks.onStatusChange("live");
      } else {
        callbacks.onStatusChange("disconnected");
        throw new Error(`SSE HTTP ${resp.status}`);
      }
    },
    onmessage(msg) {
      if (!msg.data) return;
      try {
        const parsed = JSON.parse(msg.data);
        if (msg.event === "snapshot") callbacks.onSnapshot(parsed);
        else if (msg.event === "tick") callbacks.onTick(parsed);
        else if (msg.event === "killswitch") callbacks.onKillSwitch(parsed);
        else if (msg.event === "heartbeat") callbacks.onHeartbeat(parsed);
      } catch {
        // Ignore malformed SSE payload
      }
    },
    onclose() {
      callbacks.onStatusChange("disconnected");
    },
    onerror() {
      callbacks.onStatusChange("disconnected");
    },
  });
}
