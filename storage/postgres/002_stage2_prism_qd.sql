-- ============================================================================
-- Stage 2 Conditional Future Expansion Schema (Deferred Until ADR-008 Gate)
-- Tables: llm_decisions, generation_lineage
-- ============================================================================

CREATE TABLE IF NOT EXISTS llm_decisions (
    id BIGSERIAL PRIMARY KEY,
    run_id UUID REFERENCES runs(run_id),
    genome_id UUID REFERENCES genomes(genome_id),
    tier TEXT NOT NULL CHECK (
        tier IN ('tier1_reasoning', 'tier2_decision', 'tier2_fast_llm', 'tier3_local_slm')
    ),
    role TEXT NOT NULL,
    provider TEXT NOT NULL,
    model_id TEXT NOT NULL,
    seed INTEGER NOT NULL DEFAULT 0,
    prompt_hash TEXT NOT NULL,
    schema_hash TEXT NOT NULL DEFAULT '',
    cache_key TEXT,
    prompt_version TEXT,
    threshold_profile_id TEXT,
    exec_mode TEXT,
    as_of_ts TIMESTAMPTZ,
    input_summary JSONB NOT NULL,
    structured_output JSONB NOT NULL,
    latency_ms INTEGER NOT NULL CHECK (latency_ms >= 0),
    prompt_tokens INTEGER NOT NULL DEFAULT 0 CHECK (prompt_tokens >= 0),
    completion_tokens INTEGER NOT NULL DEFAULT 0 CHECK (completion_tokens >= 0),
    estimated_cost_usd NUMERIC(12, 6) NOT NULL DEFAULT 0 CHECK (estimated_cost_usd >= 0),
    estimated_cost_inr NUMERIC(12, 4) NOT NULL DEFAULT 0 CHECK (estimated_cost_inr >= 0),
    fx_rate_inr NUMERIC(8, 4) NOT NULL DEFAULT 92.20,
    decision_ts TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

DO $$
BEGIN
    ALTER TABLE llm_decisions ADD COLUMN IF NOT EXISTS seed INTEGER NOT NULL DEFAULT 0;
    ALTER TABLE llm_decisions ADD COLUMN IF NOT EXISTS schema_hash TEXT NOT NULL DEFAULT '';
    ALTER TABLE llm_decisions ADD COLUMN IF NOT EXISTS threshold_profile_id TEXT;
    ALTER TABLE llm_decisions ADD COLUMN IF NOT EXISTS estimated_cost_inr NUMERIC(12, 4) NOT NULL DEFAULT 0;
    ALTER TABLE llm_decisions ADD COLUMN IF NOT EXISTS fx_rate_inr NUMERIC(8, 4) NOT NULL DEFAULT 92.20;
    ALTER TABLE llm_decisions DROP CONSTRAINT IF EXISTS llm_decisions_tier_check;
    UPDATE llm_decisions SET tier = 'tier1_reasoning' WHERE tier = 'FRONTIER_OFFLINE';
    UPDATE llm_decisions SET tier = 'tier2_fast_llm' WHERE tier = 'FAST_INTRADAY';
    IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'chk_llm_decisions_tier' AND connamespace = (SELECT oid FROM pg_namespace WHERE nspname = current_schema())) THEN
        ALTER TABLE llm_decisions ADD CONSTRAINT chk_llm_decisions_tier CHECK (
            tier IN ('tier1_reasoning', 'tier2_decision', 'tier2_fast_llm', 'tier3_local_slm')
        );
    END IF;
END $$;

CREATE INDEX IF NOT EXISTS idx_llm_decisions_run_ts ON llm_decisions (run_id, decision_ts DESC);
CREATE UNIQUE INDEX IF NOT EXISTS uq_llm_decisions_cache_key ON llm_decisions (cache_key) WHERE cache_key IS NOT NULL;

CREATE TABLE IF NOT EXISTS generation_lineage (
    id BIGSERIAL PRIMARY KEY,
    run_id UUID NOT NULL REFERENCES runs(run_id),
    generation INTEGER NOT NULL CHECK (generation >= 0),
    child_genome_id UUID NOT NULL REFERENCES genomes(genome_id),
    parent_genome_ids UUID[] NOT NULL,
    niche_cell TEXT NOT NULL DEFAULT 'UNASSIGNED',
    mutation_op TEXT NOT NULL,
    mutation_diff JSONB,
    llm_decision_id BIGINT REFERENCES llm_decisions(id),
    fitness_score NUMERIC(18, 6),
    oos_sharpe NUMERIC(10, 4),
    max_drawdown_pct NUMERIC(8, 4),
    dsr NUMERIC(8, 5),
    pbo NUMERIC(8, 5),
    spa_p_value NUMERIC(8, 5),
    wfe NUMERIC(8, 4),
    plateau_score NUMERIC(8, 5),
    trade_count INTEGER,
    disqualify_reason TEXT,
    survived BOOLEAN NOT NULL DEFAULT FALSE,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

DO $$
BEGIN
    ALTER TABLE generation_lineage ADD COLUMN IF NOT EXISTS niche_cell TEXT NOT NULL DEFAULT 'UNASSIGNED';
    ALTER TABLE generation_lineage ADD COLUMN IF NOT EXISTS dsr NUMERIC(8, 5);
    ALTER TABLE generation_lineage ADD COLUMN IF NOT EXISTS pbo NUMERIC(8, 5);
    ALTER TABLE generation_lineage ADD COLUMN IF NOT EXISTS spa_p_value NUMERIC(8, 5);
    ALTER TABLE generation_lineage ADD COLUMN IF NOT EXISTS wfe NUMERIC(8, 4);
    ALTER TABLE generation_lineage ADD COLUMN IF NOT EXISTS plateau_score NUMERIC(8, 5);
    ALTER TABLE generation_lineage ADD COLUMN IF NOT EXISTS trade_count INTEGER;
    ALTER TABLE generation_lineage ADD COLUMN IF NOT EXISTS disqualify_reason TEXT;
END $$;

CREATE INDEX IF NOT EXISTS idx_lineage_run_gen ON generation_lineage (run_id, generation DESC);
CREATE INDEX IF NOT EXISTS idx_lineage_child ON generation_lineage (child_genome_id);
