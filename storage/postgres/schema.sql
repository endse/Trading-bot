CREATE TABLE IF NOT EXISTS instruments (
    instrument_token BIGINT PRIMARY KEY,
    symbol TEXT NOT NULL UNIQUE,
    exchange TEXT DEFAULT 'NSE',
    lot_size INTEGER,
    created_at TIMESTAMPTZ DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS market_sessions (
    id SERIAL PRIMARY KEY,
    session_date DATE NOT NULL,
    symbol TEXT NOT NULL,
    market_open TIMESTAMPTZ,
    market_close TIMESTAMPTZ,
    source TEXT NOT NULL DEFAULT 'broker',
    created_at TIMESTAMPTZ DEFAULT NOW(),
    UNIQUE (session_date, symbol)
);

CREATE TABLE IF NOT EXISTS candles_1m (
    instrument_token BIGINT NOT NULL,
    symbol TEXT NOT NULL,
    timeframe TEXT NOT NULL,
    ts TIMESTAMPTZ NOT NULL,
    open NUMERIC(18, 4),
    high NUMERIC(18, 4),
    low NUMERIC(18, 4),
    close NUMERIC(18, 4),
    volume BIGINT,
    source TEXT DEFAULT 'broker',
    created_at TIMESTAMPTZ DEFAULT NOW(),
    UNIQUE (instrument_token, timeframe, ts)
);

CREATE TABLE IF NOT EXISTS candles_5m (
    instrument_token BIGINT NOT NULL,
    symbol TEXT NOT NULL,
    timeframe TEXT NOT NULL,
    ts TIMESTAMPTZ NOT NULL,
    open NUMERIC(18, 4),
    high NUMERIC(18, 4),
    low NUMERIC(18, 4),
    close NUMERIC(18, 4),
    volume BIGINT,
    source TEXT DEFAULT 'broker',
    created_at TIMESTAMPTZ DEFAULT NOW(),
    UNIQUE (instrument_token, timeframe, ts)
);

CREATE TABLE IF NOT EXISTS candles_15m (
    instrument_token BIGINT NOT NULL,
    symbol TEXT NOT NULL,
    timeframe TEXT NOT NULL,
    ts TIMESTAMPTZ NOT NULL,
    open NUMERIC(18, 4),
    high NUMERIC(18, 4),
    low NUMERIC(18, 4),
    close NUMERIC(18, 4),
    volume BIGINT,
    source TEXT DEFAULT 'broker',
    created_at TIMESTAMPTZ DEFAULT NOW(),
    UNIQUE (instrument_token, timeframe, ts)
);

CREATE TABLE IF NOT EXISTS data_quality_events (
    id SERIAL PRIMARY KEY,
    symbol TEXT,
    instrument_token BIGINT,
    event_type TEXT NOT NULL,
    detail JSONB,
    created_at TIMESTAMPTZ DEFAULT NOW()
);

-- ============================================================================
-- Day 1 Query Indexes (Additive, Idempotent)
-- ============================================================================

CREATE INDEX IF NOT EXISTS idx_candles_1m_symbol_ts
    ON candles_1m (symbol, ts DESC);

CREATE INDEX IF NOT EXISTS idx_candles_5m_symbol_ts
    ON candles_5m (symbol, ts DESC);

CREATE INDEX IF NOT EXISTS idx_candles_15m_symbol_ts
    ON candles_15m (symbol, ts DESC);

-- ============================================================================
-- PRISM-QD Harness, Simulator, Risk & Audit Tables (Topological FK Order)
-- ============================================================================

-- 1. NSE Calendar & Special Sessions (holidays, Muhurat, custom MIS square-off)
CREATE TABLE IF NOT EXISTS market_holidays (
    holiday_date DATE PRIMARY KEY,
    exchange TEXT NOT NULL DEFAULT 'NSE',
    kind TEXT NOT NULL CHECK (kind IN ('HOLIDAY', 'SPECIAL_SESSION')),
    open_time TIME,
    close_time TIME,
    mis_squareoff_time TIME,
    description TEXT
);

-- 2. Strategy Genomes (Immutable typed DSL configs + risk envelopes)
CREATE TABLE IF NOT EXISTS genomes (
    genome_id UUID PRIMARY KEY,
    name TEXT NOT NULL,
    generation INTEGER NOT NULL DEFAULT 0 CHECK (generation >= 0),
    policy_version TEXT NOT NULL,
    product TEXT NOT NULL CHECK (product IN ('MIS', 'CNC')),
    config_json JSONB NOT NULL,
    config_hash TEXT NOT NULL UNIQUE,
    status TEXT NOT NULL CHECK (
        status IN (
            'CANDIDATE',
            'ARENA',
            'PAPER_SHADOW',
            'PROMOTED',
            'LIVE',
            'RETIRED',
            'REJECTED'
        )
    ),
    created_by TEXT NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_genomes_status_gen
    ON genomes (status, generation DESC);

-- 3. Execution Runs (Modes 1-4: BACKTEST, ARENA, PAPER_LIVE, LIVE)
CREATE TABLE IF NOT EXISTS runs (
    run_id UUID PRIMARY KEY,
    mode TEXT NOT NULL CHECK (mode IN ('BACKTEST', 'ARENA', 'PAPER_LIVE', 'LIVE')),
    status TEXT NOT NULL CHECK (
        status IN ('PENDING', 'RUNNING', 'COMPLETED', 'HALTED', 'FAILED', 'STOPPED')
    ),
    data_start TIMESTAMPTZ,
    data_end TIMESTAMPTZ,
    seed BIGINT NOT NULL,
    sim_config_json JSONB NOT NULL,
    hard_limits_json JSONB NOT NULL,
    started_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    ended_at TIMESTAMPTZ,
    summary_json JSONB
);

CREATE INDEX IF NOT EXISTS idx_runs_mode_started
    ON runs (mode, started_at DESC);

-- 4. Isolated Virtual/Live Portfolios (1 per bot_id within a run; DB-enforced zero-debt)
CREATE TABLE IF NOT EXISTS virtual_portfolios (
    portfolio_id UUID PRIMARY KEY,
    run_id UUID NOT NULL REFERENCES runs(run_id),
    bot_id TEXT NOT NULL,
    genome_id UUID NOT NULL REFERENCES genomes(genome_id),
    initial_cash NUMERIC(18, 2) NOT NULL CHECK (initial_cash > 0),
    cash NUMERIC(18, 2) NOT NULL CHECK (cash >= 0),
    reserved_cash NUMERIC(18, 2) NOT NULL DEFAULT 0 CHECK (reserved_cash >= 0),
    equity NUMERIC(18, 2) NOT NULL CHECK (equity >= 0),
    high_water_mark NUMERIC(18, 2) NOT NULL CHECK (high_water_mark >= 0),
    principal_floor NUMERIC(18, 2) NOT NULL CHECK (principal_floor >= 0),
    realized_pnl NUMERIC(18, 2) NOT NULL DEFAULT 0,
    total_fees NUMERIC(18, 2) NOT NULL DEFAULT 0,
    risk_state TEXT NOT NULL DEFAULT 'ACTIVE' CHECK (
        risk_state IN ('ACTIVE', 'COOLDOWN', 'DAILY_HALT', 'HARD_HALT')
    ),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    UNIQUE (run_id, bot_id)
);

CREATE INDEX IF NOT EXISTS idx_virtual_portfolios_run_genome
    ON virtual_portfolios (run_id, genome_id);

-- 5. LLM & System-One Decision, Replay Cache & Token Cost Audit Log
CREATE TABLE IF NOT EXISTS llm_decisions (
    id BIGSERIAL PRIMARY KEY,
    run_id UUID REFERENCES runs(run_id),
    genome_id UUID REFERENCES genomes(genome_id),
    tier TEXT NOT NULL CHECK (
        tier IN (
            'FRONTIER_OFFLINE',
            'FAST_INTRADAY',
            'tier1_reasoning',
            'tier2_fast_llm',
            'tier2_decision',
            'tier3_local_slm'
        )
    ),
    role TEXT NOT NULL,
    provider TEXT NOT NULL,
    model_id TEXT NOT NULL,
    prompt_hash TEXT NOT NULL,
    cache_key TEXT,
    prompt_version TEXT,
    exec_mode TEXT,
    as_of_ts TIMESTAMPTZ,
    input_summary JSONB NOT NULL,
    structured_output JSONB NOT NULL,
    latency_ms INTEGER NOT NULL CHECK (latency_ms >= 0),
    prompt_tokens INTEGER NOT NULL DEFAULT 0 CHECK (prompt_tokens >= 0),
    completion_tokens INTEGER NOT NULL DEFAULT 0 CHECK (completion_tokens >= 0),
    estimated_cost_usd NUMERIC(12, 6) NOT NULL DEFAULT 0 CHECK (estimated_cost_usd >= 0),
    decision_ts TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_llm_decisions_run_ts
    ON llm_decisions (run_id, decision_ts DESC);

CREATE INDEX IF NOT EXISTS idx_llm_decisions_cache_key
    ON llm_decisions (cache_key);

-- 6. Evolutionary Genealogy, Trial Ledger & Mutation Audit
CREATE TABLE IF NOT EXISTS generation_lineage (
    id BIGSERIAL PRIMARY KEY,
    run_id UUID NOT NULL REFERENCES runs(run_id),
    generation INTEGER NOT NULL CHECK (generation >= 0),
    child_genome_id UUID NOT NULL REFERENCES genomes(genome_id),
    parent_genome_ids UUID[] NOT NULL,
    mutation_op TEXT NOT NULL,
    mutation_diff JSONB,
    llm_decision_id BIGINT REFERENCES llm_decisions(id),
    fitness_score NUMERIC(18, 6),
    oos_sharpe NUMERIC(10, 4),
    max_drawdown_pct NUMERIC(8, 4),
    survived BOOLEAN NOT NULL DEFAULT FALSE,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_lineage_run_gen
    ON generation_lineage (run_id, generation DESC);

CREATE INDEX IF NOT EXISTS idx_lineage_child
    ON generation_lineage (child_genome_id);

-- 7. Simulated & Live Orders (Full Lifecycle)
CREATE TABLE IF NOT EXISTS simulated_orders (
    order_id UUID PRIMARY KEY,
    run_id UUID NOT NULL REFERENCES runs(run_id),
    portfolio_id UUID NOT NULL REFERENCES virtual_portfolios(portfolio_id),
    genome_id UUID NOT NULL REFERENCES genomes(genome_id),
    broker_order_id TEXT,
    symbol TEXT NOT NULL,
    instrument_token BIGINT NOT NULL,
    product TEXT NOT NULL CHECK (product IN ('MIS', 'CNC')),
    side TEXT NOT NULL CHECK (side IN ('BUY', 'SELL')),
    order_type TEXT NOT NULL CHECK (order_type IN ('LIMIT', 'SL_LMT', 'MARKET_COLLAR')),
    qty INTEGER NOT NULL CHECK (qty > 0),
    filled_qty INTEGER NOT NULL DEFAULT 0 CHECK (filled_qty >= 0 AND filled_qty <= qty),
    limit_price NUMERIC(18, 4),
    avg_fill_price NUMERIC(18, 4),
    stop_loss_price NUMERIC(18, 4),
    status TEXT NOT NULL CHECK (
        status IN ('PENDING_LATENCY', 'OPEN', 'PARTIAL', 'FILLED', 'CANCELLED', 'REJECTED')
    ),
    reject_reason TEXT,
    injected_latency_ms INTEGER NOT NULL DEFAULT 0 CHECK (injected_latency_ms >= 0),
    submitted_ts TIMESTAMPTZ NOT NULL,
    ack_ts TIMESTAMPTZ,
    completed_ts TIMESTAMPTZ
);

CREATE INDEX IF NOT EXISTS idx_orders_run_port_ts
    ON simulated_orders (run_id, portfolio_id, submitted_ts DESC);

-- 8. Completed Round-Trip & Leg Trades (Exact 2026 Zerodha Cost Breakdown)
CREATE TABLE IF NOT EXISTS trades (
    trade_id UUID PRIMARY KEY,
    run_id UUID NOT NULL REFERENCES runs(run_id),
    portfolio_id UUID NOT NULL REFERENCES virtual_portfolios(portfolio_id),
    genome_id UUID NOT NULL REFERENCES genomes(genome_id),
    order_id UUID NOT NULL REFERENCES simulated_orders(order_id),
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
    gross_pnl NUMERIC(18, 4),
    net_pnl NUMERIC(18, 4),
    exit_reason TEXT,
    executed_ts TIMESTAMPTZ NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_trades_run_port_ts
    ON trades (run_id, portfolio_id, executed_ts DESC);

-- 9. Daily PnL & Risk Metrics (Primary Input to Fitness & Promotion Proof)
CREATE TABLE IF NOT EXISTS daily_pnl (
    run_id UUID NOT NULL REFERENCES runs(run_id),
    portfolio_id UUID NOT NULL REFERENCES virtual_portfolios(portfolio_id),
    genome_id UUID NOT NULL REFERENCES genomes(genome_id),
    session_date DATE NOT NULL,
    start_equity NUMERIC(18, 2) NOT NULL,
    end_equity NUMERIC(18, 2) NOT NULL,
    gross_pnl NUMERIC(18, 2) NOT NULL,
    total_fees NUMERIC(18, 2) NOT NULL,
    net_pnl NUMERIC(18, 2) NOT NULL,
    daily_return_pct NUMERIC(10, 6) NOT NULL,
    intraday_max_dd_pct NUMERIC(8, 4) NOT NULL,
    trade_count INTEGER NOT NULL DEFAULT 0 CHECK (trade_count >= 0),
    win_count INTEGER NOT NULL DEFAULT 0 CHECK (win_count >= 0),
    turnover NUMERIC(20, 2) NOT NULL DEFAULT 0 CHECK (turnover >= 0),
    avg_slippage_bps NUMERIC(10, 4),
    halted BOOLEAN NOT NULL DEFAULT FALSE,
    PRIMARY KEY (run_id, portfolio_id, session_date)
);

CREATE INDEX IF NOT EXISTS idx_daily_pnl_genome_date
    ON daily_pnl (genome_id, session_date DESC);

-- 10. Risk Governor Audit Trail (Every Rejection, Clip, Lock, Halt)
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

CREATE INDEX IF NOT EXISTS idx_risk_events_run_ts
    ON risk_events (run_id, event_ts DESC);

CREATE INDEX IF NOT EXISTS idx_risk_events_severity_ts
    ON risk_events (severity, event_ts DESC);

-- 11. Live Promotion Proof Gate Records
CREATE TABLE IF NOT EXISTS promotion_proofs (
    proof_id UUID PRIMARY KEY,
    genome_id UUID NOT NULL REFERENCES genomes(genome_id),
    backtest_run_id UUID NOT NULL REFERENCES runs(run_id),
    paper_run_id UUID NOT NULL REFERENCES runs(run_id),
    checks_json JSONB NOT NULL,
    passed BOOLEAN NOT NULL,
    approved_by TEXT,
    approved_at TIMESTAMPTZ,
    expires_at TIMESTAMPTZ NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_promotion_proofs_genome
    ON promotion_proofs (genome_id, created_at DESC);
