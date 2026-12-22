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

export interface SessionInfoPayload {
  phase: string;
  ist_date: string;
  ist_time: string;
  is_trading_day: boolean;
  mis_entry_allowed: boolean;
  cnc_entry_allowed: boolean;
  mis_force_flatten: boolean;
  cas_window_active: boolean;
}

export interface RiskStatusData {
  timestamp: string;
  session: SessionInfoPayload;
  kill_switch: KillSwitchState;
  active_bot_halts: Array<{ run_id: string; bot_id: string; risk_state: string }>;
  hard_limits: Record<string, string | number | boolean>;
}

export interface RiskEventItem {
  id?: number;
  run_id?: string;
  bot_id?: string;
  symbol?: string | null;
  severity: string;
  rule_code: string;
  decision: string;
  reason?: string;
  detail?: Record<string, unknown>;
  event_ts?: string;
  ts?: string;
}

export interface GenomeItem {
  genome_id: string;
  name: string;
  generation: number;
  compiled_policy_version: string;
  product: "MIS" | "CNC";
  symbols: string[];
  primary_family: string;
  entry_threshold: number;
  niche_target: {
    regime: string;
    horizon_class: string;
    turnover_bin: string;
  };
}

export interface RunSummaryItem {
  run_id: string;
  portfolio_id: string;
  bot_id: string;
  genome_id: string;
  genome_name: string;
  mode: string;
  data_source: string;
  status: string;
  events_processed: number;
  trades_count: number;
  final_cash: string;
  final_equity: string;
  net_pnl: string;
  total_costs_inr: string;
  max_drawdown_pct: number;
  win_rate: number;
  sharpe_daily: number;
  risk_events_count: number;
  started_ts: string | null;
  ended_ts: string | null;
}

export interface PortfolioSnapshot {
  run_id: string;
  portfolio_id: string;
  bot_id: string;
  genome_id: string;
  cash: string;
  reserved_cash: string;
  equity: string;
  day_start_equity: string;
  hwm: string;
  cppi_floor: string;
  realized_pnl_today: string;
  unrealized_pnl: string;
  trades_today: number;
  risk_state: string;
  size_multiplier: string;
  positions: Array<{
    symbol: string;
    product: string;
    qty: number;
    avg_entry_price: string;
    stop_loss_price: string | null;
    breakeven_locked: boolean;
  }>;
  roundtrip_trades: Array<{
    symbol: string;
    product: string;
    qty: number;
    entry_price: string;
    exit_price: string;
    gross_pnl: string;
    total_cost: string;
    net_pnl: string;
    exit_reason: string;
  }>;
}

export interface BenchmarkRowItem {
  genome_id: string;
  genome_name: string;
  primary_family: string;
  product: "MIS" | "CNC";
  run_id: string;
  status: string;
  trades_count: number;
  final_equity: string;
  net_pnl: string;
  total_costs_inr: string;
  max_drawdown_pct: number;
  win_rate: number;
  sharpe_annualized: number;
  wfe: number;
  cpcv_median_sharpe_15x: number;
  cpcv_losing_paths: number;
  dsr: number;
  min_trl: number | null;
  t_obs: number;
  pbo: number;
  spa_p_value: number;
  perm_p_value: number;
  stress_15x_sharpe: number;
  stress_15x_profitable_ratio: number;
  passed_7_stage_gate: boolean;
  stage_checks: Record<string, boolean>;
  failed_stages: string[];
  trade_returns_bps: number[];
}

export interface BenchmarkReportData {
  benchmark_id: string;
  data_source: string;
  timeframe: string;
  price_basis: string;
  symbols: string[];
  products: string[];
  sessions_evaluated: number;
  n_trials_logged: number;
  recommended_genome_id: string | null;
  recommended_product: string | null;
  any_baseline_passed_gate: boolean;
  rows: BenchmarkRowItem[];
  promotion_evidence_template: Record<string, unknown>;
  generated_at: string;
}

export interface PromotionProofItem {
  proof_id: string;
  genome_id: string;
  backtest_run_id: string;
  paper_run_ids: string[];
  passed: boolean;
  checks: Record<string, boolean>;
  failed_checks: string[];
  metrics: Record<string, unknown>;
  created_at: string;
  expires_at: string;
}

export interface LiveStatusData {
  live_trading_enabled: boolean;
  live_capital_cap_inr: string;
  kill_switch: KillSwitchState;
  unlock: {
    all_locks_open: boolean;
    locks: Record<string, boolean>;
    missing_locks: string[];
    effective_capital_cap_inr: string;
    lease_expires_at: string | null;
    proof_id: string | null;
  };
  canary_states: Array<{
    genome_id: string;
    current_stage: number;
    allocation_pct: string;
    capital_cap_inr: string;
    max_positions: number;
    daily_loss_cap_inr: string | null;
    stage_profitable_sessions: number;
    stage_live_trades: number;
    demotion_reason: string | null;
    last_demoted_at: string | null;
  }>;
  last_reconciliation: {
    ok: boolean;
    in_grace_window: boolean;
    hard_halt_required: boolean;
    cash_drift_inr: string;
    reason: string;
  } | null;
  stored_proofs_count: number;
}

export const fetchRiskStatus = () => requestApi<RiskStatusData>("/api/v1/risk/status");

export function fetchRiskEvents(params?: { run_id?: string; severity?: string; limit?: number }): Promise<RiskEventItem[]> {
  const qs = new URLSearchParams();
  if (params?.run_id) qs.set("run_id", params.run_id);
  if (params?.severity && params.severity !== "ALL") qs.set("severity", params.severity);
  if (params?.limit) qs.set("limit", String(params.limit));
  const suffix = qs.toString() ? `?${qs.toString()}` : "";
  return requestApi<RiskEventItem[]>(`/api/v1/risk/events${suffix}`);
}

export function postRiskKillSwitch(action: "ACTIVATE" | "RESET", reason: string): Promise<KillSwitchState> {
  return requestApi<KillSwitchState>("/api/v1/risk/kill-switch", {
    method: "POST",
    headers: buildHeaders(true),
    body: JSON.stringify({ action, reason }),
  });
}

export const fetchGenomes = () => requestApi<GenomeItem[]>("/api/v1/harness/genomes");
export const fetchRuns = () => requestApi<RunSummaryItem[]>("/api/v1/harness/runs");
export const fetchLatestBenchmark = () => requestApi<BenchmarkReportData | null>("/api/v1/harness/benchmark/latest");
export const fetchPromotions = () => requestApi<PromotionProofItem[]>("/api/v1/harness/promotions");

export function createRun(payload: {
  mode: "BACKTEST" | "PAPER_LIVE";
  data_source: "SYNTHETIC" | "POSTGRES";
  genome_id?: string;
  initial_cash: number;
  seed: number;
  symbols?: string[];
  bars?: number;
  product: "MIS" | "CNC";
  timeframe?: "1m" | "5m" | "15m";
  price_basis?: "ADJUSTED" | "RAW";
  start_date?: string;
  end_date?: string;
}): Promise<RunSummaryItem> {
  return requestApi<RunSummaryItem>("/api/v1/harness/runs", {
    method: "POST",
    headers: buildHeaders(true),
    body: JSON.stringify(payload),
  });
}

export function stopRun(runId: string): Promise<RunSummaryItem> {
  return requestApi<RunSummaryItem>(`/api/v1/harness/runs/${encodeURIComponent(runId)}/stop`, {
    method: "POST",
    headers: buildHeaders(true),
  });
}

export function fetchPortfolio(runId: string, botId: string): Promise<PortfolioSnapshot> {
  return requestApi<PortfolioSnapshot>(
    `/api/v1/harness/portfolios/${encodeURIComponent(runId)}/${encodeURIComponent(botId)}`
  );
}

export function runBenchmark(payload: {
  data_source: "SYNTHETIC" | "POSTGRES";
  symbols?: string[];
  products: Array<"MIS" | "CNC">;
  timeframe: "1m" | "5m" | "15m";
  price_basis: "ADJUSTED" | "RAW";
  sessions?: number;
  initial_cash?: number;
  seed?: number;
  start_date?: string;
  end_date?: string;
}): Promise<BenchmarkReportData> {
  return requestApi<BenchmarkReportData>("/api/v1/harness/benchmark", {
    method: "POST",
    headers: buildHeaders(true),
    body: JSON.stringify(payload),
  });
}

export function evaluatePromotion(
  genomeId: string,
  payload: Record<string, unknown>
): Promise<PromotionProofItem> {
  return requestApi<PromotionProofItem>(
    `/api/v1/harness/genomes/${encodeURIComponent(genomeId)}/evaluate-promotion`,
    {
      method: "POST",
      headers: buildHeaders(true),
      body: JSON.stringify(payload),
    }
  );
}

export const fetchLiveStatus = () => requestApi<LiveStatusData>("/api/v1/live/status");

export function armLive(payload: {
  proof_id: string;
  capital_cap_inr: number;
  ttl_seconds?: number;
  armed_by?: string;
}): Promise<LiveStatusData> {
  return requestApi<LiveStatusData>("/api/v1/live/arm", {
    method: "POST",
    headers: buildHeaders(true),
    body: JSON.stringify(payload),
  });
}

export function disarmLive(): Promise<LiveStatusData> {
  return requestApi<LiveStatusData>("/api/v1/live/disarm", {
    method: "POST",
    headers: buildHeaders(true),
  });
}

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
