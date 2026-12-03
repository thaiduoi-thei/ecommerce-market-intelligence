"""Deterministic rule-based commercial insights generator (no paid LLM, no GMV/share)."""

from __future__ import annotations

from typing import Any

import polars as pl

from src.db.repository import MarketRepository
from src.intelligence.price_intel import compute_price_intelligence, detect_price_change_alerts


def generate_commercial_insights(repo: MarketRepository) -> list[dict[str, Any]]:
    """Generate deterministic commercial insights directly from DuckDB state."""
    insights: list[dict[str, Any]] = []

    prod_df = repo.query_df(
        """
        SELECT p.product_key, p.product_name, p.brand, p.segment, p.product_type,
               p.relevance_status, p.pack_size_value, p.pack_size_unit, p.comparable_group,
               p.shop_id, p.first_seen_at,
               s.shop_name, s.seller_type, s.first_seen_at AS seller_first_seen,
               ps.listing_price, ps.price_min, ps.price_max, ps.price_cv, ps.days_tracked, ps.unit_price_vnd
        FROM product_master p
        LEFT JOIN seller_master s ON p.platform = s.platform AND p.shop_id = s.shop_id
        LEFT JOIN (
            SELECT *, ROW_NUMBER() OVER (PARTITION BY product_key ORDER BY captured_at DESC) AS rn
            FROM price_snapshot
        ) ps ON p.product_key = ps.product_key AND ps.rn = 1
        """
    )
    if prod_df.is_empty():
        return [{"title": "No Data", "category": "System", "severity": "INFO", "detail": "Run data collection or seed import first."}]

    n_products = prod_df.height
    n_sellers = prod_df["shop_id"].n_unique()
    rel_cnt = prod_df.filter(pl.col("relevance_status").fill_null("relevant") == "relevant").height
    brand_cov = prod_df.filter(pl.col("brand") != "Unclassified").height / n_products * 100.0
    unit_cov = prod_df.filter(pl.col("unit_price_vnd").is_not_null()).height / n_products * 100.0

    # 1. Data Coverage & Confidence
    insights.append(
        {
            "title": "Data Coverage & Confidence",
            "category": "Coverage",
            "severity": "INFO",
            "detail": (
                f"Tracked {n_products:,} listings across {n_sellers:,} sellers. "
                f"Relevant listings: {rel_cnt:,}/{n_products:,} ({rel_cnt / n_products * 100:.1f}%). "
                f"Brand attribution: {brand_cov:.1f}%; Normalized unit price coverage: {unit_cov:.1f}%."
            ),
        }
    )

    # 2. Comparable Group Price Gaps
    priced = compute_price_intelligence(prod_df)
    multi_groups = priced.filter(pl.col("comp_group_count") >= 2)
    if not multi_groups.is_empty():
        top_gap = (
            multi_groups.select(["comparable_group", "comp_min_price", "comp_median_price", "comp_max_price", "comp_group_count"])
            .unique()
            .with_columns(((pl.col("comp_max_price") - pl.col("comp_min_price")) / pl.col("comp_min_price") * 100.0).alias("gap_pct"))
            .sort("comp_group_count", descending=True)
            .head(1)
        )
        if not top_gap.is_empty():
            g = top_gap.row(0, named=True)
            insights.append(
                {
                    "title": "Comparable Group Price Dispersion",
                    "category": "Pricing",
                    "severity": "INFO",
                    "detail": (
                        f"Largest comparable group '{g['comparable_group']}' ({g['comp_group_count']} relevant listings) "
                        f"ranges from {g['comp_min_price']:,.0f} to {g['comp_max_price']:,.0f} VND "
                        f"(median {g['comp_median_price']:,.0f} VND, spread +{g['gap_pct']:.0f}%)."
                    ),
                }
            )

    # 3. Competitor Price Increases & Decreases (from verified price_history)
    hist_raw = repo.query_df(
        "SELECT product_key, obs_date, price, original_price, discount_percent, flash_sale FROM price_history"
    )
    if not hist_raw.is_empty():
        alerts = detect_price_change_alerts(hist_raw, threshold_pct=15.0)
        inc_cnt = alerts.filter(pl.col("alert_type") == "PRICE_INCREASE_ALERT").height if not alerts.is_empty() else 0
        dec_cnt = alerts.filter(pl.col("alert_type") == "PRICE_DROP_ALERT").height if not alerts.is_empty() else 0
        flash_obs = hist_raw.filter(pl.col("flash_sale") == True).height
        avg_disc = hist_raw.filter(pl.col("discount_percent") > 0)["discount_percent"].mean()
        insights.append(
            {
                "title": "Competitor Price Changes & Promotions",
                "category": "Promotions & Alerts",
                "severity": "ACTION" if (inc_cnt + dec_cnt) > 0 else "INFO",
                "detail": (
                    f"Verified history ({hist_raw.height:,} obs): {inc_cnt} price increase alerts (>=+15%), "
                    f"{dec_cnt} price drop alerts (<=-15%), {flash_obs} Flash Sale points, "
                    f"avg non-zero discount {float(avg_disc or 0):.1f}%."
                ),
            }
        )

    # 4. Seller Price Dispersion
    volatile = prod_df.filter(pl.col("price_cv") >= 0.25)
    if volatile.height > 0:
        insights.append(
            {
                "title": "Seller Price Dispersion",
                "category": "Competition",
                "severity": "WARNING",
                "detail": (
                    f"{volatile.height:,} listings ({volatile.height / n_products * 100:.1f}%) exhibit price CV >= 0.25, "
                    "signaling active promotional cycling or dynamic seller repricing."
                ),
            }
        )

    # 5. New Listings & New Sellers (latest run vs prior)
    run_df = repo.query_df(
        "SELECT run_id, mode, items_discovered, started_at FROM run_log ORDER BY started_at DESC LIMIT 2"
    )
    if not run_df.is_empty():
        latest = run_df.row(0, named=True)
        insights.append(
            {
                "title": "Latest Collection & Discovery Activity",
                "category": "Discovery",
                "severity": "INFO",
                "detail": (
                    f"Latest run {latest['run_id']} ({latest['mode']}) discovered {latest['items_discovered']:,} listings "
                    f"at {latest['started_at']}."
                ),
            }
        )

    return insights
