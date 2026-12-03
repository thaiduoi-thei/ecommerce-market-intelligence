"""Tests for Data Quality checks, Product Intelligence, and Promotion Intelligence."""

import polars as pl

from src.config import ResearchConfig
from src.intelligence.product_intel import enrich_product_intelligence
from src.intelligence.promo_intel import build_promotion_records
from src.quality.validator import run_quality_checks


def test_quality_and_intelligence_rules():
    cfg = ResearchConfig(category_id="100631", reference_brands=["Whiskas", "Royal Canin"])
    listings = pl.DataFrame(
        [
            {
                "platform": "shopee_vn",
                "shop_id": "111",
                "item_id": "222",
                "variant_id": "DEFAULT",
                "product_name": "Thức ăn cho mèo Whiskas 1.2kg tặng kèm 2 gói pate",
                "shop_name": "Whiskas Official Store",
                "cat_id": "100631",
                "category_name": "Pet",
                "listing_price": 120000.0,
                "original_price": None,
                "price_min": 110000.0,
                "price_max": 130000.0,
                "price_cv": 0.08,
                "days_tracked": 10,
                "product_link": "https://shopee.vn/product/111/222",
                "image_url": "https://cf.shopee.vn/img.jpg",
                "rating": 4.9,
                "data_source": "test",
                "freshness_at": "2026-12-02T10:00:00",
            },
            {
                "platform": "shopee_vn",
                "shop_id": "111",
                "item_id": "333",
                "variant_id": "DEFAULT",
                "product_name": "Bad Price Item",
                "shop_name": "Shop B",
                "cat_id": "999999",
                "category_name": "Pet",
                "listing_price": 0.0,
                "original_price": None,
                "price_min": 50000.0,
                "price_max": 10000.0,
                "price_cv": 0.9,
                "days_tracked": 0,
                "product_link": "https://shopee.vn/product/111/333",
                "image_url": "https://cf.shopee.vn/img2.jpg",
                "rating": None,
                "data_source": "test",
                "freshness_at": "2026-12-02T10:00:00",
            },
        ]
    )
    history = pl.DataFrame(
        [
            {
                "platform": "shopee_vn",
                "shop_id": "111",
                "item_id": "222",
                "variant_id": "DEFAULT",
                "obs_date": "2026-12-01",
                "price": 120000.0,
                "original_price": 150000.0,
                "discount_percent": 20.0,
                "currency": "VND",
                "flash_sale": True,
                "stock_available": 50,
                "changed": True,
                "recorded_time": "2026-12-01 10:00:00",
                "data_source": "test",
            }
        ]
    )
    meta = pl.DataFrame(schema={
        "platform": pl.Utf8, "shop_id": pl.Utf8, "item_id": pl.Utf8,
        "history_status": pl.Utf8, "history_reason": pl.Utf8,
        "points_count": pl.Int64, "last_price_update": pl.Utf8, "current_price_alltime": pl.Float64,
    })

    deduped, ex_df, summary = run_quality_checks(listings, history, meta, cfg, run_id="r1")
    assert deduped.height == 2
    assert summary["total_exceptions"] >= 3  # category mismatch, non-positive price, zero days tracked

    enriched = enrich_product_intelligence(deduped, cfg)
    r0 = enriched.filter(pl.col("item_id") == "222").row(0, named=True)
    assert r0["brand"] == "Whiskas"
    assert r0["pack_size_value"] == 1200.0
    assert r0["pack_size_unit"] == "g"
    assert r0["unit_price_vnd"] == 10000.0  # 120,000 / 1200 * 100 = 10,000 VND per 100g
    assert r0["seller_type"] == "official_or_brand_store"

    promos = build_promotion_records(enriched, history)
    p0 = promos.filter(pl.col("product_key") == "shopee_vn:111:222").row(0, named=True)
    assert p0["flash_sale_verified"] is True
    assert p0["checkout_price_verified"] is False
    assert p0["gift_signal"] is not None
