"""Deterministic Price Intelligence engine (comparable groups, reference gaps, alerts)."""

from __future__ import annotations

import polars as pl


def compute_price_intelligence(
    products_df: pl.DataFrame,
    reference_brand: str | None = None,
) -> pl.DataFrame:
    """
    Compute comparable-group price benchmarks, price positioning, and gap vs reference brand.
    Strictly excludes 'irrelevant', 'uncertain', and non-positive priced listings from benchmarks.
    """
    if products_df.is_empty():
        return products_df

    eligible = products_df.filter(
        (pl.col("listing_price") > 0)
        & (pl.col("relevance_status").fill_null("relevant") == "relevant")
    )
    if eligible.is_empty():
        return products_df

    grp_stats = eligible.group_by("comparable_group").agg(
        [
            pl.len().alias("comp_group_count"),
            pl.col("listing_price").min().alias("comp_min_price"),
            pl.col("listing_price").median().alias("comp_median_price"),
            pl.col("listing_price").max().alias("comp_max_price"),
            pl.col("unit_price_vnd").median().alias("comp_median_unit_price"),
        ]
    )

    out = products_df.join(grp_stats, on="comparable_group", how="left")

    # Positioning vs comparable median
    out = out.with_columns(
        pl.when(pl.col("comp_median_price").is_null() | (pl.col("listing_price") <= 0))
        .then(pl.lit("Unbenchmarked"))
        .when(pl.col("listing_price") < pl.col("comp_median_price") * 0.95)
        .then(pl.lit("Below Median"))
        .when(pl.col("listing_price") > pl.col("comp_median_price") * 1.05)
        .then(pl.lit("Above Median"))
        .otherwise(pl.lit("At Median"))
        .alias("price_positioning"),
        pl.when((pl.col("price_min") > 0) & (pl.col("price_max") > pl.col("price_min")))
        .then(((pl.col("price_max") - pl.col("price_min")) / pl.col("price_min") * 100.0).round(2))
        .otherwise(0.0)
        .alias("price_spread_pct"),
    )

    # Gap vs selected reference brand
    if reference_brand:
        ref_stats = (
            eligible.filter(pl.col("brand").str.to_lowercase() == reference_brand.strip().lower())
            .group_by("comparable_group")
            .agg(pl.col("listing_price").median().alias("ref_brand_median_price"))
        )
        out = out.join(ref_stats, on="comparable_group", how="left").with_columns(
            pl.when(pl.col("ref_brand_median_price").is_not_null() & (pl.col("ref_brand_median_price") > 0))
            .then(((pl.col("listing_price") - pl.col("ref_brand_median_price")) / pl.col("ref_brand_median_price") * 100.0).round(2))
            .otherwise(None)
            .alias("price_gap_vs_ref_pct")
        )
    else:
        out = out.with_columns(
            [
                pl.lit(None, dtype=pl.Float64).alias("ref_brand_median_price"),
                pl.lit(None, dtype=pl.Float64).alias("price_gap_vs_ref_pct"),
            ]
        )

    return out


def detect_price_change_alerts(history_df: pl.DataFrame, threshold_pct: float = 15.0) -> pl.DataFrame:
    """Detect significant historical price increases/decreases from verified price_history."""
    if history_df.is_empty():
        return pl.DataFrame()

    ordered = history_df.filter(pl.col("price") > 0).sort(["product_key", "obs_date"])
    if ordered.is_empty():
        return pl.DataFrame()

    agg = ordered.group_by("product_key").agg(
        [
            pl.col("obs_date").first().alias("first_date"),
            pl.col("obs_date").last().alias("last_date"),
            pl.col("price").first().alias("first_price"),
            pl.col("price").last().alias("last_price"),
            pl.len().alias("obs_count"),
        ]
    ).filter(pl.col("obs_count") >= 2)

    if agg.is_empty():
        return pl.DataFrame()

    return (
        agg.with_columns(
            ((pl.col("last_price") - pl.col("first_price")) / pl.col("first_price") * 100.0).round(2).alias("price_change_pct")
        )
        .with_columns(
            pl.when(pl.col("price_change_pct") >= threshold_pct)
            .then(pl.lit("PRICE_INCREASE_ALERT"))
            .when(pl.col("price_change_pct") <= -threshold_pct)
            .then(pl.lit("PRICE_DROP_ALERT"))
            .otherwise(pl.lit("STABLE"))
            .alias("alert_type")
        )
        .filter(pl.col("alert_type") != "STABLE")
        .sort("price_change_pct", descending=True)
    )
