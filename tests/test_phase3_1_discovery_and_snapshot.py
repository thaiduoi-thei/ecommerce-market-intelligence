"""Phase 3.1 tests: Snapshot integrity, comparable group strictness, and multi-keyword discovery guard."""

from pathlib import Path

import polars as pl
import pytest

from src.collectors.shopee_addlivetag import AddlivetagShopeeCollector
from src.config import ResearchConfig
from src.intelligence.product_intel import enrich_product_intelligence
from src.pipeline import run_pipeline


def test_snapshot_integrity_skips_unchanged_reruns(tmp_path: Path):
    db_file = tmp_path / "snap_int.duckdb"
    xlsx_file = tmp_path / "snap_int.xlsx"
    cfg = ResearchConfig(config_id="snap_test", max_items=50, category_id="100631", category_name="Pet")

    r1 = run_pipeline(config=cfg, mode="seed", db_path=db_file, excel_path=xlsx_file, sync_excel=False)
    assert r1["snapshots_inserted"] == 50
    assert r1["snapshots_skipped_unchanged"] == 0

    # Same-input re-run must NOT create duplicate snapshots
    r2 = run_pipeline(config=cfg, mode="seed", db_path=db_file, excel_path=xlsx_file, sync_excel=False)
    assert r2["snapshots_inserted"] == 0
    assert r2["snapshots_skipped_unchanged"] == 50
    assert r2["table_counts"]["price_snapshot"] == 50


def test_comparable_group_never_merges_incompatible_strengths_or_sizes():
    cfg = ResearchConfig(category_id="100631", category_name="Pet Health", reference_brands=["NexGard"])
    df = pl.DataFrame(
        [
            {
                "platform": "shopee_vn", "shop_id": "1", "item_id": "1", "variant_id": "DEFAULT",
                "product_name": "Viên nhai NexGard 100mg hộp 3 viên", "shop_name": "Shop A",
                "cat_id": "100631", "category_name": "Pet Health", "listing_price": 300000.0,
                "original_price": None, "price_min": 300000.0, "price_max": 300000.0,
                "price_cv": 0.0, "days_tracked": 5, "product_link": "u1", "image_url": "i1",
                "rating": 5.0, "data_source": "test", "freshness_at": "2026-12-02",
            },
            {
                "platform": "shopee_vn", "shop_id": "1", "item_id": "2", "variant_id": "DEFAULT",
                "product_name": "Viên nhai NexGard 250mg hộp 3 viên", "shop_name": "Shop A",
                "cat_id": "100631", "category_name": "Pet Health", "listing_price": 450000.0,
                "original_price": None, "price_min": 450000.0, "price_max": 450000.0,
                "price_cv": 0.0, "days_tracked": 5, "product_link": "u2", "image_url": "i2",
                "rating": 5.0, "data_source": "test", "freshness_at": "2026-12-02",
            },
        ]
    )
    enriched = enrich_product_intelligence(df, cfg)
    groups = enriched["comparable_group"].to_list()
    assert groups[0] != groups[1]


def test_addlivetag_requires_keyword_for_discovery():
    collector = AddlivetagShopeeCollector(api_key="dummy")
    with pytest.raises(ValueError, match="requires a non-empty keyword"):
        collector.collect(ResearchConfig(category_id="100631", category_name="", seed_keywords=[]), run_id="r_test")
