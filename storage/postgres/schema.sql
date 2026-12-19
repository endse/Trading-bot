-- ============================================================================
-- Canonical Stage 1 MVP PostgreSQL Schema (20 Idempotent Tables)
-- Source of Truth: docs/09-database-schema-and-adr.md
-- Deferred Stage 2 tables live in storage/postgres/002_stage2_prism_qd.sql
-- ============================================================================

-- 1. Instruments master
CREATE TABLE IF NOT EXISTS instruments (
    instrument_token BIGINT PRIMARY KEY,
    symbol TEXT NOT NULL,
    exchange TEXT NOT NULL DEFAULT 'NSE',
    segment TEXT NOT NULL DEFAULT 'NSE',
    instrument_type TEXT NOT NULL DEFAULT 'EQ',
    lot_size INTEGER NOT NULL DEFAULT 1,
    tick_size NUMERIC(10, 4) NOT NULL DEFAULT 0.05 CHECK (tick_size > 0),
    cas_eligible BOOLEAN NOT NULL DEFAULT FALSE,
    expiry DATE,
    strike NUMERIC(12, 2),
    last_synced_at TIMESTAMPTZ,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    UNIQUE NULLS NOT DISTINCT (exchange, symbol, instrument_type, expiry)
);

-- 2. Market sessions
CREATE TABLE IF NOT EXISTS market_sessions (
    id SERIAL PRIMARY KEY,
    session_date DATE NOT NULL,
    symbol TEXT NOT NULL,
    market_open TIMESTAMPTZ,
    market_close TIMESTAMPTZ,
    source TEXT NOT NULL DEFAULT 'broker',
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    UNIQUE (session_date, symbol)
);

-- 3-5. OHLCV Candles (1m, 5m, 15m)
CREATE TABLE IF NOT EXISTS candles_1m (
    instrument_token BIGINT NOT NULL,
    symbol TEXT NOT NULL,
    timeframe TEXT NOT NULL,
    ts TIMESTAMPTZ NOT NULL,
    open NUMERIC(18, 4) NOT NULL CHECK (open > 0),
    high NUMERIC(18, 4) NOT NULL CHECK (high > 0),
    low NUMERIC(18, 4) NOT NULL CHECK (low > 0),
    close NUMERIC(18, 4) NOT NULL CHECK (close > 0),
    volume BIGINT NOT NULL CHECK (volume >= 0),
    price_basis TEXT NOT NULL DEFAULT 'ADJUSTED' CHECK (price_basis IN ('RAW', 'ADJUSTED')),
    volume_basis TEXT NOT NULL DEFAULT 'DELTA' CHECK (volume_basis IN ('DELTA', 'CUMULATIVE')),
    source TEXT NOT NULL DEFAULT 'broker',
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    CHECK (high >= low),
    PRIMARY KEY (instrument_token, timeframe, ts, price_basis)
);

CREATE TABLE IF NOT EXISTS candles_5m (
    instrument_token BIGINT NOT NULL,
    symbol TEXT NOT NULL,
    timeframe TEXT NOT NULL,
    ts TIMESTAMPTZ NOT NULL,
    open NUMERIC(18, 4) NOT NULL CHECK (open > 0),
    high NUMERIC(18, 4) NOT NULL CHECK (high > 0),
    low NUMERIC(18, 4) NOT NULL CHECK (low > 0),
    close NUMERIC(18, 4) NOT NULL CHECK (close > 0),
    volume BIGINT NOT NULL CHECK (volume >= 0),
    price_basis TEXT NOT NULL DEFAULT 'ADJUSTED' CHECK (price_basis IN ('RAW', 'ADJUSTED')),
    volume_basis TEXT NOT NULL DEFAULT 'DELTA' CHECK (volume_basis IN ('DELTA', 'CUMULATIVE')),
    source TEXT NOT NULL DEFAULT 'broker',
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    CHECK (high >= low),
    PRIMARY KEY (instrument_token, timeframe, ts, price_basis)
);

CREATE TABLE IF NOT EXISTS candles_15m (
    instrument_token BIGINT NOT NULL,
    symbol TEXT NOT NULL,
    timeframe TEXT NOT NULL,
    ts TIMESTAMPTZ NOT NULL,
    open NUMERIC(18, 4) NOT NULL CHECK (open > 0),
    high NUMERIC(18, 4) NOT NULL CHECK (high > 0),
    low NUMERIC(18, 4) NOT NULL CHECK (low > 0),
    close NUMERIC(18, 4) NOT NULL CHECK (close > 0),
    volume BIGINT NOT NULL CHECK (volume >= 0),
    price_basis TEXT NOT NULL DEFAULT 'ADJUSTED' CHECK (price_basis IN ('RAW', 'ADJUSTED')),
    volume_basis TEXT NOT NULL DEFAULT 'DELTA' CHECK (volume_basis IN ('DELTA', 'CUMULATIVE')),
    source TEXT NOT NULL DEFAULT 'broker',
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    CHECK (high >= low),
    PRIMARY KEY (instrument_token, timeframe, ts, price_basis)
);

CREATE INDEX IF NOT EXISTS idx_candles_1m_symbol_ts ON candles_1m (symbol, ts DESC);
CREATE INDEX IF NOT EXISTS idx_candles_5m_symbol_ts ON candles_5m (symbol, ts DESC);
CREATE INDEX IF NOT EXISTS idx_candles_15m_symbol_ts ON candles_15m (symbol, ts DESC);

-- 6. Data quality events
CREATE TABLE IF NOT EXISTS data_quality_events (
    id SERIAL PRIMARY KEY,
    symbol TEXT,
    instrument_token BIGINT,
    event_type TEXT NOT NULL,
    detail JSONB,
    created_at TIMESTAMPTZ DEFAULT NOW()
);

-- 7. Corporate actions
CREATE TABLE IF NOT EXISTS corporate_actions (
    action_id UUID PRIMARY KEY,
    exchange TEXT NOT NULL DEFAULT 'NSE',
    symbol TEXT NOT NULL,
    ex_date DATE NOT NULL,
    action_type TEXT NOT NULL CHECK (action_type IN ('SPLIT', 'BONUS', 'RIGHTS', 'DEMERGER', 'SPECIAL_DIV')),
    ratio_num NUMERIC(12, 4),
    ratio_den NUMERIC(12, 4),
    cash_amount NUMERIC(12, 4) NOT NULL DEFAULT 0,
    cum_price_factor NUMERIC(18, 8) NOT NULL CHECK (cum_price_factor > 0),
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    UNIQUE (exchange, symbol, ex_date, action_type)
);

-- 8. Point-in-time index / universe membership
CREATE TABLE IF NOT EXISTS universe_membership (
    as_of_date DATE NOT NULL,
    index_name TEXT NOT NULL,
    exchange TEXT NOT NULL DEFAULT 'NSE',
    symbol TEXT NOT NULL,
    is_active BOOLEAN NOT NULL DEFAULT TRUE,
    liquidity_rank INTEGER,
    PRIMARY KEY (as_of_date, index_name, exchange, symbol)
);

-- 9. NSE Calendar & Special Sessions
CREATE TABLE IF NOT EXISTS market_holidays (
    exchange TEXT NOT NULL DEFAULT 'NSE',
    holiday_date DATE NOT NULL,
    kind TEXT NOT NULL CHECK (kind IN ('HOLIDAY_WEEKEND', 'SPECIAL_SESSION')),
    open_time TIME,
    close_time TIME,
    mis_squareoff_time TIME,
    description TEXT,
    PRIMARY KEY (exchange, holiday_date)
);

-- 10. Strategy Genomes
CREATE TABLE IF NOT EXISTS genomes (
    genome_id UUID PRIMARY KEY,
    name TEXT NOT NULL,
    generation INTEGER NOT NULL DEFAULT 0 CHECK (generation >= 0),
    compiled_policy_version TEXT NOT NULL DEFAULT 'v1_ohlcv',
    niche_cell TEXT NOT NULL DEFAULT 'UNASSIGNED',
    product TEXT NOT NULL CHECK (product IN ('MIS', 'CNC')),
    config_json JSONB NOT NULL,
    config_hash TEXT NOT NULL UNIQUE,
    status TEXT NOT NULL CHECK (
        status IN ('CANDIDATE', 'ARENA', 'PAPER_SHADOW', 'PROMOTED', 'LIVE', 'RETIRED', 'REJECTED')
    ),
    created_by TEXT NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_genomes_status_gen ON genomes (status, generation DESC);

-- 11. Execution Runs (Modes 1-4)
CREATE TABLE IF NOT EXISTS runs (
    run_id UUID PRIMARY KEY,
    mode TEXT NOT NULL CHECK (mode IN ('BACKTEST', 'ARENA', 'PAPER_LIVE', 'LIVE')),
    status TEXT NOT NULL CHECK (status IN ('PENDING', 'RUNNING', 'COMPLETED', 'HALTED', 'FAILED', 'STOPPED')),
    data_source TEXT NOT NULL DEFAULT 'VENDOR' CHECK (data_source IN ('VENDOR', 'BROKER_EPHEMERAL', 'SYNTHETIC')),
    data_start TIMESTAMPTZ,
    data_end TIMESTAMPTZ,
    seed BIGINT NOT NULL,
    sim_config_json JSONB NOT NULL,
    hard_limits_json JSONB NOT NULL,
    started_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    ended_at TIMESTAMPTZ,
    summary_json JSONB
);

CREATE INDEX IF NOT EXISTS idx_runs_mode_started ON runs (mode, started_at DESC);

-- 12. Isolated Portfolios
CREATE TABLE IF NOT EXISTS virtual_portfolios (
    portfolio_id UUID PRIMARY KEY,
    run_id UUID NOT NULL REFERENCES runs(run_id),
    bot_id TEXT NOT NULL,
    genome_id UUID NOT NULL REFERENCES genomes(genome_id),
    initial_cash NUMERIC(18, 2) NOT NULL CHECK (initial_cash > 0),
    cash NUMERIC(18, 2) NOT NULL CHECK (cash >= 0),
    reserved_cash NUMERIC(18, 2) NOT NULL DEFAULT 0 CHECK (reserved_cash >= 0),
    equity NUMERIC(18, 2) NOT NULL CHECK (equity >= 0),
    day_start_equity NUMERIC(18, 2) NOT NULL DEFAULT 0 CHECK (day_start_equity >= 0),
    high_water_mark NUMERIC(18, 2) NOT NULL CHECK (high_water_mark >= 0),
    principal_floor NUMERIC(18, 2) NOT NULL DEFAULT 0 CHECK (principal_floor >= 0),
    realized_pnl NUMERIC(18, 2) NOT NULL DEFAULT 0,
    total_fees NUMERIC(18, 2) NOT NULL DEFAULT 0,
    trades_today INTEGER NOT NULL DEFAULT 0 CHECK (trades_today >= 0),
    consecutive_losses INTEGER NOT NULL DEFAULT 0 CHECK (consecutive_losses >= 0),
    cooldown_until TIMESTAMPTZ,
    size_multiplier NUMERIC(6, 4) NOT NULL DEFAULT 1.0,
    risk_state TEXT NOT NULL DEFAULT 'ACTIVE' CHECK (
        risk_state IN ('ACTIVE', 'COOLDOWN', 'DAILY_HALT', 'HARD_HALT')
    ),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    UNIQUE (run_id, bot_id)
);

CREATE INDEX IF NOT EXISTS idx_virtual_portfolios_run_genome ON virtual_portfolios (run_id, genome_id);

-- 13. Durable Positions
CREATE TABLE IF NOT EXISTS positions (
    portfolio_id UUID NOT NULL REFERENCES virtual_portfolios(portfolio_id),
    run_id UUID NOT NULL REFERENCES runs(run_id),
    symbol TEXT NOT NULL,
    product TEXT NOT NULL CHECK (product IN ('MIS', 'CNC')),
    qty INTEGER NOT NULL CHECK (qty >= 0),
    avg_entry_price NUMERIC(18, 4) NOT NULL CHECK (avg_entry_price >= 0),
    stop_loss_price NUMERIC(18, 4),
    take_profit_price NUMERIC(18, 4),
    peak_price NUMERIC(18, 4),
    breakeven_locked BOOLEAN NOT NULL DEFAULT FALSE,
    opened_ts TIMESTAMPTZ NOT NULL,
    opened_bar_idx BIGINT,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    PRIMARY KEY (portfolio_id, symbol, product)
);

-- 14. Simulated & Live Orders (WAL + OCO)
CREATE TABLE IF NOT EXISTS simulated_orders (
    order_id UUID PRIMARY KEY,
    run_id UUID NOT NULL REFERENCES runs(run_id),
    portfolio_id UUID NOT NULL REFERENCES virtual_portfolios(portfolio_id),
    genome_id UUID NOT NULL REFERENCES genomes(genome_id),
    client_order_tag TEXT NOT NULL UNIQUE,
    broker_order_id TEXT,
    parent_order_id UUID REFERENCES simulated_orders(order_id),
    symbol TEXT NOT NULL,
    instrument_token BIGINT NOT NULL,
    product TEXT NOT NULL CHECK (product IN ('MIS', 'CNC')),
    side TEXT NOT NULL CHECK (side IN ('BUY', 'SELL')),
    order_type TEXT NOT NULL CHECK (order_type IN ('LIMIT', 'SL_LMT', 'MARKET_COLLAR')),
    tif TEXT NOT NULL DEFAULT 'DAY' CHECK (tif IN ('DAY', 'IOC')),
    qty INTEGER NOT NULL CHECK (qty > 0),
    filled_qty INTEGER NOT NULL DEFAULT 0 CHECK (filled_qty >= 0 AND filled_qty <= qty),
    limit_price NUMERIC(18, 4),
    trigger_price NUMERIC(18, 4),
    avg_fill_price NUMERIC(18, 4),
    stop_loss_price NUMERIC(18, 4),
    take_profit_price NUMERIC(18, 4),
    market_protection_pct SMALLINT,
    algo_id TEXT,
    reserved_cash NUMERIC(18, 2) NOT NULL DEFAULT 0 CHECK (reserved_cash >= 0),
    mod_count SMALLINT NOT NULL DEFAULT 0 CHECK (mod_count >= 0),
    status TEXT NOT NULL CHECK (
        status IN ('PENDING_SUBMIT', 'PENDING_LATENCY', 'OPEN', 'PARTIAL', 'CANCEL_PENDING', 'FILLED', 'CANCELLED', 'REJECTED')
    ),
    reject_reason TEXT,
    injected_latency_ms INTEGER NOT NULL DEFAULT 0 CHECK (injected_latency_ms >= 0),
    submitted_ts TIMESTAMPTZ NOT NULL,
    ack_ts TIMESTAMPTZ,
    completed_ts TIMESTAMPTZ,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_orders_run_port_ts ON simulated_orders (run_id, portfolio_id, submitted_ts DESC);
CREATE UNIQUE INDEX IF NOT EXISTS uq_simulated_orders_broker_order_id ON simulated_orders (broker_order_id) WHERE broker_order_id IS NOT NULL;

-- 15. Execution Fills
CREATE TABLE IF NOT EXISTS fills (
    fill_id UUID PRIMARY KEY,
    run_id UUID NOT NULL REFERENCES runs(run_id),
    portfolio_id UUID NOT NULL REFERENCES virtual_portfolios(portfolio_id),
    genome_id UUID NOT NULL REFERENCES genomes(genome_id),
    order_id UUID NOT NULL REFERENCES simulated_orders(order_id),
    broker_trade_id TEXT,
    symbol TEXT NOT NULL,
    product TEXT NOT NULL CHECK (product IN ('MIS', 'CNC')),
    side TEXT NOT NULL CHECK (side IN ('BUY', 'SELL')),
    qty INTEGER NOT NULL CHECK (qty > 0),
    exec_price NUMERIC(18, 4) NOT NULL CHECK (exec_price > 0),
    ref_mid_price NUMERIC(18, 4),
    slippage_bps NUMERIC(10, 4),
    brokerage NUMERIC(12, 4) NOT NULL DEFAULT 0,
    stt NUMERIC(12, 4) NOT NULL DEFAULT 0,
    exchange_tx NUMERIC(12, 4) NOT NULL DEFAULT 0,
    sebi_fee NUMERIC(12, 4) NOT NULL DEFAULT 0,
    stamp_duty NUMERIC(12, 4) NOT NULL DEFAULT 0,
    gst NUMERIC(12, 4) NOT NULL DEFAULT 0,
    dp_charge NUMERIC(12, 4) NOT NULL DEFAULT 0,
    total_cost NUMERIC(12, 4) NOT NULL CHECK (total_cost >= 0),
    executed_ts TIMESTAMPTZ NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_fills_run_port_ts ON fills (run_id, portfolio_id, executed_ts DESC);
CREATE UNIQUE INDEX IF NOT EXISTS uq_fills_order_broker_trade ON fills (order_id, broker_trade_id) WHERE broker_trade_id IS NOT NULL;

-- 16. Completed Round-Trip Trades
CREATE TABLE IF NOT EXISTS roundtrip_trades (
    trade_id UUID PRIMARY KEY,
    run_id UUID NOT NULL REFERENCES runs(run_id),
    portfolio_id UUID NOT NULL REFERENCES virtual_portfolios(portfolio_id),
    genome_id UUID NOT NULL REFERENCES genomes(genome_id),
    entry_order_id UUID NOT NULL REFERENCES simulated_orders(order_id),
    exit_order_id UUID NOT NULL REFERENCES simulated_orders(order_id),
    symbol TEXT NOT NULL,
    product TEXT NOT NULL CHECK (product IN ('MIS', 'CNC')),
    qty INTEGER NOT NULL CHECK (qty > 0),
    entry_price NUMERIC(18, 4) NOT NULL CHECK (entry_price > 0),
    exit_price NUMERIC(18, 4) NOT NULL CHECK (exit_price > 0),
    gross_pnl NUMERIC(18, 4) NOT NULL,
    total_cost NUMERIC(12, 4) NOT NULL CHECK (total_cost >= 0),
    net_pnl NUMERIC(18, 4) NOT NULL,
    regime TEXT NOT NULL,
    tax_bucket TEXT NOT NULL CHECK (tax_bucket IN ('SPECULATIVE_INTRADAY', 'STCG_CNC', 'LTCG_CNC')),
    exit_reason TEXT NOT NULL,
    opened_ts TIMESTAMPTZ NOT NULL,
    closed_ts TIMESTAMPTZ NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_roundtrip_trades_run_port_ts ON roundtrip_trades (run_id, portfolio_id, closed_ts DESC);

-- 17. Daily PnL & Risk Metrics
CREATE TABLE IF NOT EXISTS daily_pnl (
    run_id UUID NOT NULL REFERENCES runs(run_id),
    portfolio_id UUID NOT NULL REFERENCES virtual_portfolios(portfolio_id),
    genome_id UUID NOT NULL REFERENCES genomes(genome_id),
    session_date DATE NOT NULL,
    start_equity NUMERIC(18, 2) NOT NULL CHECK (start_equity >= 0),
    end_equity NUMERIC(18, 2) NOT NULL CHECK (end_equity >= 0),
    gross_pnl NUMERIC(18, 2) NOT NULL,
    total_fees NUMERIC(18, 2) NOT NULL CHECK (total_fees >= 0),
    net_pnl NUMERIC(18, 2) NOT NULL,
    daily_return_pct NUMERIC(10, 6) NOT NULL,
    intraday_max_dd_pct NUMERIC(8, 4) NOT NULL,
    trade_count INTEGER NOT NULL DEFAULT 0 CHECK (trade_count >= 0),
    win_count INTEGER NOT NULL DEFAULT 0 CHECK (win_count >= 0 AND win_count <= trade_count),
    turnover NUMERIC(20, 2) NOT NULL DEFAULT 0 CHECK (turnover >= 0),
    abs_pnl_turnover NUMERIC(20, 2) NOT NULL DEFAULT 0 CHECK (abs_pnl_turnover >= 0),
    avg_slippage_bps NUMERIC(10, 4),
    regime_counts JSONB NOT NULL DEFAULT '{}'::jsonb,
    halted BOOLEAN NOT NULL DEFAULT FALSE,
    PRIMARY KEY (run_id, portfolio_id, session_date)
);

CREATE INDEX IF NOT EXISTS idx_daily_pnl_genome_date ON daily_pnl (genome_id, session_date DESC);

-- 18. Risk Governor Audit Trail
CREATE TABLE IF NOT EXISTS risk_events (
    id BIGSERIAL PRIMARY KEY,
    run_id UUID NOT NULL REFERENCES runs(run_id),
    portfolio_id UUID REFERENCES virtual_portfolios(portfolio_id),
    genome_id UUID REFERENCES genomes(genome_id),
    symbol TEXT,
    severity TEXT NOT NULL CHECK (severity IN ('INFO', 'WARN', 'BLOCK', 'CRITICAL_HALT')),
    rule_code TEXT NOT NULL,
    decision TEXT NOT NULL,
    detail JSONB NOT NULL,
    event_ts TIMESTAMPTZ NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_risk_events_run_ts ON risk_events (run_id, event_ts DESC);
CREATE INDEX IF NOT EXISTS idx_risk_events_severity_ts ON risk_events (severity, event_ts DESC);

-- 19. Live Promotion Proof Gate Records
CREATE TABLE IF NOT EXISTS promotion_proofs (
    proof_id UUID PRIMARY KEY,
    genome_id UUID NOT NULL REFERENCES genomes(genome_id),
    backtest_run_id UUID NOT NULL REFERENCES runs(run_id),
    paper_run_ids UUID[] NOT NULL,
    checks_json JSONB NOT NULL,
    passed BOOLEAN NOT NULL,
    approved_by TEXT,
    approved_at TIMESTAMPTZ,
    expires_at TIMESTAMPTZ NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_promotion_proofs_genome ON promotion_proofs (genome_id, created_at DESC);

-- 20. Live Canary Ramp State
CREATE TABLE IF NOT EXISTS canary_state (
    genome_id UUID PRIMARY KEY REFERENCES genomes(genome_id),
    current_stage SMALLINT NOT NULL CHECK (current_stage BETWEEN 0 AND 4),
    capital_cap_inr NUMERIC(18, 2) NOT NULL CHECK (capital_cap_inr >= 0),
    stage_profitable_sessions INTEGER NOT NULL DEFAULT 0 CHECK (stage_profitable_sessions >= 0),
    stage_live_trades INTEGER NOT NULL DEFAULT 0 CHECK (stage_live_trades >= 0),
    last_demoted_at TIMESTAMPTZ,
    demotion_reason TEXT,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
