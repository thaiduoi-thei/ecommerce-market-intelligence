"""Phase 2 tests: category switching, API failure recovery, and analytics layer."""

from pathlib import Path
from unittest.mock import patch

from src.analytics.queries import get_available_categories, get_master_products, get_sidebar_metrics
from src.collectors.shopee_addlivetag import AddlivetagShopeeCollector
from src.config import ResearchConfig
from src.db.repository import MarketRepository
from src.pipeline import run_pipeline


def test_category_switching_without_code_changes(tmp_path: Path):
    db_file = tmp_path / "cat_switch.duckdb"
    xlsx_file = tmp_path / "cat_switch.xlsx"

    # Category 1: Pet food subset
    r1 = run_pipeline(
        config=ResearchConfig(
            category_id="100631",
            category_name="Pet Food",
            seed_keywords=["hạt", "pate"],
            max_items=30,
        ),
        mode="seed",
        db_path=db_file,
        excel_path=xlsx_file,
        sync_excel=False,
    )
    assert 1 <= r1["products_upserted"] <= 30

    # Category 2: Pet hygiene subset (switches category_name & keywords cleanly)
    r2 = run_pipeline(
        config=ResearchConfig(
            category_id="100631",
            category_name="Pet Hygiene",
            seed_keywords=["sữa tắm"],
            max_items=20,
        ),
        mode="seed",
        db_path=db_file,
        excel_path=xlsx_file,
        sync_excel=False,
    )
    assert 1 <= r2["products_upserted"] <= 20

    with MarketRepository(db_file) as repo:
        cats = get_available_categories(repo)
        assert "Pet Food" in cats
        assert "Pet Hygiene" in cats
        sb = get_sidebar_metrics(repo)
        assert sb["products"] >= r1["products_upserted"]
        hygiene_df = get_master_products(repo, category_filter="Pet Hygiene")
        assert hygiene_df.height >= 1


def test_api_failure_recovery(tmp_path: Path):
    collector = AddlivetagShopeeCollector(api_key="dummy_invalid_key", raw_dir=tmp_path / "raw")
    with patch("httpx.Client.get", side_effect=RuntimeError("Simulated network outage")):
        caps = collector.validate_capabilities()
        assert caps["market_search"] is False
        assert caps["price_history"] is False
        assert caps["product_detail_batch"] is False
