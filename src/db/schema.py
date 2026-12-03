"""DuckDB schema definitions for all 10 master tables."""

from __future__ import annotations

import threading
import time
from pathlib import Path

import duckdb

_INIT_LOCK = threading.Lock()
_INITIALIZED_DBS: set[str] = set()

DDL_STATEMENTS: list[str] = [
    """
    CREATE TABLE IF NOT EXISTS product_master (
        product_key VARCHAR PRIMARY KEY,
        platform VARCHAR NOT NULL,
        shop_id VARCHAR NOT NULL,
        item_id VARCHAR NOT NULL,
        cat_id VARCHAR,
        category_name VARCHAR,
        product_name VARCHAR NOT NULL,
        product_link VARCHAR,
        image_url VARCHAR,
        rating DOUBLE,
        brand VARCHAR,
        brand_source VARCHAR DEFAULT 'rule',
        product_family VARCHAR,
        segment VARCHAR,
        product_type VARCHAR,
        pack_size_value DOUBLE,
        pack_size_unit VARCHAR,
        pack_count INTEGER DEFAULT 1,
        comparable_group VARCHAR,
        is_manual_locked BOOLEAN DEFAULT FALSE,
        first_seen_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        last_seen_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS seller_master (
        seller_key VARCHAR PRIMARY KEY,
        platform VARCHAR NOT NULL,
        shop_id VARCHAR NOT NULL,
        shop_name VARCHAR,
        seller_type VARCHAR DEFAULT 'unknown',
        first_seen_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        last_seen_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS variant_master (
        variant_key VARCHAR PRIMARY KEY,
        product_key VARCHAR NOT NULL,
        platform VARCHAR NOT NULL,
        shop_id VARCHAR NOT NULL,
        item_id VARCHAR NOT NULL,
        variant_id VARCHAR NOT NULL DEFAULT 'DEFAULT',
        variant_name VARCHAR,
        pack_size_value DOUBLE,
        pack_size_unit VARCHAR,
        unit_price_vnd DOUBLE,
        is_manual_locked BOOLEAN DEFAULT FALSE,
        updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS price_snapshot (
        snapshot_id VARCHAR PRIMARY KEY,
        run_id VARCHAR NOT NULL,
        product_key VARCHAR NOT NULL,
        variant_key VARCHAR NOT NULL,
        platform VARCHAR NOT NULL,
        shop_id VARCHAR NOT NULL,
        item_id VARCHAR NOT NULL,
        variant_id VARCHAR NOT NULL DEFAULT 'DEFAULT',
        listing_price DOUBLE,
        original_price DOUBLE,
        price_min DOUBLE,
        price_max DOUBLE,
        price_cv DOUBLE,
        days_tracked INTEGER,
        unit_price_vnd DOUBLE,
        discount_pct DOUBLE,
        currency VARCHAR DEFAULT 'VND',
        data_source VARCHAR NOT NULL,
        freshness_at TIMESTAMP,
        captured_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS price_history (
        history_key VARCHAR PRIMARY KEY,
        product_key VARCHAR NOT NULL,
        variant_key VARCHAR NOT NULL,
        platform VARCHAR NOT NULL,
        shop_id VARCHAR NOT NULL,
        item_id VARCHAR NOT NULL,
        variant_id VARCHAR NOT NULL DEFAULT 'DEFAULT',
        obs_date DATE NOT NULL,
        price DOUBLE,
        original_price DOUBLE,
        discount_percent DOUBLE,
        currency VARCHAR DEFAULT 'VND',
        flash_sale BOOLEAN,
        stock_available INTEGER,
        changed BOOLEAN,
        recorded_time TIMESTAMP,
        data_source VARCHAR NOT NULL,
        ingested_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS promotion_history (
        promo_key VARCHAR PRIMARY KEY,
        product_key VARCHAR NOT NULL,
        variant_key VARCHAR NOT NULL,
        obs_date DATE NOT NULL,
        original_price DOUBLE,
        listing_price DOUBLE,
        discount_pct DOUBLE,
        flash_sale_verified BOOLEAN,
        voucher_signal VARCHAR,
        combo_signal VARCHAR,
        gift_signal VARCHAR,
        purchase_conditions VARCHAR,
        verified_fields_json VARCHAR,
        inferred_fields_json VARCHAR,
        unavailable_fields_json VARCHAR,
        checkout_price_verified BOOLEAN DEFAULT FALSE,
        data_source VARCHAR NOT NULL,
        updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS research_configuration (
        config_id VARCHAR PRIMARY KEY,
        platform VARCHAR NOT NULL,
        category_id VARCHAR,
        category_name VARCHAR,
        subcategory_name VARCHAR,
        seed_keywords_json VARCHAR,
        excluded_keywords_json VARCHAR,
        reference_brands_json VARCHAR,
        seller_scope VARCHAR DEFAULT 'all',
        specific_shop_ids_json VARCHAR,
        price_min DOUBLE,
        price_max DOUBLE,
        max_items INTEGER DEFAULT 500,
        history_days INTEGER DEFAULT 90,
        batch_size INTEGER DEFAULT 50,
        refresh_frequency VARCHAR DEFAULT 'manual',
        is_active BOOLEAN DEFAULT TRUE,
        updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS manual_mapping (
        mapping_id VARCHAR PRIMARY KEY,
        mapping_type VARCHAR NOT NULL,
        platform VARCHAR NOT NULL,
        target_key VARCHAR NOT NULL,
        field_name VARCHAR NOT NULL,
        override_value VARCHAR,
        notes VARCHAR,
        updated_by VARCHAR DEFAULT 'user',
        updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS exception_queue (
        exception_id VARCHAR PRIMARY KEY,
        run_id VARCHAR NOT NULL,
        product_key VARCHAR,
        platform VARCHAR NOT NULL,
        shop_id VARCHAR,
        item_id VARCHAR,
        rule_code VARCHAR NOT NULL,
        severity VARCHAR NOT NULL,
        field_name VARCHAR,
        observed_value VARCHAR,
        message VARCHAR NOT NULL,
        status VARCHAR DEFAULT 'OPEN',
        resolution_note VARCHAR,
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS run_log (
        run_id VARCHAR PRIMARY KEY,
        config_id VARCHAR,
        platform VARCHAR NOT NULL,
        mode VARCHAR NOT NULL,
        status VARCHAR NOT NULL,
        started_at TIMESTAMP NOT NULL,
        finished_at TIMESTAMP,
        items_discovered INTEGER DEFAULT 0,
        items_upserted INTEGER DEFAULT 0,
        history_points_upserted INTEGER DEFAULT 0,
        exceptions_logged INTEGER DEFAULT 0,
        notes VARCHAR
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS official_category_master (
        category_id VARCHAR PRIMARY KEY,
        category_name VARCHAR NOT NULL,
        level INTEGER NOT NULL,
        parent_id VARCHAR,
        is_leaf BOOLEAN DEFAULT FALSE,
        path_ids VARCHAR,
        path_names VARCHAR,
        mtime BIGINT,
        source VARCHAR DEFAULT 'shopee_seller_edu_v3',
        updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS category_reconciliation (
        reconciliation_id VARCHAR PRIMARY KEY,
        platform VARCHAR NOT NULL,
        addlivetag_cat_id VARCHAR NOT NULL,
        official_category_id VARCHAR,
        official_category_name VARCHAR,
        official_level INTEGER,
        official_path_names VARCHAR,
        product_evidence_count INTEGER DEFAULT 0,
        sample_product_name VARCHAR,
        reconciliation_status VARCHAR NOT NULL,
        updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS taxonomy_sync_log (
        sync_id VARCHAR PRIMARY KEY,
        taxonomy_version VARCHAR NOT NULL,
        source VARCHAR NOT NULL,
        total_nodes INTEGER DEFAULT 0,
        new_count INTEGER DEFAULT 0,
        renamed_count INTEGER DEFAULT 0,
        moved_count INTEGER DEFAULT 0,
        inactivated_count INTEGER DEFAULT 0,
        synced_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS shop_benchmark_profile (
        profile_id VARCHAR PRIMARY KEY,
        target_shop_input VARCHAR NOT NULL,
        target_shop_id VARCHAR NOT NULL,
        target_shop_name VARCHAR,
        competitor_scope VARCHAR DEFAULT 'all_observed',
        competitor_shop_ids_json VARCHAR DEFAULT '[]',
        matching_mode VARCHAR DEFAULT 'Exact Product Match',
        category_filter VARCHAR DEFAULT 'All',
        watchlist_keys_json VARCHAR DEFAULT '[]',
        updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS platform_connection (
        platform VARCHAR PRIMARY KEY,
        state VARCHAR NOT NULL DEFAULT 'NOT_CONNECTED',
        profile_dir VARCHAR,
        last_checked_at TIMESTAMP,
        last_authenticated_at TIMESTAMP,
        detail VARCHAR,
        updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS research_checkpoint (
        checkpoint_id VARCHAR PRIMARY KEY,
        platform VARCHAR NOT NULL,
        task_type VARCHAR NOT NULL,
        target_input VARCHAR NOT NULL,
        config_json VARCHAR,
        completed_keys_json VARCHAR DEFAULT '[]',
        status VARCHAR DEFAULT 'PENDING',
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS campaign_calendar (
        campaign_id VARCHAR PRIMARY KEY,
        campaign_name VARCHAR NOT NULL,
        campaign_type VARCHAR NOT NULL,
        platform VARCHAR NOT NULL DEFAULT 'shopee_vn',
        start_at TIMESTAMP NOT NULL,
        end_at TIMESTAMP NOT NULL,
        timezone VARCHAR DEFAULT 'Asia/Ho_Chi_Minh',
        category_scope VARCHAR DEFAULT 'All',
        brand_scope VARCHAR DEFAULT 'All',
        shop_scope VARCHAR DEFAULT 'All',
        product_scope VARCHAR DEFAULT 'All',
        is_active BOOLEAN DEFAULT TRUE,
        updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS campaign_time_slot (
        slot_id VARCHAR PRIMARY KEY,
        campaign_id VARCHAR NOT NULL,
        slot_label VARCHAR NOT NULL,
        slot_start VARCHAR NOT NULL,
        slot_end VARCHAR NOT NULL,
        pre_slot_minutes INTEGER DEFAULT 5,
        post_slot_minutes INTEGER DEFAULT 5,
        is_active BOOLEAN DEFAULT TRUE
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS product_priority (
        product_key VARCHAR PRIMARY KEY,
        priority_tier VARCHAR NOT NULL DEFAULT 'P2',
        reason VARCHAR,
        updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS intraday_price_observation (
        obs_id VARCHAR PRIMARY KEY,
        platform VARCHAR NOT NULL,
        shop_id VARCHAR NOT NULL,
        product_id VARCHAR NOT NULL,
        sku_id VARCHAR NOT NULL DEFAULT 'DEFAULT',
        observed_at TIMESTAMP NOT NULL,
        source_updated_at TIMESTAMP,
        campaign_id VARCHAR,
        time_slot_id VARCHAR,
        original_price DOUBLE,
        listing_price DOUBLE,
        verified_sku_price DOUBLE,
        price_type VARCHAR DEFAULT 'listing',
        promotion_evidence VARCHAR,
        data_source VARCHAR NOT NULL,
        freshness_status VARCHAR NOT NULL,
        collection_run_id VARCHAR NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS schedule_job_state (
        job_name VARCHAR PRIMARY KEY,
        cadence VARCHAR NOT NULL,
        last_run_at TIMESTAMP,
        last_status VARCHAR,
        next_run_at TIMESTAMP,
        missed_runs_recovered INTEGER DEFAULT 0,
        notes VARCHAR,
        updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
    )
    """,
]


MIGRATION_STATEMENTS: list[str] = [
    "ALTER TABLE product_master ADD COLUMN IF NOT EXISTS subcategory VARCHAR",
    "ALTER TABLE product_master ADD COLUMN IF NOT EXISTS relevance_status VARCHAR DEFAULT 'relevant'",
    "ALTER TABLE product_master ADD COLUMN IF NOT EXISTS relevance_reason VARCHAR",
    "ALTER TABLE product_master ADD COLUMN IF NOT EXISTS target_animal VARCHAR",
    "ALTER TABLE product_master ADD COLUMN IF NOT EXISTS weight_range VARCHAR",
    "ALTER TABLE product_master ADD COLUMN IF NOT EXISTS strength_dosage VARCHAR",
    "ALTER TABLE product_master ADD COLUMN IF NOT EXISTS attribute_provenance_json VARCHAR",
    "ALTER TABLE promotion_history ADD COLUMN IF NOT EXISTS manual_voucher_input VARCHAR",
    "ALTER TABLE promotion_history ADD COLUMN IF NOT EXISTS manual_purchase_conditions VARCHAR",
    "ALTER TABLE promotion_history ADD COLUMN IF NOT EXISTS manual_fields_json VARCHAR",
    "ALTER TABLE research_configuration ADD COLUMN IF NOT EXISTS category_rules_json VARCHAR",
    "ALTER TABLE run_log ADD COLUMN IF NOT EXISTS coverage_json VARCHAR",
    "ALTER TABLE official_category_master ADD COLUMN IF NOT EXISTS is_active BOOLEAN DEFAULT TRUE",
    "ALTER TABLE official_category_master ADD COLUMN IF NOT EXISTS taxonomy_version VARCHAR",
    "ALTER TABLE product_master ADD COLUMN IF NOT EXISTS canonical_product_id VARCHAR",
    "ALTER TABLE product_master ADD COLUMN IF NOT EXISTS gtin_barcode VARCHAR",
    "ALTER TABLE product_master ADD COLUMN IF NOT EXISTS model_code VARCHAR",
    "ALTER TABLE product_master ADD COLUMN IF NOT EXISTS listing_category VARCHAR DEFAULT 'COMMERCIAL_SINGLE'",
    "ALTER TABLE product_master ADD COLUMN IF NOT EXISTS active_ingredient VARCHAR",
]


def init_database(db_path: str) -> duckdb.DuckDBPyConnection:
    """Create database file if needed and initialize all 10 tables plus non-destructive migrations."""
    is_remote_or_mem = db_path == ":memory:" or db_path.startswith("md:")
    norm_path = db_path if is_remote_or_mem else str(Path(db_path).resolve())
    for attempt in range(5):
        try:
            conn = duckdb.connect(db_path)
            break
        except (duckdb.IOException, duckdb.TransactionException):
            if attempt == 4:
                raise
            time.sleep(0.2 * (attempt + 1))

    if norm_path == ":memory:" or norm_path not in _INITIALIZED_DBS:
        with _INIT_LOCK:
            if norm_path == ":memory:" or norm_path not in _INITIALIZED_DBS:
                for ddl in DDL_STATEMENTS:
                    conn.execute(ddl)
                for mig in MIGRATION_STATEMENTS:
                    conn.execute(mig)
                if norm_path != ":memory:":
                    _INITIALIZED_DBS.add(norm_path)
    return conn
