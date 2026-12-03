"""Regression tests for NexGard/Frontline pilot assortment classification & GWP exclusion."""

import polars as pl

from src.config import ResearchConfig
from src.intelligence.product_intel import enrich_product_intelligence
from src.intelligence.shop_benchmark import compute_shop_benchmarks


def test_assortment_classification_and_gwp_exclusion():
    cfg = ResearchConfig(
        category_id="100631",
        category_name="Pet Health",
        reference_brands=["NexGard", "Frontline"],
        category_rules={
            "active_ingredient_rules": {"Afoxolaner": ["nexgard"], "Fipronil": ["frontline"]},
        },
    )
    df = pl.DataFrame([
        {
            "platform": "shopee_vn", "shop_id": "959222388", "item_id": "1", "variant_id": "DEFAULT",
            "product_name": "NexGard Spectra viên nhai cho chó hộp 3 viên",
            "shop_name": "NexGard & Frontline Việt Nam", "cat_id": "100631", "category_name": "Pet Health",
            "listing_price": 450000.0, "original_price": None, "price_min": 450000.0, "price_max": 450000.0,
            "price_cv": 0.0, "days_tracked": 5, "product_link": "u1", "image_url": "i1",
            "rating": 5.0, "data_source": "test", "freshness_at": "2026-12-03",
        },
        {
            "platform": "shopee_vn", "shop_id": "959222388", "item_id": "2", "variant_id": "DEFAULT",
            "product_name": "[Combo 2 hộp] Frontline Plus nhỏ gáy cho chó",
            "shop_name": "NexGard & Frontline Việt Nam", "cat_id": "100631", "category_name": "Pet Health",
            "listing_price": 600000.0, "original_price": None, "price_min": 600000.0, "price_max": 600000.0,
            "price_cv": 0.0, "days_tracked": 5, "product_link": "u2", "image_url": "i2",
            "rating": 5.0, "data_source": "test", "freshness_at": "2026-12-03",
        },
        {
            "platform": "shopee_vn", "shop_id": "959222388", "item_id": "3", "variant_id": "DEFAULT",
            "product_name": "Túi vải quà tặng không bán kèm đơn NexGard",
            "shop_name": "NexGard & Frontline Việt Nam", "cat_id": "100631", "category_name": "Pet Health",
            "listing_price": 1000.0, "original_price": None, "price_min": 1000.0, "price_max": 1000.0,
            "price_cv": 0.0, "days_tracked": 5, "product_link": "u3", "image_url": "i3",
            "rating": 5.0, "data_source": "test", "freshness_at": "2026-12-03",
        },
    ])
    enr = enrich_product_intelligence(df, cfg)
    cats = dict(zip(enr["item_id"].to_list(), enr["listing_category"].to_list()))
    assert cats["1"] == "MULTI_PACK"
    assert cats["2"] == "BUNDLE_DEAL"
    assert cats["3"] == "GWP_NON_SALE"
    assert enr.filter(pl.col("item_id") == "1").item(0, "active_ingredient") == "Afoxolaner"

    # GWP_NON_SALE must be excluded from target shop commercial benchmarking
    bench, b_sum, _ = compute_shop_benchmarks(enr, target_shop_id="959222388", matching_mode="Exact Product Match")
    assert b_sum["total_target_products"] == 2


def test_nexgard_combo_spectra_original_never_cross_match():
    cfg = ResearchConfig(
        category_id="100631",
        category_name="Pet Health",
        reference_brands=["NexGard"],
        category_rules={
            "product_type_rules": {
                "Spot-On Drops": ["nhỏ gáy", "nexgard combo"],
                "Chewable Tablet": ["viên nhai"],
            },
            "target_animal_rules": {"Dog": ["chó"], "Cat": ["mèo"]},
        },
    )
    df = pl.DataFrame([
        {
            "platform": "shopee_vn", "shop_id": "959222388", "item_id": "10", "variant_id": "DEFAULT",
            "product_name": "[Combo 2 hộp] NexGard - Viên nhai phòng ve cho Chó",
            "shop_name": "Target", "cat_id": "100631", "category_name": "Pet Health",
            "listing_price": 2034000.0, "original_price": None, "price_min": 2034000.0, "price_max": 2034000.0,
            "price_cv": 0.0, "days_tracked": 5, "product_link": "u10", "image_url": "i10",
            "rating": 5.0, "data_source": "test", "freshness_at": "2026-12-03",
        },
        {
            "platform": "shopee_vn", "shop_id": "959222388", "item_id": "11", "variant_id": "DEFAULT",
            "product_name": "[Combo 2 hộp] NexGard SPECTRA - Viên nhai cho Chó",
            "shop_name": "Target", "cat_id": "100631", "category_name": "Pet Health",
            "listing_price": 1956000.0, "original_price": None, "price_min": 1956000.0, "price_max": 1956000.0,
            "price_cv": 0.0, "days_tracked": 5, "product_link": "u11", "image_url": "i11",
            "rating": 5.0, "data_source": "test", "freshness_at": "2026-12-03",
        },
        {
            "platform": "shopee_vn", "shop_id": "959222388", "item_id": "12", "variant_id": "DEFAULT",
            "product_name": "[Combo 2 hộp] NexGard COMBO - Ống nhỏ gáy cho Mèo",
            "shop_name": "Target", "cat_id": "100631", "category_name": "Pet Health",
            "listing_price": 1878000.0, "original_price": None, "price_min": 1878000.0, "price_max": 1878000.0,
            "price_cv": 0.0, "days_tracked": 5, "product_link": "u12", "image_url": "i12",
            "rating": 5.0, "data_source": "test", "freshness_at": "2026-12-03",
        },
        {
            "platform": "shopee_vn", "shop_id": "1834431513", "item_id": "20", "variant_id": "DEFAULT",
            "product_name": "[Combo 2 hộp] NexGard Combo Cat - Ống Nhỏ Gáy Cho Mèo",
            "shop_name": "ViphaPet", "cat_id": "100631", "category_name": "Pet Health",
            "listing_price": 1849000.0, "original_price": None, "price_min": 1849000.0, "price_max": 1849000.0,
            "price_cv": 0.0, "days_tracked": 5, "product_link": "u20", "image_url": "i20",
            "rating": 5.0, "data_source": "test", "freshness_at": "2026-12-03",
        },
    ])
    enr = enrich_product_intelligence(df, cfg)
    bench, b_sum, _ = compute_shop_benchmarks(enr, target_shop_id="959222388", matching_mode="Exact Product Match")
    assert b_sum["matched_products"] == 1
    assert bench.filter(pl.col("comp_seller_count") > 0).item(0, "product_name").startswith("[Combo 2 hộp] NexGard COMBO")


def test_weight_range_with_kg_hyphen_never_becomes_pack_size():
    cfg = ResearchConfig(category_id="100631", category_name="Pet Health", reference_brands=["Heartgard"])
    df = pl.DataFrame([{
        "platform": "shopee_vn", "shop_id": "959222388", "item_id": "99", "variant_id": "DEFAULT",
        "product_name": "Heartgard Plus - Viên nhai xổ giun tim dành cho chó (11.5kg-22.5kg)",
        "shop_name": "Target", "cat_id": "100631", "category_name": "Pet Health",
        "listing_price": 558000.0, "original_price": None, "price_min": 558000.0, "price_max": 558000.0,
        "price_cv": 0.0, "days_tracked": 5, "product_link": "u99", "image_url": "i99",
        "rating": 5.0, "data_source": "test", "freshness_at": "2026-12-03",
    }])
    enr = enrich_product_intelligence(df, cfg)
    r = enr.row(0, named=True)
    assert r["weight_range"] == "11.5kg-22.5kg"
    assert r["pack_size_value"] is None


