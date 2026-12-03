"""Deterministic loader and schema validator for real seed files."""

from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path
from typing import Any

import pandera.polars as pa
import polars as pl

from src.collectors.base import CollectorResult, PlatformCollector
from src.config import ResearchConfig, SEED_CSV_PATH, SEED_HISTORY_PATH


SEED_CSV_SCHEMA = pa.DataFrameSchema(
    {
        "itemId": pa.Column(int, nullable=False, coerce=True),
        "shopId": pa.Column(int, nullable=False, coerce=True),
        "productName": pa.Column(str, nullable=False),
        "shopName": pa.Column(str, nullable=False),
        "catId": pa.Column(int, nullable=False, coerce=True),
        "price": pa.Column(float, pa.Check.ge(0), nullable=False, coerce=True),
        "priceMin": pa.Column(float, pa.Check.ge(0), nullable=False, coerce=True),
        "priceMax": pa.Column(float, pa.Check.ge(0), nullable=False, coerce=True),
        "priceCv": pa.Column(float, nullable=False, coerce=True),
        "daysTracked": pa.Column(int, pa.Check.ge(0), nullable=False, coerce=True),
        "productLink": pa.Column(str, nullable=False),
        "imageUrl": pa.Column(str, nullable=False),
    },
    strict=False,
)


def _apply_research_filters(df: pl.DataFrame, config: ResearchConfig) -> pl.DataFrame:
    """Filter listings according to ResearchConfig without hardcoding any category or brand."""
    out = df
    if config.category_id:
        out = out.filter(pl.col("catId").cast(pl.Utf8) == str(config.category_id).strip())
    if config.seed_keywords:
        pattern = "|".join(kw.lower() for kw in config.seed_keywords if kw)
        if pattern:
            out = out.filter(pl.col("productName").str.to_lowercase().str.contains(pattern))
    if config.excluded_keywords:
        excl_pattern = "|".join(kw.lower() for kw in config.excluded_keywords if kw)
        if excl_pattern:
            out = out.filter(~pl.col("productName").str.to_lowercase().str.contains(excl_pattern))
    if config.seller_scope == "specific_shops" and config.specific_shop_ids:
        shop_set = {str(s).strip() for s in config.specific_shop_ids}
        out = out.filter(pl.col("shopId").cast(pl.Utf8).is_in(list(shop_set)))
    if config.price_min is not None:
        out = out.filter(pl.col("price") >= float(config.price_min))
    if config.price_max is not None:
        out = out.filter(pl.col("price") <= float(config.price_max))
    if config.max_items and out.height > config.max_items:
        out = out.head(config.max_items)
    return out


class SeedCollector(PlatformCollector):
    """Loads real Shopee seed CSV and Price History JSON into standardized DataFrames."""

    platform = "shopee_vn"

    def __init__(
        self,
        csv_path: Path | str = SEED_CSV_PATH,
        history_path: Path | str = SEED_HISTORY_PATH,
    ) -> None:
        self.csv_path = Path(csv_path)
        self.history_path = Path(history_path)

    def validate_capabilities(self) -> dict[str, bool]:
        return {
            "market_search_seed": self.csv_path.exists(),
            "price_history_seed": self.history_path.exists(),
            "product_detail_variants": False,  # Requires live API validation
            "live_api": False,
        }

    def get_auth_status(self) -> dict[str, Any]:
        return {"platform": self.platform, "authenticated": True, "reason": "Local real seed files"}

    def collect(
        self,
        config: ResearchConfig,
        run_id: str,
        existing_keys: set[str] | None = None,
    ) -> CollectorResult:
        if not self.csv_path.exists():
            raise FileNotFoundError(f"Seed CSV not found: {self.csv_path}")

        raw_df = pl.read_csv(self.csv_path)
        validated_df = SEED_CSV_SCHEMA.validate(raw_df)
        filtered_df = _apply_research_filters(validated_df, config)

        listings_df = filtered_df.select(
            [
                pl.lit(self.platform).alias("platform"),
                pl.col("shopId").cast(pl.Utf8).alias("shop_id"),
                pl.col("itemId").cast(pl.Utf8).alias("item_id"),
                pl.lit("DEFAULT").alias("variant_id"),
                pl.col("productName").alias("product_name"),
                pl.col("shopName").alias("shop_name"),
                pl.col("catId").cast(pl.Utf8).alias("cat_id"),
                pl.lit(config.category_name or "").alias("category_name"),
                pl.col("price").cast(pl.Float64).alias("listing_price"),
                pl.lit(None, dtype=pl.Float64).alias("original_price"),
                pl.col("priceMin").cast(pl.Float64).alias("price_min"),
                pl.col("priceMax").cast(pl.Float64).alias("price_max"),
                pl.col("priceCv").cast(pl.Float64).alias("price_cv"),
                pl.col("daysTracked").cast(pl.Int64).alias("days_tracked"),
                pl.col("productLink").alias("product_link"),
                pl.col("imageUrl").alias("image_url"),
                pl.lit(None, dtype=pl.Float64).alias("rating"),
                pl.lit("seed_csv").alias("data_source"),
                pl.lit(datetime.now().isoformat(timespec="seconds")).alias("freshness_at"),
            ]
        )

        history_rows: list[dict[str, Any]] = []
        meta_rows: list[dict[str, Any]] = []
        rating_map: dict[str, float] = {}

        if self.history_path.exists():
            with open(self.history_path, "r", encoding="utf-8-sig") as f:
                payload = json.load(f)

            for item in payload.get("items", []):
                item_id = str(item.get("itemId", ""))
                prod = item.get("product") or {}
                shop_id = str(prod.get("shopId", ""))
                status = item.get("status", "unknown")
                reason = item.get("reason", "")
                price_block = item.get("price") or {}
                all_time = price_block.get("allTime") or {}
                points = price_block.get("points") or []

                if prod.get("rating") is not None:
                    try:
                        rating_map[f"{shop_id}:{item_id}"] = float(prod["rating"])
                    except (TypeError, ValueError):
                        pass

                meta_rows.append(
                    {
                        "platform": self.platform,
                        "shop_id": shop_id,
                        "item_id": item_id,
                        "history_status": status,
                        "history_reason": reason,
                        "points_count": len(points),
                        "last_price_update": all_time.get("lastPriceUpdate"),
                        "current_price_alltime": all_time.get("currentPrice"),
                    }
                )

                for pt in points:
                    history_rows.append(
                        {
                            "platform": self.platform,
                            "shop_id": shop_id,
                            "item_id": item_id,
                            "variant_id": "DEFAULT",
                            "obs_date": pt.get("date"),
                            "price": float(pt["price"]) if pt.get("price") is not None else None,
                            "original_price": float(pt["originalPrice"]) if pt.get("originalPrice") is not None else None,
                            "discount_percent": float(pt["discountPercent"]) if pt.get("discountPercent") is not None else None,
                            "currency": pt.get("currency", "VND"),
                            "flash_sale": bool(pt.get("flashSale", False)),
                            "stock_available": int(pt.get("stockAvailable", 0)) if pt.get("stockAvailable") is not None else None,
                            "changed": bool(pt.get("changed", False)),
                            "recorded_time": pt.get("recordedTime"),
                            "data_source": "seed_json",
                        }
                    )

        # Enrich ratings from history JSON where available
        if rating_map:
            listings_df = listings_df.with_columns(
                pl.struct(["shop_id", "item_id"])
                .map_elements(
                    lambda s: rating_map.get(f"{s['shop_id']}:{s['item_id']}"),
                    return_dtype=pl.Float64,
                )
                .alias("rating")
            )

        history_df = (
            pl.DataFrame(history_rows)
            if history_rows
            else pl.DataFrame(
                schema={
                    "platform": pl.Utf8,
                    "shop_id": pl.Utf8,
                    "item_id": pl.Utf8,
                    "variant_id": pl.Utf8,
                    "obs_date": pl.Utf8,
                    "price": pl.Float64,
                    "original_price": pl.Float64,
                    "discount_percent": pl.Float64,
                    "currency": pl.Utf8,
                    "flash_sale": pl.Boolean,
                    "stock_available": pl.Int64,
                    "changed": pl.Boolean,
                    "recorded_time": pl.Utf8,
                    "data_source": pl.Utf8,
                }
            )
        )
        history_meta_df = (
            pl.DataFrame(meta_rows)
            if meta_rows
            else pl.DataFrame(
                schema={
                    "platform": pl.Utf8,
                    "shop_id": pl.Utf8,
                    "item_id": pl.Utf8,
                    "history_status": pl.Utf8,
                    "history_reason": pl.Utf8,
                    "points_count": pl.Int64,
                    "last_price_update": pl.Utf8,
                    "current_price_alltime": pl.Float64,
                }
            )
        )

        return CollectorResult(
            platform=self.platform,
            run_id=run_id,
            mode="seed",
            listings_df=listings_df,
            history_df=history_df,
            history_meta_df=history_meta_df,
            capabilities=self.validate_capabilities(),
            raw_files=[str(self.csv_path), str(self.history_path)],
            notes=[
                f"Loaded {listings_df.height} listings from {self.csv_path.name}",
                f"Loaded {history_df.height} price history observations across {history_meta_df.height} tracked items",
            ],
        )
