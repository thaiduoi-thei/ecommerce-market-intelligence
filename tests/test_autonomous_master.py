"""Acceptance tests for Autonomous Runner, Campaign Calendar, Time Slots, Freshness, and Intraday History."""

from datetime import datetime
from pathlib import Path

import polars as pl
import pytest

from src.autonomous.campaign import (
    classify_freshness_status,
    determine_slot_phase,
    get_active_campaign_context,
)
from src.autonomous.runner import execution_lock
from src.db.repository import MarketRepository


def test_time_slot_phases():
    base_date = datetime(2026, 12, 12, 11, 56)
    assert determine_slot_phase(base_date, "12:00", "14:00", 5, 5) == "PRE_SLOT"
    assert determine_slot_phase(datetime(2026, 12, 12, 12, 5), "12:00", "14:00", 5, 5) == "SLOT_START"
    assert determine_slot_phase(datetime(2026, 12, 12, 12, 30), "12:00", "14:00", 5, 5) == "IN_SLOT"
    assert determine_slot_phase(datetime(2026, 12, 12, 13, 56), "12:00", "14:00", 5, 5) == "PRE_CLOSE"
    assert determine_slot_phase(datetime(2026, 12, 12, 14, 3), "12:00", "14:00", 5, 5) == "POST_SLOT"
    assert determine_slot_phase(datetime(2026, 12, 12, 15, 0), "12:00", "14:00", 5, 5) is None


def test_freshness_classification():
    assert classify_freshness_status("api", price_changed=True) == "FRESH_CHANGED"
    assert classify_freshness_status("api", price_changed=False) == "FRESH_UNCHANGED"
    assert classify_freshness_status("db_cache") == "CACHED_RESPONSE"
    assert classify_freshness_status("db_stale") == "STALE_DATA"
    assert classify_freshness_status("not_found") == "SOURCE_UNAVAILABLE"
    assert classify_freshness_status("api", is_duplicate=True) == "DUPLICATE_INGESTION"


def test_campaign_calendar_and_intraday_preservation(tmp_path: Path):
    db_file = tmp_path / "auto_camp.duckdb"
    with MarketRepository(db_file) as repo:
        assert get_active_campaign_context(repo, datetime(2026, 12, 12, 12, 5))["operating_mode"] == "BAU"

        repo.upsert_campaign("c_1212", "12.12 Sale", "Double Day", "2026-12-12 00:00:00", "2026-12-12 23:59:59")
        repo.upsert_time_slot("c_1212_1200", "c_1212", "Noon Slot", "12:00", "14:00")
        ctx = get_active_campaign_context(repo, datetime(2026, 12, 12, 12, 5))
        assert ctx["operating_mode"] == "CAMPAIGN"
        assert ctx["slot_phase"] == "SLOT_START"

        # Multiple intraday observations on the same day must be preserved
        obs_df = pl.DataFrame([
            {
                "obs_id": "run1:1:100", "platform": "shopee_vn", "shop_id": "1", "product_id": "100", "sku_id": "DEFAULT",
                "observed_at": "2026-12-12 11:55:00", "source_updated_at": "2026-12-12 11:50:00",
                "campaign_id": "c_1212", "time_slot_id": "c_1212_1200",
                "original_price": 100000.0, "listing_price": 90000.0, "verified_sku_price": None,
                "price_type": "listing", "promotion_evidence": None, "data_source": "api",
                "freshness_status": "FRESH_CHANGED", "collection_run_id": "run1",
            },
            {
                "obs_id": "run2:1:100", "platform": "shopee_vn", "shop_id": "1", "product_id": "100", "sku_id": "DEFAULT",
                "observed_at": "2026-12-12 12:30:00", "source_updated_at": "2026-12-12 12:25:00",
                "campaign_id": "c_1212", "time_slot_id": "c_1212_1200",
                "original_price": 100000.0, "listing_price": 80000.0, "verified_sku_price": None,
                "price_type": "listing", "promotion_evidence": "verified_flash_sale", "data_source": "api",
                "freshness_status": "FRESH_CHANGED", "collection_run_id": "run2",
            },
        ])
        assert repo.insert_intraday_observations(obs_df) == 2
        assert repo.query_df("SELECT COUNT(*) FROM intraday_price_observation").item(0, 0) == 2


def test_execution_lock_prevents_overlap(tmp_path: Path):
    lf = tmp_path / "test.lock"
    with execution_lock(lf):
        with pytest.raises(RuntimeError, match="lock active"):
            with execution_lock(lf):
                pass
