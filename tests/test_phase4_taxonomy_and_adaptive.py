"""Phase 4 tests: incremental taxonomy maintenance and Adaptive Keyword Discovery."""

from pathlib import Path

import polars as pl

from src.collectors.shopee_category_guide import parse_and_validate_categories
from src.db.repository import MarketRepository
from src.intelligence.adaptive_discovery import (
    evaluate_keyword_yield,
    expand_keywords_from_products,
    generate_initial_keywords,
)


def test_incremental_taxonomy_maintenance_detects_changes(tmp_path: Path):
    db_file = tmp_path / "tax_maint.duckdb"
    v1_leaves = [
        {
            "category_id": 100908,
            "category_name": "Thức ăn cho mèo",
            "mtime": 1700000000,
            "path": [
                {"category_id": 100631, "category_name": "Chăm Sóc Thú Cưng"},
                {"category_id": 100908, "category_name": "Thức ăn cho mèo"},
            ],
        },
        {
            "category_id": 100999,
            "category_name": "Danh mục cũ",
            "mtime": 1700000000,
            "path": [
                {"category_id": 100631, "category_name": "Chăm Sóc Thú Cưng"},
                {"category_id": 100999, "category_name": "Danh mục cũ"},
            ],
        },
    ]
    v2_leaves = [
        {
            "category_id": 100908,
            "category_name": "Thức ăn cho mèo (Mới)",  # renamed
            "mtime": 1700000100,
            "path": [
                {"category_id": 100631, "category_name": "Chăm Sóc Thú Cưng"},
                {"category_id": 100667, "category_name": "Thức ăn cho thú cưng"},  # new + moved parent
                {"category_id": 100908, "category_name": "Thức ăn cho mèo (Mới)"},
            ],
        }
    ]
    df1, _ = parse_and_validate_categories(v1_leaves, api_total=2)
    df2, _ = parse_and_validate_categories(v2_leaves, api_total=1)

    with MarketRepository(db_file) as repo:
        repo.upsert_official_categories(df1)
        repo.upsert_official_categories(df2)

        logs = repo.query_df("SELECT new_count, renamed_count, moved_count, inactivated_count FROM taxonomy_sync_log ORDER BY synced_at DESC LIMIT 1").row(0, named=True)
        assert logs["new_count"] == 1        # 100667
        assert logs["renamed_count"] == 1    # 100908
        assert logs["moved_count"] == 1      # 100908 parent 100631 -> 100667
        assert logs["inactivated_count"] == 1  # 100999


def test_adaptive_discovery_expansion_and_broad_rejection():
    init = generate_initial_keywords("Chăm Sóc Thú Cưng", "Chăm Sóc Thú Cưng > Thức ăn cho mèo", "Thức ăn cho mèo")
    assert "Thức ăn cho mèo" in init

    df = pl.DataFrame({
        "product_name": ["Pate Whiskas cho mèo 85g", "Hạt Royal Canin cho mèo 400g", "Pate Me-O cá ngừ"],
        "brand": ["Whiskas", "Royal Canin", "Me-O"],
    })
    expanded = expand_keywords_from_products(df, init, reference_brands=["Whiskas"], max_new=3)
    assert len(expanded) >= 1

    broad = evaluate_keyword_yield("đồ dùng", retrieved=100, new_unique=5, relevant_count=10, api_reported_total=50000)
    assert broad["rejected_too_broad"] is True
    assert broad["accepted"] is False
