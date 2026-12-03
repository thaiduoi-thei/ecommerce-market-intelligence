"""Tests for Official Shopee Category Master, hierarchy validation, reconciliation, and adaptive keywords."""

from pathlib import Path

from src.analytics.queries import get_observed_category_directory, get_official_categories_by_parent
from src.collectors.shopee_category_guide import parse_and_validate_categories, suggest_seed_keywords_for_category
from src.db.repository import MarketRepository


def test_parse_and_validate_hierarchy():
    sample = [
        {
            "category_id": 101925,
            "category_name": "Đồ chơi đuổi bắt",
            "mtime": 1700000000,
            "path": [
                {"category_id": 100631, "category_name": "Chăm Sóc Thú Cưng"},
                {"category_id": 100668, "category_name": "Phụ kiện cho thú cưng"},
                {"category_id": 100919, "category_name": "Đồ chơi"},
                {"category_id": 101677, "category_name": "Đồ chơi cho chó mèo"},
                {"category_id": 101925, "category_name": "Đồ chơi đuổi bắt"},
            ],
        }
    ]
    df, rep = parse_and_validate_categories(sample, api_total=1)
    assert rep["extraction_complete"] is True
    assert rep["max_depth"] == 5
    assert rep["total_unique_nodes"] == 5
    assert rep["missing_parent_ids"] == []
    assert rep["duplicate_leaf_ids"] == []
    assert df.filter(df["level"] == 5).item(0, "parent_id") == "101677"


def test_category_master_upsert_reconciliation_and_cascading(tmp_path: Path):
    db_file = tmp_path / "cat_master.duckdb"
    sample = [
        {
            "category_id": 100908,
            "category_name": "Thức ăn cho mèo",
            "mtime": 1700000000,
            "path": [
                {"category_id": 100631, "category_name": "Chăm Sóc Thú Cưng"},
                {"category_id": 100667, "category_name": "Thức ăn cho thú cưng"},
                {"category_id": 100908, "category_name": "Thức ăn cho mèo"},
            ],
        }
    ]
    df, _ = parse_and_validate_categories(sample, api_total=1)

    with MarketRepository(db_file) as repo:
        c1 = repo.upsert_official_categories(df)
        c2 = repo.upsert_official_categories(df)
        assert c1 == 3 and c2 == 3
        assert repo.query_df("SELECT COUNT(*) FROM official_category_master").item(0, 0) == 3

        l1 = get_official_categories_by_parent(repo, level=1)
        assert l1.height == 1 and l1.item(0, "category_id") == "100631"
        l2 = get_official_categories_by_parent(repo, level=2, parent_id="100631")
        assert l2.height == 1 and l2.item(0, "category_id") == "100667"
        obs = get_observed_category_directory(repo)
        assert obs.height == 0  # no products yet in tmp db


def test_adaptive_seed_keywords():
    kws = suggest_seed_keywords_for_category("Thức ăn cho mèo", "Chăm Sóc Thú Cưng > Thức ăn cho thú cưng > Thức ăn cho mèo")
    assert "Thức ăn cho mèo" in kws
    assert len(kws) >= 1
