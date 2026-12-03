"""Centralized analytics queries for all 11 dashboard modules (no UI dependencies)."""

from __future__ import annotations

import polars as pl

from src.db.repository import MarketRepository
from src.intelligence.price_intel import compute_price_intelligence, detect_price_change_alerts


def get_sidebar_metrics(repo: MarketRepository) -> dict[str, int]:
    counts = repo.get_table_counts()
    open_ex = repo.query_df("SELECT COUNT(*) FROM exception_queue WHERE status = 'OPEN'").item(0, 0)
    return {
        "products": counts["product_master"],
        "sellers": counts["seller_master"],
        "history_points": counts["price_history"],
        "open_exceptions": int(open_ex),
    }


def get_master_products(repo: MarketRepository, category_filter: str | None = None) -> pl.DataFrame:
    sql = """
        SELECT p.product_key, p.platform, p.shop_id, p.item_id, p.cat_id, p.category_name,
               p.subcategory, p.relevance_status, p.relevance_reason,
               p.product_name, p.product_link, p.image_url, p.rating,
               p.brand, p.brand_source, p.product_family, p.segment, p.product_type,
               p.target_animal, p.weight_range, p.strength_dosage,
               p.pack_size_value, p.pack_size_unit, p.pack_count, p.comparable_group,
               p.canonical_product_id, p.gtin_barcode, p.model_code,
               p.listing_category, p.active_ingredient,
               p.attribute_provenance_json, p.is_manual_locked,
               v.variant_id,
               s.shop_name, s.seller_type,
               ps.listing_price, ps.original_price, ps.price_min, ps.price_max,
               ps.price_cv, ps.days_tracked, ps.unit_price_vnd, ps.data_source, ps.freshness_at
        FROM product_master p
        LEFT JOIN seller_master s ON p.platform = s.platform AND p.shop_id = s.shop_id
        LEFT JOIN variant_master v ON p.product_key = v.product_key
        LEFT JOIN (
            SELECT *, ROW_NUMBER() OVER (PARTITION BY product_key ORDER BY captured_at DESC) AS rn
            FROM price_snapshot
        ) ps ON p.product_key = ps.product_key AND ps.rn = 1
    """
    params = []
    if category_filter and category_filter != "All":
        sql += " WHERE COALESCE(NULLIF(p.category_name, ''), p.cat_id) = ?"
        params.append(category_filter)
    return repo.query_df(sql, params)


def get_available_categories(repo: MarketRepository) -> list[str]:
    df = repo.query_df(
        "SELECT DISTINCT COALESCE(NULLIF(category_name, ''), cat_id) AS cat FROM product_master WHERE COALESCE(NULLIF(category_name, ''), cat_id) IS NOT NULL ORDER BY cat"
    )
    return ["All"] + [str(x) for x in df["cat"].to_list() if x]


def get_segment_summary(df: pl.DataFrame) -> pl.DataFrame:
    if df.is_empty():
        return pl.DataFrame()
    return (
        df.group_by("segment")
        .agg(
            pl.len().alias("listings"),
            pl.col("listing_price").median().alias("median_price"),
        )
        .sort("listings", descending=True)
    )


def get_brand_landscape(df: pl.DataFrame) -> pl.DataFrame:
    if df.is_empty():
        return pl.DataFrame()
    return (
        df.group_by("brand")
        .agg(
            pl.len().alias("listings"),
            pl.col("shop_id").n_unique().alias("sellers"),
            pl.col("listing_price").min().alias("min_price"),
            pl.col("listing_price").median().alias("median_price"),
            pl.col("listing_price").max().alias("max_price"),
            pl.col("price_cv").mean().alias("avg_cv"),
        )
        .sort("listings", descending=True)
    )


def get_seller_comparison(df: pl.DataFrame) -> pl.DataFrame:
    if df.is_empty():
        return pl.DataFrame()
    return (
        df.group_by(["shop_id", "shop_name", "seller_type"])
        .agg(
            pl.len().alias("listings"),
            pl.col("brand").n_unique().alias("brands_carried"),
            pl.col("listing_price").min().alias("min_price"),
            pl.col("listing_price").median().alias("median_price"),
            pl.col("listing_price").max().alias("max_price"),
            pl.col("price_cv").mean().alias("avg_cv"),
        )
        .sort("listings", descending=True)
    )


def get_tracked_history_products(repo: MarketRepository) -> pl.DataFrame:
    return repo.query_df(
        """
        SELECT DISTINCT ph.product_key, pm.product_name, COUNT(*) AS pts
        FROM price_history ph
        JOIN product_master pm ON ph.product_key = pm.product_key
        GROUP BY ph.product_key, pm.product_name
        ORDER BY pts DESC
        """
    )


def get_product_price_history(repo: MarketRepository, product_key: str) -> pl.DataFrame:
    return repo.query_df(
        """
        SELECT obs_date, price, original_price, discount_percent, flash_sale, stock_available, changed, recorded_time, data_source
        FROM price_history
        WHERE product_key = ?
        ORDER BY obs_date
        """,
        [product_key],
    )


def get_promotion_records(repo: MarketRepository, limit: int = 500) -> pl.DataFrame:
    return repo.query_df(
        """
        SELECT pr.obs_date, pm.product_name, pr.original_price, pr.listing_price,
               pr.discount_pct, pr.flash_sale_verified, pr.voucher_signal,
               pr.combo_signal, pr.gift_signal, pr.purchase_conditions,
               pr.manual_voucher_input, pr.manual_purchase_conditions,
               pr.checkout_price_verified, pr.verified_fields_json,
               pr.inferred_fields_json, pr.manual_fields_json, pr.unavailable_fields_json, pr.data_source
        FROM promotion_history pr
        JOIN product_master pm ON pr.product_key = pm.product_key
        ORDER BY pr.obs_date DESC
        LIMIT ?
        """,
        [limit],
    )


def get_exceptions(repo: MarketRepository, limit: int = 500) -> pl.DataFrame:
    return repo.query_df(
        """
        SELECT exception_id, run_id, product_key, rule_code, severity, field_name,
               observed_value, message, status, resolution_note, created_at
        FROM exception_queue
        ORDER BY CASE severity WHEN 'HIGH' THEN 1 WHEN 'MEDIUM' THEN 2 ELSE 3 END, created_at DESC
        LIMIT ?
        """,
        [limit],
    )


def get_run_history(repo: MarketRepository, limit: int = 20) -> pl.DataFrame:
    return repo.query_df(
        """
        SELECT run_id, config_id, platform, mode, status, started_at, finished_at,
               items_discovered, items_upserted, history_points_upserted, exceptions_logged, notes
        FROM run_log
        ORDER BY started_at DESC
        LIMIT ?
        """,
        [limit],
    )


def get_integrity_reconciliation(repo: MarketRepository) -> dict[str, int]:
    """Reconcile product_master listings vs price_snapshot total & unique product_keys."""
    pm_cnt = int(repo.query_df("SELECT COUNT(*) FROM product_master").item(0, 0))
    ps_total = int(repo.query_df("SELECT COUNT(*) FROM price_snapshot").item(0, 0))
    ps_uniq = int(repo.query_df("SELECT COUNT(DISTINCT product_key) FROM price_snapshot").item(0, 0))
    ph_cnt = int(repo.query_df("SELECT COUNT(*) FROM price_history").item(0, 0))
    return {
        "product_master_count": pm_cnt,
        "price_snapshot_total_rows": ps_total,
        "price_snapshot_unique_products": ps_uniq,
        "price_history_observations": ph_cnt,
    }


def get_price_intelligence_view(df: pl.DataFrame, reference_brand: str | None = None) -> pl.DataFrame:
    return compute_price_intelligence(df, reference_brand=reference_brand)


def get_price_alerts(repo: MarketRepository, threshold_pct: float = 15.0) -> pl.DataFrame:
    hist = repo.query_df("SELECT product_key, obs_date, price FROM price_history")
    return detect_price_change_alerts(hist, threshold_pct=threshold_pct)


def get_official_categories_by_parent(repo: MarketRepository, level: int, parent_id: str | None = None) -> pl.DataFrame:
    if level == 1 or not parent_id:
        return repo.query_df(
            "SELECT category_id, category_name, level, parent_id, is_leaf, path_names FROM official_category_master WHERE level = ? AND COALESCE(is_active, TRUE) = TRUE ORDER BY category_name",
            [level],
        )
    return repo.query_df(
        "SELECT category_id, category_name, level, parent_id, is_leaf, path_names FROM official_category_master WHERE level = ? AND parent_id = ? AND COALESCE(is_active, TRUE) = TRUE ORDER BY category_name",
        [level, parent_id],
    )


def get_taxonomy_sync_log(repo: MarketRepository, limit: int = 10) -> pl.DataFrame:
    return repo.query_df(
        "SELECT sync_id, taxonomy_version, source, total_nodes, new_count, renamed_count, moved_count, inactivated_count, synced_at FROM taxonomy_sync_log ORDER BY synced_at DESC LIMIT ?",
        [limit],
    )


def get_l1_reconciliation(repo: MarketRepository) -> pl.DataFrame:
    return repo.query_df(
        """
        SELECT o.category_id, o.category_name,
               COALESCE(cr.reconciliation_status, 'NOT_YET_OBSERVED') AS reconciliation_status,
               COALESCE(cr.product_evidence_count, 0) AS product_evidence_count,
               cr.sample_product_name
        FROM official_category_master o
        LEFT JOIN category_reconciliation cr ON o.category_id = cr.official_category_id
        WHERE o.level = 1
        ORDER BY o.category_id
        """
    )


def get_intraday_timeline(repo: MarketRepository, product_id: str | None = None, limit: int = 300) -> pl.DataFrame:
    if product_id:
        return repo.query_df(
            "SELECT * FROM intraday_price_observation WHERE product_id = ? ORDER BY observed_at DESC LIMIT ?",
            [product_id, limit],
        )
    return repo.query_df(
        "SELECT * FROM intraday_price_observation ORDER BY observed_at DESC LIMIT ?",
        [limit],
    )


def get_freshness_summary(repo: MarketRepository) -> pl.DataFrame:
    return repo.query_df(
        "SELECT freshness_status, data_source, COUNT(*) AS observations FROM intraday_price_observation GROUP BY freshness_status, data_source ORDER BY observations DESC"
    )


def get_bau_vs_campaign_summary(repo: MarketRepository) -> pl.DataFrame:
    return repo.query_df(
        """
        SELECT product_id,
               AVG(CASE WHEN campaign_id IS NULL THEN listing_price END) AS bau_avg_price,
               AVG(CASE WHEN campaign_id IS NOT NULL THEN listing_price END) AS campaign_avg_price,
               MIN(listing_price) AS lowest_observed_price,
               MAX(listing_price) AS highest_observed_price,
               COUNT(*) AS total_observations
        FROM intraday_price_observation
        WHERE listing_price > 0
        GROUP BY product_id
        ORDER BY total_observations DESC
        LIMIT 200
        """
    )


def get_campaign_calendar(repo: MarketRepository) -> pl.DataFrame:
    return repo.query_df("SELECT * FROM campaign_calendar ORDER BY start_at DESC")


def get_schedule_job_states(repo: MarketRepository) -> pl.DataFrame:
    return repo.query_df("SELECT * FROM schedule_job_state ORDER BY updated_at DESC")


def get_observed_category_directory(repo: MarketRepository) -> pl.DataFrame:
    """Supplementary fallback: distinct categories observed in collected product_master."""
    return repo.query_df(
        """
        SELECT p.cat_id, COALESCE(NULLIF(p.category_name, ''), cr.official_category_name, p.cat_id) AS category_name,
               COUNT(*) AS listings_count,
               COALESCE(cr.reconciliation_status, 'UNRECONCILED') AS reconciliation_status
        FROM product_master p
        LEFT JOIN category_reconciliation cr ON p.cat_id = cr.addlivetag_cat_id
        WHERE p.cat_id IS NOT NULL AND p.cat_id != ''
        GROUP BY p.cat_id, COALESCE(NULLIF(p.category_name, ''), cr.official_category_name, p.cat_id), COALESCE(cr.reconciliation_status, 'UNRECONCILED')
        ORDER BY listings_count DESC
        """
    )
