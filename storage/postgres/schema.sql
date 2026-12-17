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
