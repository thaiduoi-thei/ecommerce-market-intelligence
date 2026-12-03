"""Tests for DuckDB 10-table schema, idempotency, and manual mapping preservation."""

from pathlib import Path

from src.config import ResearchConfig
from src.db.repository import MarketRepository
from src.pipeline import run_pipeline


def test_idempotency_and_manual_lock_preservation(tmp_path: Path):
    db_file = tmp_path / "test_intel.duckdb"
    xlsx_file = tmp_path / "test_mapping.xlsx"
    cfg = ResearchConfig(max_items=100, category_id="100631", category_name="Pet")

    # Run 1
    r1 = run_pipeline(config=cfg, mode="seed", db_path=db_file, excel_path=xlsx_file, sync_excel=False)
    assert r1["products_upserted"] == 100
    assert r1["history_points_upserted"] == 249

    # Apply manual mapping on first product
    with MarketRepository(db_file) as repo:
        counts = repo.get_table_counts()
        assert len(counts) == 10
        pk = repo.query_df("SELECT product_key FROM product_master LIMIT 1").item(0, 0)
        repo.apply_manual_mappings(
            [
                {
                    "mapping_type": "manual_correction",
                    "platform": "shopee_vn",
                    "target_key": pk,
                    "field_name": "brand",
                    "override_value": "VerifiedManualBrand",
                    "notes": "Test lock",
                }
            ]
        )

    # Run 2 (idempotent re-run)
    r2 = run_pipeline(config=cfg, mode="seed", db_path=db_file, excel_path=xlsx_file, sync_excel=False)
    assert r2["table_counts"]["product_master"] == 100
    assert r2["table_counts"]["price_history"] == 249

    with MarketRepository(db_file) as repo:
        row = repo.query_df("SELECT brand, is_manual_locked FROM product_master WHERE product_key = ?", [pk]).row(0, named=True)
        assert row["brand"] == "VerifiedManualBrand"
        assert row["is_manual_locked"] is True
