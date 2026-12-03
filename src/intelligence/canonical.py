"""Canonical Product Master normalization & Shopee URL/Catalog fallback importer."""

from __future__ import annotations

import re
import unicodedata
from typing import Any

import polars as pl

from src.collectors.shopee_addlivetag import AddlivetagShopeeCollector
from src.config import ADDLIVETAG_API_KEY, ResearchConfig

_GTIN_RE = re.compile(r"(?i)(?:gtin|ean|barcode|mã\s*vạch)[:\s#-]*(\d{8,13})\b")
_MODEL_RE = re.compile(r"(?i)\b(spectra|combo|plus|spray|pro|max|ultra|2in1|3in1|4in1|5in1|spf\s*\d+\+?|pa\+{2,4}|b5|ha|niacinamide|retinol)\b")
_SHOPEE_URL_RE = re.compile(r"shopee\.vn/(?:product/(\d+)/(\d+)|[^\s]+?-i\.(\d+)\.(\d+))")


def _slug(val: str | None) -> str:
    if not val:
        return ""
    s = unicodedata.normalize("NFKD", val.lower().replace("đ", "d")).encode("ascii", "ignore").decode("ascii")
    return re.sub(r"[^a-z0-9]+", "_", s).strip("_")


def extract_gtin_and_model(product_name: str) -> tuple[str | None, str | None]:
    gm = _GTIN_RE.search(product_name)
    gtin = gm.group(1) if gm else None
    mm = _MODEL_RE.search(product_name)
    model = mm.group(1).upper().replace(" ", "") if mm else None
    return gtin, model


def build_canonical_product_id(
    brand: str,
    product_type: str,
    model_code: str | None,
    pack_size_value: float | None,
    pack_size_unit: str | None,
    pack_count: int = 1,
    strength_dosage: str | None = None,
    weight_range: str | None = None,
    variant_name: str = "Standard",
    gtin_barcode: str | None = None,
) -> str | None:
    """Generate deterministic canonical product ID across shops only when sufficient attributes exist."""
    if gtin_barcode:
        return f"gtin:{gtin_barcode}"
    if not brand or brand == "Unclassified" or pack_size_value is None or not pack_size_unit:
        return None
    parts = [
        _slug(brand),
        _slug(product_type),
        _slug(model_code) or "std",
        f"{int(pack_size_value)}{_slug(pack_size_unit)}x{max(pack_count, 1)}",
    ]
    if strength_dosage:
        parts.append(_slug(strength_dosage))
    if weight_range:
        parts.append(_slug(weight_range))
    if variant_name and variant_name != "Standard":
        parts.append(_slug(variant_name))
    return "canon:" + ":".join(parts)


def parse_shopee_product_urls(raw_text: str) -> list[dict[str, str]]:
    """Extract (shop_id, item_id) pairs from Shopee product URLs (both /product/shop/item and -i.shop.item)."""
    out: list[dict[str, str]] = []
    seen: set[tuple[str, str]] = set()
    for m in _SHOPEE_URL_RE.finditer(raw_text or ""):
        shop_id = m.group(1) or m.group(3)
        item_id = m.group(2) or m.group(4)
        if shop_id and item_id and (shop_id, item_id) not in seen:
            seen.add((shop_id, item_id))
            out.append({"shop_id": shop_id, "item_id": item_id, "product_link": f"https://shopee.vn/product/{shop_id}/{item_id}"})
    return out


def enrich_urls_via_addlivetag(urls_text: str, category_name: str = "") -> pl.DataFrame:
    """Fallback catalog importer: resolve Shopee product URLs and enrich via Addlivetag batch endpoint."""
    parsed = parse_shopee_product_urls(urls_text)
    if not parsed or not ADDLIVETAG_API_KEY:
        return pl.DataFrame()

    collector = AddlivetagShopeeCollector()
    item_ids = [p["item_id"] for p in parsed]
    rows: list[dict[str, Any]] = []
    for i in range(0, len(item_ids), 100):
        chunk = item_ids[i : i + 100]
        payload, _ = collector._request_json(
            "POST",
            "product-data/product-data-batch.php",
            run_id="url_catalog_import",
            tag=f"url_batch_{i}",
            json_body={"item_ids": chunk},
        )
        for item in payload.get("products", []):
            pinfo = item.get("productInfo")
            if not isinstance(pinfo, dict):
                continue
            latest_ph = pinfo.get("latestPriceHistory") or {}
            rows.append(
                {
                    "platform": "shopee_vn",
                    "shop_id": str(pinfo.get("shopId") or ""),
                    "item_id": str(pinfo.get("itemId") or ""),
                    "variant_id": "DEFAULT",
                    "product_name": str(pinfo.get("productName") or ""),
                    "shop_name": str(pinfo.get("shopName") or ""),
                    "cat_id": str(pinfo.get("catId") or ""),
                    "category_name": category_name or str(pinfo.get("catName") or ""),
                    "listing_price": float(pinfo.get("price") or 0.0),
                    "original_price": float(latest_ph["originalPrice"]) if latest_ph.get("originalPrice") is not None else None,
                    "price_min": float((pinfo.get("priceStats") or {}).get("minPrice") or pinfo.get("price") or 0.0),
                    "price_max": float((pinfo.get("priceStats") or {}).get("maxPrice") or pinfo.get("price") or 0.0),
                    "price_cv": 0.0,
                    "days_tracked": 1,
                    "product_link": str(pinfo.get("productLink") or ""),
                    "image_url": str(pinfo.get("imageUrl") or ""),
                    "rating": float(pinfo["rating"]) if pinfo.get("rating") is not None else None,
                    "data_source": "url_import+addlivetag_batch",
                    "freshness_at": str(pinfo.get("lastUpdate") or ""),
                }
            )
    return pl.DataFrame(rows) if rows else pl.DataFrame()
