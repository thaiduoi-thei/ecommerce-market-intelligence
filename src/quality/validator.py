"""Deterministic data quality checks and exception queue builder."""

from __future__ import annotations

from datetime import datetime, date
from typing import Any

import polars as pl

from src.config import ResearchConfig


def _ex_id(run_id: str, rule_code: str, product_key: str, extra: str = "") -> str:
    return f"{run_id}:{rule_code}:{product_key}:{extra}".rstrip(":")


def run_quality_checks(
    listings_df: pl.DataFrame,
    history_df: pl.DataFrame,
    history_meta_df: pl.DataFrame,
    config: ResearchConfig,
    run_id: str,
    reference_date: date | None = None,
) -> tuple[pl.DataFrame, pl.DataFrame, dict[str, int]]:
    """
    Validate listings and price history without silently discarding or fabricating data.
    Returns (deduped_listings_df, exceptions_df, summary_counts).
    """
    ref_date = reference_date or date.today()
    exceptions: list[dict[str, Any]] = []

    if listings_df.is_empty():
        empty_ex = pl.DataFrame(
            schema={
                "exception_id": pl.Utf8,
                "run_id": pl.Utf8,
                "product_key": pl.Utf8,
                "platform": pl.Utf8,
                "shop_id": pl.Utf8,
                "item_id": pl.Utf8,
                "rule_code": pl.Utf8,
                "severity": pl.Utf8,
                "field_name": pl.Utf8,
                "observed_value": pl.Utf8,
                "message": pl.Utf8,
                "status": pl.Utf8,
            }
        )
        return listings_df, empty_ex, {"total_exceptions": 0}

    df = listings_df.with_columns(
        (pl.col("platform") + ":" + pl.col("shop_id") + ":" + pl.col("item_id")).alias("product_key")
    )

    # 1. Deduplication check
    dup_mask = df.select(["platform", "shop_id", "item_id", "variant_id"]).is_duplicated()
    dup_rows = df.filter(dup_mask)
    for r in dup_rows.iter_rows(named=True):
        exceptions.append(
            {
                "exception_id": _ex_id(run_id, "DUPLICATE_LISTING", r["product_key"], r["variant_id"]),
                "run_id": run_id,
                "product_key": r["product_key"],
                "platform": r["platform"],
                "shop_id": r["shop_id"],
                "item_id": r["item_id"],
                "rule_code": "DUPLICATE_LISTING",
                "severity": "MEDIUM",
                "field_name": "product_key",
                "observed_value": r["product_key"],
                "message": "Duplicate listing encountered in batch; deterministic latest kept.",
                "status": "OPEN",
            }
        )
    deduped_df = df.unique(subset=["platform", "shop_id", "item_id", "variant_id"], keep="last")

    # 2. Product identity check
    bad_id = deduped_df.filter(
        (pl.col("shop_id").str.len_chars() == 0)
        | (pl.col("item_id").str.len_chars() == 0)
        | (pl.col("product_name").str.len_chars() == 0)
    )
    for r in bad_id.iter_rows(named=True):
        exceptions.append(
            {
                "exception_id": _ex_id(run_id, "MISSING_IDENTITY", r["product_key"]),
                "run_id": run_id,
                "product_key": r["product_key"],
                "platform": r["platform"],
                "shop_id": r["shop_id"],
                "item_id": r["item_id"],
                "rule_code": "MISSING_IDENTITY",
                "severity": "HIGH",
                "field_name": "shop_id/item_id/product_name",
                "observed_value": r["product_name"],
                "message": "Missing required product identity field.",
                "status": "OPEN",
            }
        )

    # 3. Category relevance check
    if config.category_id:
        cat_mismatch = deduped_df.filter(pl.col("cat_id") != str(config.category_id))
        for r in cat_mismatch.iter_rows(named=True):
            exceptions.append(
                {
                    "exception_id": _ex_id(run_id, "CATEGORY_MISMATCH", r["product_key"]),
                    "run_id": run_id,
                    "product_key": r["product_key"],
                    "platform": r["platform"],
                    "shop_id": r["shop_id"],
                    "item_id": r["item_id"],
                    "rule_code": "CATEGORY_MISMATCH",
                    "severity": "MEDIUM",
                    "field_name": "cat_id",
                    "observed_value": str(r["cat_id"]),
                    "message": f"Category {r['cat_id']} does not match target {config.category_id}.",
                    "status": "OPEN",
                }
            )

    # 4. Price anomalies
    price_anom = deduped_df.filter(
        (pl.col("listing_price") <= 0)
        | (pl.col("price_min") > pl.col("price_max"))
        | (pl.col("price_cv") >= 0.8)
    )
    for r in price_anom.iter_rows(named=True):
        if r["listing_price"] <= 0:
            code, msg = "NON_POSITIVE_PRICE", f"Listing price is {r['listing_price']}"
        elif r["price_min"] > r["price_max"]:
            code, msg = "MIN_GT_MAX_PRICE", f"price_min ({r['price_min']}) > price_max ({r['price_max']})"
        else:
            code, msg = "HIGH_PRICE_VOLATILITY", f"Price CV is {r['price_cv']:.3f} (>= 0.80)"
        exceptions.append(
            {
                "exception_id": _ex_id(run_id, code, r["product_key"]),
                "run_id": run_id,
                "product_key": r["product_key"],
                "platform": r["platform"],
                "shop_id": r["shop_id"],
                "item_id": r["item_id"],
                "rule_code": code,
                "severity": "HIGH" if code != "HIGH_PRICE_VOLATILITY" else "MEDIUM",
                "field_name": "listing_price",
                "observed_value": str(r["listing_price"]),
                "message": msg,
                "status": "OPEN",
            }
        )

    # 5. Data freshness (days_tracked <= 1)
    stale_df = deduped_df.filter(pl.col("days_tracked") <= 0)
    for r in stale_df.iter_rows(named=True):
        exceptions.append(
            {
                "exception_id": _ex_id(run_id, "ZERO_DAYS_TRACKED", r["product_key"]),
                "run_id": run_id,
                "product_key": r["product_key"],
                "platform": r["platform"],
                "shop_id": r["shop_id"],
                "item_id": r["item_id"],
                "rule_code": "ZERO_DAYS_TRACKED",
                "severity": "LOW",
                "field_name": "days_tracked",
                "observed_value": str(r["days_tracked"]),
                "message": "Listing has 0 days tracked; freshness/stability unverified.",
                "status": "OPEN",
            }
        )

    # 6. Discount inconsistencies in history_df
    if not history_df.is_empty():
        bad_disc = history_df.filter(
            (pl.col("original_price").is_not_null())
            & (pl.col("price").is_not_null())
            & (
                (pl.col("original_price") < pl.col("price"))
                | ((pl.col("discount_percent") > 0) & (pl.col("price") >= pl.col("original_price")))
            )
        )
        for r in bad_disc.iter_rows(named=True):
            pk = f"{r['platform']}:{r['shop_id']}:{r['item_id']}"
            exceptions.append(
                {
                    "exception_id": _ex_id(run_id, "DISCOUNT_INCONSISTENCY", pk, str(r["obs_date"])),
                    "run_id": run_id,
                    "product_key": pk,
                    "platform": r["platform"],
                    "shop_id": r["shop_id"],
                    "item_id": r["item_id"],
                    "rule_code": "DISCOUNT_INCONSISTENCY",
                    "severity": "MEDIUM",
                    "field_name": "discount_percent",
                    "observed_value": f"price={r['price']}, orig={r['original_price']}, disc={r['discount_percent']}",
                    "message": f"Discount inconsistency on {r['obs_date']}.",
                    "status": "OPEN",
                }
            )

    # 7. Missing history & stale lastPriceUpdate in history_meta_df
    if not history_meta_df.is_empty():
        for r in history_meta_df.iter_rows(named=True):
            pk = f"{r['platform']}:{r['shop_id']}:{r['item_id']}"
            if r["history_status"] != "success" or (r["points_count"] or 0) == 0:
                exceptions.append(
                    {
                        "exception_id": _ex_id(run_id, "MISSING_PRICE_HISTORY", pk),
                        "run_id": run_id,
                        "product_key": pk,
                        "platform": r["platform"],
                        "shop_id": r["shop_id"],
                        "item_id": r["item_id"],
                        "rule_code": "MISSING_PRICE_HISTORY",
                        "severity": "LOW",
                        "field_name": "price_history",
                        "observed_value": str(r.get("history_reason") or r["history_status"]),
                        "message": f"No price history points returned ({r.get('history_reason') or r['history_status']}).",
                        "status": "OPEN",
                    }
                )
            lpu = r.get("last_price_update")
            if lpu:
                try:
                    dt = datetime.strptime(str(lpu)[:10], "%Y-%m-%d").date()
                    age_days = (ref_date - dt).days
                    if age_days > 30:
                        exceptions.append(
                            {
                                "exception_id": _ex_id(run_id, "STALE_PRICE_UPDATE", pk),
                                "run_id": run_id,
                                "product_key": pk,
                                "platform": r["platform"],
                                "shop_id": r["shop_id"],
                                "item_id": r["item_id"],
                                "rule_code": "STALE_PRICE_UPDATE",
                                "severity": "LOW",
                                "field_name": "lastPriceUpdate",
                                "observed_value": str(lpu),
                                "message": f"Last price update was {age_days} days ago ({lpu}).",
                                "status": "OPEN",
                            }
                        )
                except ValueError:
                    pass

    ex_df = (
        pl.DataFrame(exceptions)
        if exceptions
        else pl.DataFrame(
            schema={
                "exception_id": pl.Utf8,
                "run_id": pl.Utf8,
                "product_key": pl.Utf8,
                "platform": pl.Utf8,
                "shop_id": pl.Utf8,
                "item_id": pl.Utf8,
                "rule_code": pl.Utf8,
                "severity": pl.Utf8,
                "field_name": pl.Utf8,
                "observed_value": pl.Utf8,
                "message": pl.Utf8,
                "status": pl.Utf8,
            }
        )
    )

    summary = {"total_exceptions": ex_df.height}
    if not ex_df.is_empty():
        for row in ex_df.group_by("rule_code").len().iter_rows(named=True):
            summary[row["rule_code"]] = row["len"]

    return deduped_df, ex_df, summary
