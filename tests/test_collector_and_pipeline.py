"""Tests for Addlivetag capability gating and full pipeline execution."""

from pathlib import Path

from src.collectors.shopee_addlivetag import AddlivetagShopeeCollector
from src.config import ResearchConfig
from src.pipeline import run_pipeline


def test_addlivetag_collector_requires_key_for_live():
    collector = AddlivetagShopeeCollector(api_key="")
    auth = collector.get_auth_status()
    assert auth["authenticated"] is False
    caps = collector.validate_capabilities()
    assert caps["live_api"] is False


def test_full_seed_pipeline_end_to_end(tmp_path: Path):
    db_file = tmp_path / "full_e2e.duckdb"
    xlsx_file = tmp_path / "full_e2e.xlsx"
    res = run_pipeline(
        config=ResearchConfig(max_items=2500, category_id="100631", category_name="Pet Care"),
        mode="seed",
        db_path=db_file,
        excel_path=xlsx_file,
        sync_excel=True,
    )
    assert res["status"] == "SUCCESS"
    assert res["items_discovered"] == 2123
    assert res["products_upserted"] == 2123
    assert res["history_points_upserted"] == 249
    assert res["table_counts"]["product_master"] == 2123
    assert res["table_counts"]["price_history"] == 249
    assert xlsx_file.exists()
