"""Phase 3 tests: Category relevance, product normalization, price intelligence, and 7-sheet Excel."""

from pathlib import Path

import openpyxl
import polars as pl

from src.config import ResearchConfig
from src.db.repository import MarketRepository
from src.excel_io.workbook import export_workbook_from_db, import_workbook_to_db
from src.intelligence.price_intel import compute_price_intelligence, detect_price_change_alerts
from src.intelligence.product_intel import enrich_product_intelligence
from src.pipeline import run_pipeline


def _pet_health_config(max_items: int = 100) -> ResearchConfig:
    return ResearchConfig(
        category_id="100631",
        category_name="Pet Health & Parasite Control",
        reference_brands=["NexGard", "Bravecto", "Simparica", "Frontline"],
        max_items=max_items,
        category_rules={
            "include_keywords": ["ve rận", "bọ chét", "nhỏ gáy", "viên nhai", "tẩy giun", "nexgard", "bravecto", "sữa tắm ve rận"],
            "exclude_keywords": ["quần áo", "chuồng", "bát ăn", "đồ chơi"],
            "subcategory_rules": {
                "Parasite Control": ["ve rận", "bọ chét", "nhỏ gáy", "viên nhai", "nexgard", "bravecto"],
                "Deworming": ["tẩy giun", "sán"],
            },
            "product_type_rules": {
                "Chewable Tablet": ["viên nhai", "nexgard", "bravecto", "simparica"],
                "Spot-On Drops": ["nhỏ gáy", "frontline"],
                "Medicated Shampoo": ["sữa tắm"],
            },
            "target_animal_rules": {
                "Dog": ["chó", "dog", "cún"],
                "Cat": ["mèo", "cat"],
            },
        },
    )


def test_category_relevance_and_product_normalization():
    cfg = _pet_health_config()
    df = pl.DataFrame(
        [
            {
                "platform": "shopee_vn", "shop_id": "1", "item_id": "101", "variant_id": "DEFAULT",
                "product_name": "Viên nhai NexGard Spectra 150mg trị ve rận bọ chét cho chó 15-30kg hộp 3 viên",
                "shop_name": "Pet Vet Official", "cat_id": "100631", "category_name": "Pet Health",
                "listing_price": 450000.0, "original_price": None, "price_min": 420000.0, "price_max": 480000.0,
                "price_cv": 0.05, "days_tracked": 10, "product_link": "https://shopee.vn/1/101",
                "image_url": "https://cf.shopee.vn/1.jpg", "rating": 5.0, "data_source": "test", "freshness_at": "2026-12-02",
            },
            {
                "platform": "shopee_vn", "shop_id": "1", "item_id": "102", "variant_id": "DEFAULT",
                "product_name": "Quần áo mùa đông cho chó cưng",
                "shop_name": "Pet Fashion", "cat_id": "100631", "category_name": "Pet Health",
                "listing_price": 80000.0, "original_price": None, "price_min": 80000.0, "price_max": 80000.0,
                "price_cv": 0.0, "days_tracked": 5, "product_link": "https://shopee.vn/1/102",
                "image_url": "https://cf.shopee.vn/2.jpg", "rating": 4.8, "data_source": "test", "freshness_at": "2026-12-02",
            },
            {
                "platform": "shopee_vn", "shop_id": "1", "item_id": "103", "variant_id": "DEFAULT",
                "product_name": "Lược chải lông thú cưng đa năng",
                "shop_name": "Pet Tools", "cat_id": "100631", "category_name": "Pet Health",
                "listing_price": 50000.0, "original_price": None, "price_min": 50000.0, "price_max": 50000.0,
                "price_cv": 0.0, "days_tracked": 5, "product_link": "https://shopee.vn/1/103",
                "image_url": "https://cf.shopee.vn/3.jpg", "rating": 4.7, "data_source": "test", "freshness_at": "2026-12-02",
            },
        ]
    )
    enriched = enrich_product_intelligence(df, cfg)
    r0 = enriched.filter(pl.col("item_id") == "101").row(0, named=True)
    assert r0["relevance_status"] == "relevant"
    assert r0["brand"] == "NexGard"
    assert r0["product_type"] == "Chewable Tablet"
    assert r0["target_animal"] == "Dog"
    assert r0["weight_range"] == "15-30kg"
    assert r0["strength_dosage"] == "150mg"
    assert r0["pack_size_value"] == 3.0
    assert r0["pack_size_unit"] == "viên"
    assert r0["unit_price_vnd"] == 150000.0
    assert r0["variant_id"] == "DEFAULT"

    r1 = enriched.filter(pl.col("item_id") == "102").row(0, named=True)
    assert r1["relevance_status"] == "irrelevant"
    r2 = enriched.filter(pl.col("item_id") == "103").row(0, named=True)
    assert r2["relevance_status"] == "uncertain"

    priced = compute_price_intelligence(enriched, reference_brand="NexGard")
    # Irrelevant & uncertain items must NOT be included in comparable benchmarks
    assert priced.filter(pl.col("item_id") == "102").row(0, named=True)["comp_group_count"] is None


def test_price_change_alerts():
    hist = pl.DataFrame(
        [
            {"product_key": "p1", "obs_date": "2026-11-01", "price": 100000.0},
            {"product_key": "p1", "obs_date": "2026-12-01", "price": 125000.0},
            {"product_key": "p2", "obs_date": "2026-11-01", "price": 100000.0},
            {"product_key": "p2", "obs_date": "2026-12-01", "price": 75000.0},
        ]
    )
    alerts = detect_price_change_alerts(hist, threshold_pct=15.0)
    assert alerts.height == 2
    assert alerts.filter(pl.col("product_key") == "p1").item(0, "alert_type") == "PRICE_INCREASE_ALERT"
    assert alerts.filter(pl.col("product_key") == "p2").item(0, "alert_type") == "PRICE_DROP_ALERT"


def test_excel_7_sheets_and_manual_promo_roundtrip(tmp_path: Path):
    db_file = tmp_path / "p3_excel.duckdb"
    xlsx_file = tmp_path / "p3_mapping.xlsx"
    run_pipeline(config=_pet_health_config(max_items=25), mode="seed", db_path=db_file, excel_path=xlsx_file, sync_excel=True)

    wb = openpyxl.load_workbook(xlsx_file)
    expected_sheets = {
        "Research Input", "Category Rules", "Brand Mapping", "Product Mapping",
        "Manual Corrections", "Manual Promotions", "Exception Review",
    }
    assert expected_sheets.issubset(set(wb.sheetnames))

    # Add a manual promotion entry
    pk = wb["Product Mapping"].cell(row=2, column=1).value
    ws_mp = wb["Manual Promotions"]
    ws_mp.append([pk, "GIAM20K", "Min spend 150k", "Verified manually"])
    wb.save(xlsx_file)

    with MarketRepository(db_file) as repo:
        stats = import_workbook_to_db(repo, xlsx_file)
        assert stats["manual_mappings_applied"] >= 2
        val = repo.query_df(
            "SELECT manual_voucher_input, manual_purchase_conditions FROM promotion_history WHERE product_key = ? LIMIT 1",
            [pk],
        ).row(0, named=True)
        assert val["manual_voucher_input"] == "GIAM20K"
        assert val["manual_purchase_conditions"] == "Min spend 150k"
        export_workbook_from_db(repo, xlsx_file, import_existing_first=True)
