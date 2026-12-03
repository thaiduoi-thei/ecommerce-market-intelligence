"""Tests for validating real seed CSV and Price History JSON files."""

from src.collectors.seed_loader import SeedCollector
from src.config import ResearchConfig


def test_seed_files_load_and_validate():
    collector = SeedCollector()
    caps = collector.validate_capabilities()
    assert caps["market_search_seed"] is True
    assert caps["price_history_seed"] is True

    res = collector.collect(ResearchConfig(max_items=5000), run_id="test_seed")
    assert res.listings_df.height == 2123
    assert res.history_meta_df.height == 50
    assert res.history_df.height == 249
    with_data = res.history_meta_df.filter(res.history_meta_df["history_status"] == "success")
    assert with_data.height == 26
