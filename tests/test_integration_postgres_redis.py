from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path
from uuid import uuid4

import psycopg
import pytest
import redis
from cryptography.fernet import Fernet

from app.config import Settings
from app.models import Candle
from app.storage import PostgresHarnessStore, RedisStateStore

ROOT = Path(__file__).resolve().parents[1]
SQL_MVP = ROOT / "storage" / "postgres" / "001_phase1_mvp.sql"
SQL_STAGE2 = ROOT / "storage" / "postgres" / "002_stage2_prism_qd.sql"
SQL_SCHEMA = ROOT / "storage" / "postgres" / "schema.sql"

MVP_TABLES = {
    "instruments",
    "market_sessions",
    "candles_1m",
    "candles_5m",
    "candles_15m",
    "data_quality_events",
    "corporate_actions",
    "universe_membership",
    "market_holidays",
    "genomes",
    "runs",
    "virtual_portfolios",
    "positions",
    "simulated_orders",
    "fills",
    "roundtrip_trades",
    "daily_pnl",
    "risk_events",
    "promotion_proofs",
    "canary_state",
}


def _docker_available() -> bool:
    settings = Settings.from_env()
    try:
        with psycopg.connect(settings.postgres_url, connect_timeout=2) as conn:
            conn.execute("SELECT 1")
        r = redis.Redis.from_url(settings.redis_url, socket_connect_timeout=2)
        r.ping()
        return True
    except Exception:
        return False


pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(not _docker_available(), reason="Local Docker Postgres/Redis not reachable"),
]


def test_mvp_migration_idempotent_on_existing_db_and_fresh_schema():
    settings = Settings.from_env()

    # 1. Existing local Docker DB: apply 001_phase1_mvp.sql TWICE (full idempotency)
    store = PostgresHarnessStore(settings.postgres_url, open_pool=True)
    try:
        store.apply_migrations(include_stage2=False)
        store.apply_migrations(include_stage2=False)
        with store._connection() as conn:
            rows = conn.execute(
                "SELECT table_name FROM information_schema.tables WHERE table_schema = 'public'"
            ).fetchall()
            present = {row[0] for row in rows}
            assert MVP_TABLES.issubset(present)
            assert "trades" not in present
    finally:
        store.close()

    # 2. Fresh isolated Postgres schema: verify schema.sql (20 MVP) + 002_stage2_prism_qd.sql (2 Stage 2)
    test_schema = f"test_fresh_{uuid4().hex[:8]}"
    with psycopg.connect(settings.postgres_url, autocommit=True) as conn:
        conn.execute(f"CREATE SCHEMA {test_schema}")
        try:
            conn.execute(f"SET search_path TO {test_schema}, public")
            conn.execute(SQL_SCHEMA.read_text(encoding="utf-8"))
            rows = conn.execute(
                "SELECT table_name FROM information_schema.tables WHERE table_schema = %s",
                (test_schema,),
            ).fetchall()
            fresh_tables = {row[0] for row in rows}
            assert MVP_TABLES == fresh_tables

            conn.execute(SQL_STAGE2.read_text(encoding="utf-8"))
            conn.execute(SQL_STAGE2.read_text(encoding="utf-8"))
            rows2 = conn.execute(
                "SELECT table_name FROM information_schema.tables WHERE table_schema = %s",
                (test_schema,),
            ).fetchall()
            assert {"llm_decisions", "generation_lineage"}.issubset({row[0] for row in rows2})
        finally:
            conn.execute(f"DROP SCHEMA IF EXISTS {test_schema} CASCADE")


def test_postgres_harness_store_live_crud_constraints_and_pagination():
    settings = Settings.from_env()
    store = PostgresHarnessStore(settings.postgres_url, open_pool=True)
    run_id = str(uuid4())
    genome_id = str(uuid4())
    portfolio_id = str(uuid4())
    order_id = str(uuid4())
    base_ts = datetime(2026, 12, 18, 3, 45, 0, tzinfo=timezone.utc)

    try:
        store.apply_migrations(include_stage2=False)

        store.upsert_instrument(
            instrument_token=738561,
            symbol="RELIANCE",
            exchange="NSE",
            tick_size=0.10,
            cas_eligible=True,
        )

        # Both RAW and ADJUSTED candles coexist under composite PK (instrument_token, timeframe, ts, price_basis)
        candles = [
            Candle(
                symbol="RELIANCE",
                instrument_token=738561,
                timeframe="1m",
                ts=base_ts + timedelta(minutes=i),
                open=1300.0 + i,
                high=1302.0 + i,
                low=1299.0 + i,
                close=1301.0 + i,
                volume=100 + i,
                price_basis="ADJUSTED",
                volume_basis="DELTA",
            )
            for i in range(3)
        ] + [
            Candle(
                symbol="RELIANCE",
                instrument_token=738561,
                timeframe="1m",
                ts=base_ts,
                open=1300.0,
                high=1302.0,
                low=1299.0,
                close=1301.0,
                volume=100,
                price_basis="RAW",
                volume_basis="DELTA",
            )
        ]
        assert store.save_candles_bulk(candles) == 4

        page1, next_cursor, has_more = store.query_candles(
            symbol="RELIANCE",
            timeframe="1m",
            start=base_ts,
            end=base_ts + timedelta(minutes=10),
            limit=2,
            price_basis="ADJUSTED",
        )
        assert len(page1) == 2
        assert has_more is True
        page2, next2, has_more2 = store.query_candles(
            symbol="RELIANCE",
            timeframe="1m",
            start=base_ts,
            end=base_ts + timedelta(minutes=10),
            limit=2,
            cursor=next_cursor,
            price_basis="ADJUSTED",
        )
        assert len(page2) == 1
        assert has_more2 is False
        assert next2 is None

        store.upsert_genome(
            genome_id=genome_id,
            name="mvp_vwap_orb",
            generation=0,
            compiled_policy_version="v1_ohlcv",
            niche_cell="TREND_LOWVOL:ORB",
            product="MIS",
            config_json={"lookback": 15},
            config_hash=f"hash_{uuid4().hex}",
            status="CANDIDATE",
            created_by="test",
        )
        store.upsert_run(
            run_id=run_id,
            mode="BACKTEST",
            status="RUNNING",
            data_source="VENDOR",
            seed=42,
            sim_config_json={"slippage": "1.5x"},
            hard_limits_json={"max_ops": 5},
        )
        store.upsert_portfolio(
            portfolio_id=portfolio_id,
            run_id=run_id,
            bot_id="bot-0",
            genome_id=genome_id,
            initial_cash=100000.0,
            cash=100000.0,
            reserved_cash=0.0,
            equity=100000.0,
            high_water_mark=100000.0,
            principal_floor=0.0,
        )

        # DB CHECK constraint rejects negative cash
        with pytest.raises(psycopg.errors.CheckViolation):
            store.upsert_portfolio(
                portfolio_id=portfolio_id,
                run_id=run_id,
                bot_id="bot-0",
                genome_id=genome_id,
                initial_cash=100000.0,
                cash=-1.0,
                reserved_cash=0.0,
                equity=100000.0,
                high_water_mark=100000.0,
                principal_floor=0.0,
            )

        store.upsert_position(
            portfolio_id=portfolio_id,
            run_id=run_id,
            symbol="RELIANCE",
            product="MIS",
            qty=10,
            avg_entry_price=1300.0,
        )
        store.upsert_order(
            order_id=order_id,
            run_id=run_id,
            portfolio_id=portfolio_id,
            genome_id=genome_id,
            client_order_tag=f"tb_{uuid4().hex[:14]}",
            symbol="RELIANCE",
            instrument_token=738561,
            product="MIS",
            side="BUY",
            order_type="LIMIT",
            qty=10,
            status="PENDING_SUBMIT",
            submitted_ts=base_ts,
        )
        # Webhook fill deduplication on (order_id, broker_trade_id)
        f1 = store.insert_fill(
            fill_id=str(uuid4()),
            run_id=run_id,
            portfolio_id=portfolio_id,
            genome_id=genome_id,
            order_id=order_id,
            broker_trade_id="BRK-TRD-999",
            symbol="RELIANCE",
            product="MIS",
            side="BUY",
            qty=10,
            exec_price=1300.5,
            total_cost=12.5,
            executed_ts=base_ts,
        )
        f2 = store.insert_fill(
            fill_id=str(uuid4()),
            run_id=run_id,
            portfolio_id=portfolio_id,
            genome_id=genome_id,
            order_id=order_id,
            broker_trade_id="BRK-TRD-999",
            symbol="RELIANCE",
            product="MIS",
            side="BUY",
            qty=10,
            exec_price=1300.5,
            total_cost=12.5,
            executed_ts=base_ts,
        )
        assert f1 is True
        assert f2 is False
    finally:
        # Clean test rows
        with store._connection() as conn:
            conn.execute("DELETE FROM fills WHERE run_id = %s", (run_id,))
            conn.execute("DELETE FROM simulated_orders WHERE run_id = %s", (run_id,))
            conn.execute("DELETE FROM positions WHERE run_id = %s", (run_id,))
            conn.execute("DELETE FROM virtual_portfolios WHERE run_id = %s", (run_id,))
            conn.execute("DELETE FROM runs WHERE run_id = %s", (run_id,))
            conn.execute("DELETE FROM genomes WHERE genome_id = %s", (genome_id,))
            conn.execute("DELETE FROM candles_1m WHERE instrument_token = 738561 AND ts >= %s", (base_ts,))
            conn.commit()
        store.close()


def test_redis_live_fernet_session_round_trip():
    settings = Settings.from_env()
    store = RedisStateStore(settings.redis_url)
    assert store.ping() is True
    key = Fernet.generate_key().decode("ascii")
    test_key = f"kite:session:test:{uuid4().hex[:8]}"
    payload = {"access_token": "live-tok", "mode": "live"}
    store.set_encrypted_json(test_key, payload, enc_key=key, ttl_seconds=60)
    assert store.get_encrypted_json(test_key, enc_key=key) == payload
    assert store._client.ttl(test_key) > 0
    store._client.delete(test_key)
