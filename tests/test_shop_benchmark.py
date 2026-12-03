"""Tests for Shop & SKU Price Benchmarking (resolver, 3 matching modes, exclusion, profiles)."""

from pathlib import Path

import polars as pl

from src.db.repository import MarketRepository
from src.intelligence.canonical import build_canonical_product_id, extract_gtin_and_model, parse_shopee_product_urls
from src.intelligence.shop_benchmark import compute_shop_benchmarks, parse_shop_input, resolve_shop_identity


def test_parse_shop_input_variants():
    assert parse_shop_input("https://shopee.vn/shop/39373808") == {"type": "shop_id", "value": "39373808"}
    assert parse_shop_input("https://shopee.vn/product/39373808/19556245088") == {"type": "shop_id", "value": "39373808"}
    assert parse_shop_input("https://shopee.vn/lutpet.vn") == {"type": "username", "value": "lutpet.vn"}
    assert parse_shop_input("39373808") == {"type": "shop_id", "value": "39373808"}


def test_three_matching_modes_and_competitor_exclusion():
    df = pl.DataFrame(
        [
            # Target shop (shop_id='T1')
            {
                "product_key": "shopee_vn:T1:1", "shop_id": "T1", "shop_name": "Target Shop",
                "seller_type": "marketplace_seller", "product_name": "Sữa tắm Dorrikey 510ml",
                "brand": "Dorrikey", "product_type": "Medicated Shampoo", "target_animal": "Dog & Cat",
                "comparable_group": "Skin | Medicated Shampoo | 510ml",
                "pack_size_value": 510.0, "pack_size_unit": "ml", "unit_price_vnd": 10000.0,
                "listing_price": 51000.0, "relevance_status": "relevant", "variant_id": "DEFAULT", "freshness_at": "2026-12-02",
            },
            {
                "product_key": "shopee_vn:T1:2", "shop_id": "T1", "shop_name": "Target Shop",
                "seller_type": "marketplace_seller", "product_name": "Unknown Item",
                "brand": "Unclassified", "product_type": "General", "target_animal": None,
                "comparable_group": "All | General | unspecified_size",
                "pack_size_value": None, "pack_size_unit": None, "unit_price_vnd": None,
                "listing_price": 30000.0, "relevance_status": "relevant", "variant_id": "DEFAULT", "freshness_at": "2026-12-02",
            },
            # Competitor 1 (same exact brand + group)
            {
                "product_key": "shopee_vn:C1:10", "shop_id": "C1", "shop_name": "Comp Mall Official",
                "seller_type": "official_or_brand_store", "product_name": "Sữa tắm Dorrikey 510ml",
                "brand": "Dorrikey", "product_type": "Medicated Shampoo", "target_animal": "Dog & Cat",
                "comparable_group": "Skin | Medicated Shampoo | 510ml",
                "pack_size_value": 510.0, "pack_size_unit": "ml", "unit_price_vnd": 8000.0,
                "listing_price": 40800.0, "relevance_status": "relevant", "variant_id": "DEFAULT", "freshness_at": "2026-12-02",
            },
            # Competitor 2 (different brand, same product_type + unit)
            {
                "product_key": "shopee_vn:C2:20", "shop_id": "C2", "shop_name": "Comp 2",
                "seller_type": "marketplace_seller", "product_name": "Sữa tắm Bioline 300ml",
                "brand": "Bioline", "product_type": "Medicated Shampoo",
                "comparable_group": "Skin | Medicated Shampoo | 300ml",
                "pack_size_value": 300.0, "pack_size_unit": "ml", "unit_price_vnd": 12000.0,
                "listing_price": 36000.0, "relevance_status": "relevant", "variant_id": "DEFAULT", "freshness_at": "2026-12-02",
            },
        ]
    )

    # 1. Exact Product Match: T1:1 matches C1:10 only; T1:2 is AMBIGUOUS_EXCLUDED
    b_exact, sum_exact, cand_exact = compute_shop_benchmarks(
        df, target_shop_id="T1", matching_mode="Exact Product Match", min_matched_threshold=1, min_coverage_pct=10.0
    )
    assert sum_exact["total_target_products"] == 2
    assert sum_exact["matched_products"] == 1
    assert sum_exact["conclusion_reliable"] is True
    r1 = b_exact.filter(pl.col("product_key") == "shopee_vn:T1:1").row(0, named=True)
    assert r1["comp_seller_count"] == 1
    assert r1["comp_median_price"] == 40800.0
    assert r1["price_index"] == 125.0  # 51000 / 40800 * 100
    assert r1["alert_flag"] == "OVERPRICED_>15%"
    r2 = b_exact.filter(pl.col("product_key") == "shopee_vn:T1:2").row(0, named=True)
    assert r2["match_confidence"] == "REVIEW_REQUIRED"
    assert cand_exact.height == 0

    # Reliability suppression when threshold not met
    _, sum_suppressed, _ = compute_shop_benchmarks(
        df, target_shop_id="T1", matching_mode="Exact Product Match", min_matched_threshold=3, min_coverage_pct=60.0
    )
    assert sum_suppressed["conclusion_reliable"] is False
    assert sum_suppressed["avg_price_index"] is None

    # 2. Normalized Unit Price Comparison: T1:1 matches both C1:10 and C2:20 (same product_type + ml)
    b_unit, _, _ = compute_shop_benchmarks(df, target_shop_id="T1", matching_mode="Normalized Unit Price Comparison")
    ru = b_unit.filter(pl.col("product_key") == "shopee_vn:T1:1").row(0, named=True)
    assert ru["comp_seller_count"] == 2
    assert ru["comp_median_price"] == 10000.0  # median(8000, 12000)

    # 3. Alternative Product Benchmark
    b_alt, _, _ = compute_shop_benchmarks(df, target_shop_id="T1", matching_mode="Alternative Product Benchmark")
    ra = b_alt.filter(pl.col("product_key") == "shopee_vn:T1:1").row(0, named=True)
    assert ra["comp_seller_count"] == 2


def test_canonical_ids_and_url_parser():
    gtin, model = extract_gtin_and_model("Viên nhai NexGard Spectra barcode 8931234567890")
    assert gtin == "8931234567890"
    assert model == "SPECTRA"
    cid = build_canonical_product_id("NexGard", "Chewable Tablet", "SPECTRA", 3.0, "viên", gtin_barcode=None)
    assert cid == "canon:nexgard:chewable_tablet:spectra:3vienx1"
    urls = parse_shopee_product_urls("https://shopee.vn/product/39373808/19556245088\nhttps://shopee.vn/sua-tam-i.39373808.18292913328")
    assert len(urls) == 2


def test_shop_benchmark_profile_persistence(tmp_path: Path):
    db_file = tmp_path / "sb_prof.duckdb"
    with MarketRepository(db_file) as repo:
        repo.save_shop_benchmark_profile(
            "prof_lutpet", "39373808", "39373808", "lutpet", "All Observed Sellers", [], "Exact Product Match"
        )
        profs = repo.list_shop_benchmark_profiles()
        assert len(profs) == 1
        assert profs[0]["target_shop_id"] == "39373808"
        res = resolve_shop_identity(repo, "39373808", allow_live_probe=False)
        assert res["resolved"] is True


def test_relevant_competitors_excludes_unrelated_products():
    from src.intelligence.shop_benchmark import classify_seller_tier, get_relevant_competitors_for_product

    df = pl.DataFrame([
        {
            "product_key": "t:1", "shop_id": "T1", "shop_name": "NexGard Official", "seller_type": "official_or_brand_store",
            "product_name": "Heartgard Plus cho chó 11.5-22.5kg 6 viên", "brand": "Heartgard", "product_type": "Chewable Tablet",
            "category_name": "Pet Health", "target_animal": "Dog", "weight_range": "11.5-22.5kg",
            "comparable_group": "Parasite | Chewable | 6viên | 11.5-22.5kg", "canonical_product_id": "canon:hg:6vien:11_5_22_5",
            "pack_size_value": 6.0, "pack_size_unit": "viên", "unit_price_vnd": 93000.0, "listing_price": 558000.0,
            "relevance_status": "relevant", "listing_category": "MULTI_PACK", "freshness_at": "2026-12-03", "product_link": "",
        },
        {
            "product_key": "c:exact", "shop_id": "C1", "shop_name": "Boss Yêu Pet", "seller_type": "marketplace_seller",
            "product_name": "Heartgard Plus cho chó 11.5-22.5kg 6 viên", "brand": "Heartgard", "product_type": "Chewable Tablet",
            "category_name": "Pet Health", "target_animal": "Dog", "weight_range": "11.5-22.5kg",
            "comparable_group": "Parasite | Chewable | 6viên | 11.5-22.5kg", "canonical_product_id": "canon:hg:6vien:11_5_22_5",
            "pack_size_value": 6.0, "pack_size_unit": "viên", "unit_price_vnd": 83700.0, "listing_price": 502200.0,
            "relevance_status": "relevant", "listing_category": "MULTI_PACK", "freshness_at": "2026-12-03", "product_link": "",
        },
        {
            "product_key": "c:pate", "shop_id": "C2", "shop_name": "Pet Hub", "seller_type": "marketplace_seller",
            "product_name": "Pate MR VET cho mèo 400g", "brand": "MR VET", "product_type": "Cat Food",
            "category_name": "Pet Health", "target_animal": "Cat", "weight_range": None,
            "comparable_group": "Cat Food | 400g", "canonical_product_id": None,
            "pack_size_value": 400.0, "pack_size_unit": "g", "unit_price_vnd": 71.0, "listing_price": 28410.0,
            "relevance_status": "relevant", "listing_category": "COMMERCIAL_SINGLE", "freshness_at": "2026-12-03", "product_link": "",
        },
    ])
    rel = get_relevant_competitors_for_product(df, "t:1", include_category_related=False)
    assert rel.height == 1
    assert rel.item(0, "product_key") == "c:exact"
    assert rel.item(0, "match_tier") == "EXACT_MATCH"
    assert classify_seller_tier("official_or_brand_store", "NexGard Official") == "OFFICIAL"
    assert classify_seller_tier("marketplace_seller", "Boss Yêu Pet") == "UNVERIFIED_RESELLER"


def test_v21_generic_discovery_validation_and_multi_brand(tmp_path: Path):
    from src.config import ResearchConfig
    from src.intelligence.shop_benchmark import discover_shop_products, suggest_generic_keywords

    # 1. Suggest generic keywords without hardcoding any brand
    gk = suggest_generic_keywords(
        product_names=["Sữa tắm trị nấm ngứa cho chó mèo 500ml", "Sữa tắm trị nấm khử mùi 500ml"],
        brand_names=["Dorrikey"],
        category_name="Pet Health",
        limit=3,
    )
    assert len(gk) >= 1
    assert all("dorrikey" not in k.lower() for k in gk)

    db_file = tmp_path / "v21_test.duckdb"
    with MarketRepository(db_file) as repo:
        # 2. Invalid shop rejected cleanly
        inv = discover_shop_products(repo, "!!!")
        assert inv["status"] == "INVALID_SHOP"
        assert inv["shop_resolved"] is False

        # 3. Multi-shop + multi-brand profile persistence
        cfg1 = ResearchConfig(
            config_id="BRAND_A",
            reference_brands=["NexGard"],
            specific_shop_ids=["959222388", "39373808"],
            seed_keywords=["NexGard"],
        )
        cfg2 = ResearchConfig(
            config_id="BRAND_B",
            reference_brands=["Dorrikey"],
            specific_shop_ids=["39373808"],
            seed_keywords=["sữa tắm"],
        )
        repo.upsert_research_config(cfg1)
        repo.upsert_research_config(cfg2)
        profs = {p.config_id: p for p in repo.list_research_configs()}
        assert profs["BRAND_A"].specific_shop_ids == ["959222388", "39373808"]
        assert profs["BRAND_B"].reference_brands == ["Dorrikey"]

        # 4. Valid shop without DB rows reports LIMITED_COVERAGE (not "0 products")
        lim = discover_shop_products(repo, "999999999", keywords=[])
        assert lim["status"] == "LIMITED_COVERAGE"
        assert "Limited Coverage" in lim["coverage_limitation"]
