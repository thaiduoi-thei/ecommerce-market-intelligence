"""Promotion Intelligence: strictly separates verified, inferred, and unavailable signals."""

from __future__ import annotations

import json
import re
from datetime import date
from typing import Any

import polars as pl

_COMBO_RE = re.compile(r"(?i)\b(combo|set\s*\d+|lốc\s*\d+|mua\s*\d+\s*tặng\s*\d+|bộ\s*\d+)\b")
_GIFT_RE = re.compile(r"(?i)\b(tặng\s+kèm|quà\s+tặng|free\s+gift|tặng\s+\d+|kèm\s+quà)\b")
_VOUCHER_RE = re.compile(r"(?i)\b(voucher|mã\s+giảm|giảm\s+\d+[k%])\b")
_COND_RE = re.compile(r"(?i)\b(đơn\s+từ|tối\s+thiểu|khi\s+mua|freeship\s+xtra|chỉ\s+từ)\b")


def _infer_title_signals(product_name: str) -> dict[str, str | None]:
    combo = _COMBO_RE.search(product_name)
    gift = _GIFT_RE.search(product_name)
    voucher = _VOUCHER_RE.search(product_name)
    cond = _COND_RE.search(product_name)
    return {
        "combo_signal": combo.group(0) if combo else None,
        "gift_signal": gift.group(0) if gift else None,
        "voucher_signal": voucher.group(0) if voucher else None,
        "purchase_conditions": cond.group(0) if cond else None,
    }


def build_promotion_records(
    listings_df: pl.DataFrame,
    history_df: pl.DataFrame,
) -> pl.DataFrame:
    """
    Build promotion_history records separating:
    - verified_fields (from API price/originalPrice/discountPercent/flashSale)
    - inferred_fields (title-based combo/gift/voucher/condition signals)
    - unavailable_fields (checkout_price, platform_voucher_stack, etc.)
    """
    rows: list[dict[str, Any]] = []
    name_lookup: dict[str, str] = {}
    if not listings_df.is_empty():
        for r in listings_df.select(["product_key", "product_name"]).iter_rows(named=True):
            name_lookup[r["product_key"]] = str(r["product_name"])

    # 1. Verified historical promotion observations
    seen_variant_dates: set[str] = set()
    if not history_df.is_empty():
        for r in history_df.iter_rows(named=True):
            pk = f"{r['platform']}:{r['shop_id']}:{r['item_id']}"
            vk = f"{pk}:{r.get('variant_id') or 'DEFAULT'}"
            obs_date = str(r["obs_date"])
            promo_key = f"{vk}:{obs_date}"
            seen_variant_dates.add(promo_key)

            pname = name_lookup.get(pk, "")
            inferred = _infer_title_signals(pname)

            verified = ["listing_price"]
            unavailable = ["verified_checkout_price", "seller_voucher_amount", "platform_voucher_amount"]
            if r.get("original_price") is not None:
                verified.append("original_price")
            else:
                unavailable.append("original_price")
            if r.get("discount_percent") is not None:
                verified.append("discount_pct")
            else:
                unavailable.append("discount_pct")
            if r.get("flash_sale") is not None:
                verified.append("flash_sale_verified")
            else:
                unavailable.append("flash_sale_verified")

            inferred_list = [k for k, v in inferred.items() if v]
            rows.append(
                {
                    "promo_key": promo_key,
                    "product_key": pk,
                    "variant_key": vk,
                    "obs_date": obs_date,
                    "original_price": r.get("original_price"),
                    "listing_price": r.get("price"),
                    "discount_pct": r.get("discount_percent"),
                    "flash_sale_verified": r.get("flash_sale"),
                    "voucher_signal": inferred["voucher_signal"],
                    "combo_signal": inferred["combo_signal"],
                    "gift_signal": inferred["gift_signal"],
                    "purchase_conditions": inferred["purchase_conditions"],
                    "manual_voucher_input": None,
                    "manual_purchase_conditions": None,
                    "verified_fields_json": json.dumps(verified),
                    "inferred_fields_json": json.dumps(inferred_list),
                    "manual_fields_json": json.dumps([]),
                    "unavailable_fields_json": json.dumps(unavailable),
                    "checkout_price_verified": False,  # Never treat listing price as verified checkout price
                    "data_source": str(r.get("data_source") or "history"),
                }
            )

    # 2. Snapshot-level promotion signals for listings without history on today's date
    today_str = date.today().isoformat()
    if not listings_df.is_empty():
        for r in listings_df.iter_rows(named=True):
            vk = r["variant_key"]
            promo_key = f"{vk}:{today_str}"
            if promo_key in seen_variant_dates:
                continue
            inferred = _infer_title_signals(str(r["product_name"]))
            inferred_list = [k for k, v in inferred.items() if v]
            verified = ["listing_price"]
            unavailable = [
                "original_price",
                "discount_pct",
                "flash_sale_verified",
                "verified_checkout_price",
                "seller_voucher_amount",
                "platform_voucher_amount",
            ]
            if r.get("original_price") is not None and r["original_price"] > 0:
                verified.append("original_price")
                unavailable.remove("original_price")
                disc = round((1.0 - float(r["listing_price"]) / float(r["original_price"])) * 100.0, 2)
                verified.append("discount_pct")
                unavailable.remove("discount_pct")
            else:
                disc = None

            rows.append(
                {
                    "promo_key": promo_key,
                    "product_key": r["product_key"],
                    "variant_key": vk,
                    "obs_date": today_str,
                    "original_price": r.get("original_price"),
                    "listing_price": r.get("listing_price"),
                    "discount_pct": disc,
                    "flash_sale_verified": None,
                    "voucher_signal": inferred["voucher_signal"],
                    "combo_signal": inferred["combo_signal"],
                    "gift_signal": inferred["gift_signal"],
                    "purchase_conditions": inferred["purchase_conditions"],
                    "manual_voucher_input": None,
                    "manual_purchase_conditions": None,
                    "verified_fields_json": json.dumps(verified),
                    "inferred_fields_json": json.dumps(inferred_list),
                    "manual_fields_json": json.dumps([]),
                    "unavailable_fields_json": json.dumps(unavailable),
                    "checkout_price_verified": False,
                    "data_source": str(r.get("data_source") or "snapshot"),
                }
            )

    if not rows:
        return pl.DataFrame()
    return pl.DataFrame(
        rows,
        schema={
            "promo_key": pl.Utf8,
            "product_key": pl.Utf8,
            "variant_key": pl.Utf8,
            "obs_date": pl.Utf8,
            "original_price": pl.Float64,
            "listing_price": pl.Float64,
            "discount_pct": pl.Float64,
            "flash_sale_verified": pl.Boolean,
            "voucher_signal": pl.Utf8,
            "combo_signal": pl.Utf8,
            "gift_signal": pl.Utf8,
            "purchase_conditions": pl.Utf8,
            "manual_voucher_input": pl.Utf8,
            "manual_purchase_conditions": pl.Utf8,
            "verified_fields_json": pl.Utf8,
            "inferred_fields_json": pl.Utf8,
            "manual_fields_json": pl.Utf8,
            "unavailable_fields_json": pl.Utf8,
            "checkout_price_verified": pl.Boolean,
            "data_source": pl.Utf8,
        },
    )
