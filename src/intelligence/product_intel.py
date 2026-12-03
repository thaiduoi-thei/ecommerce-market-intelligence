"""Rule-based, category-agnostic Product Intelligence & Normalization engine."""

from __future__ import annotations

import json
import re
from typing import Any

import polars as pl

from src.config import ResearchConfig
from src.intelligence.canonical import build_canonical_product_id, extract_gtin_and_model
from src.intelligence.category_intel import classify_category_relevance

_PROMO_NOISE = {
    "hcm", "hn", "hà nội", "tp.hcm", "freeship", "free ship", "xả kho", "sale",
    "chính hãng", "chinh hang", "combo", "mới", "new", "hot", "giá sốc", "gia soc",
    "tặng", "tang", "siêu", "sieu", "deal", "flash sale", "voucher", "rẻ vô địch",
    "hàng có sẵn", "có sẵn", "auth", "authentic", "nhập khẩu", "cao cấp", "loại 1",
    "hiệu quả", "thanh lý", "date", "chính", "nhập", "hàng", "sữa tắm", "viên nhai",
    "thức ăn", "nhỏ gáy", "pate", "cát", "lược", "vòng cổ", "dây dắt",
    "cod", "còn hàng", "hỏa tốc", "hoa toc", "ship", "nowship", "grab", "giao nhanh",
    "fullbox", "full box", "date xa", "siêu rẻ", "xả", "giảm giá", "sẵn hàng",
}

_UNIT_RE = re.compile(
    r"(?i)(\d+(?:[.,]\d+)?)\s*(kg|gr|gam|g|ml|lít|lit|l|viên|vien|gói|goi|túi|tui|hộp|hop|lon|chai|cái|cai|miếng|mieng|cuộn|cuon|tuýp|tuyp|ống|ong)\b"
)
_PACK_COUNT_RE = re.compile(r"(?i)(?:combo|set|lốc|loc|thùng|thung|bộ|bo)\s*(\d{1,3})\b|\bx\s*(\d{1,3})\b")
_BRACKET_BRAND_RE = re.compile(r"^\s*[\[\(]([^\]\)]{2,30})[\]\)]")
_VARIANT_RE = re.compile(r"(?i)\b(vị\s+[^\s,/]+|màu\s+[^\s,/]+|size\s*[xsml\d]+|hương\s+[^\s,/]+)\b")
_WEIGHT_RANGE_RE = re.compile(
    r"(?i)((?:>|>=|<|<=)?\s*\d+(?:[.,]\d+)?(?:\s*kg)?\s*[-–~]\s*\d+(?:[.,]\d+)?\s*kg"
    r"|(?:dưới|duoi|trên|tren|từ|tu|<|>|<=|>=)\s*\d+(?:[.,]\d+)?\s*kg)"
)
_STRENGTH_RE = re.compile(r"(?i)(\d+(?:[.,]\d+)?\s*(?:mg|mcg|iu|%)(?:/\d*\s*(?:ml|g|kg))?)")


def _extract_brand(
    product_name: str,
    reference_brands: list[str],
    brand_aliases: dict[str, str] | None = None,
) -> tuple[str, str]:
    product_name = product_name.replace("\xa0", " ")
    name_lower = product_name.lower()
    if brand_aliases:
        for alias, canonical in sorted(brand_aliases.items(), key=lambda x: len(x[0]), reverse=True):
            if alias and re.search(rf"(?i)(?<!\w){re.escape(alias)}(?!\w)", name_lower):
                return str(canonical).strip(), "brand_alias_rule"

    for b in sorted(reference_brands, key=len, reverse=True):
        if b and re.search(rf"(?i)(?<!\w){re.escape(b)}(?!\w)", name_lower):
            return b.strip(), "reference_brand"

    m = _BRACKET_BRAND_RE.search(product_name)
    if m:
        cand = m.group(1).strip()
        cand_l = cand.lower()
        if (
            2 <= len(cand) <= 20
            and not cand[0].isdigit()
            and cand_l not in _PROMO_NOISE
            and not any(nw in cand_l for nw in ("sale", "freeship", "tặng", "combo", "giá", "viên", "gói", "hộp", "hiệu quả", "cod", "còn hàng", "hỏa tốc", "hoa toc", "giao", "ship", "sẵn"))
        ):
            return cand, "bracket_rule"

    if " - " in product_name:
        head = product_name.split(" - ", 1)[0].strip()
        head_l = head.lower()
        if (
            2 <= len(head) <= 20
            and not head[0].isdigit()
            and head_l not in _PROMO_NOISE
            and len(head.split()) <= 2
            and not any(nw in head_l for nw in ("sale", "freeship", "tặng", "combo", "sữa tắm", "viên", "thức ăn", "cod", "còn hàng", "hỏa tốc", "giao", "ship"))
        ):
            return head, "prefix_rule"

    return "Unclassified", "unclassified"


def _extract_pack_size(product_name: str) -> tuple[float | None, str | None, int]:
    product_name = product_name.replace("\xa0", " ")
    pack_count = 1
    pm = _PACK_COUNT_RE.search(product_name)
    if pm:
        raw_cnt = pm.group(1) or pm.group(2)
        if raw_cnt:
            cnt = int(raw_cnt)
            if 1 < cnt <= 200:
                pack_count = cnt

    cleaned_for_pack = _WEIGHT_RANGE_RE.sub(" ", product_name)
    matches = list(_UNIT_RE.finditer(cleaned_for_pack))
    if not matches:
        return None, None, pack_count

    # Prefer inner unit count (viên, tuýp, ống, gói, ml, g) over outer container "1 hộp" when both appear
    chosen = matches[0]
    if len(matches) > 1:
        first_unit = chosen.group(2).lower()
        if first_unit in ("hộp", "hop") and float(chosen.group(1).replace(",", ".")) == 1.0:
            for m in matches[1:]:
                if m.group(2).lower() in ("viên", "vien", "tuýp", "tuyp", "ống", "ong", "gói", "goi", "ml", "g", "gr", "gam"):
                    chosen = m
                    break

    val = float(chosen.group(1).replace(",", "."))
    unit_raw = chosen.group(2).lower()
    if unit_raw == "vien":
        unit_raw = "viên"
    elif unit_raw == "tuyp":
        unit_raw = "tuýp"
    elif unit_raw == "ong":
        unit_raw = "ống"
    elif unit_raw == "hop":
        unit_raw = "hộp"
    elif unit_raw == "goi":
        unit_raw = "gói"
    if unit_raw == "kg":
        return val * 1000.0, "g", pack_count
    if unit_raw in ("gr", "gam", "g"):
        return val, "g", pack_count
    if unit_raw in ("l", "lít", "lit"):
        return val * 1000.0, "ml", pack_count
    if unit_raw == "ml":
        return val, "ml", pack_count
    return val, unit_raw, pack_count


def _compute_unit_price(listing_price: float, pack_val: float | None, pack_unit: str | None, pack_count: int) -> float | None:
    if not listing_price or listing_price <= 0 or not pack_val or pack_val <= 0:
        return None
    total_qty = pack_val * max(pack_count, 1)
    if pack_unit in ("g", "ml"):
        return round((listing_price / total_qty) * 100.0, 2)
    return round(listing_price / total_qty, 2)


def _extract_product_type_and_family(
    product_name: str,
    brand: str,
    type_rules: dict[str, list[str]] | None = None,
) -> tuple[str, str]:
    pname_lower = product_name.lower()
    if type_rules:
        for ptype_label, kws in type_rules.items():
            if any(str(kw).lower() in pname_lower for kw in kws):
                return ptype_label, ptype_label

    clean = re.sub(r"[\[\]\(\)\|/\-,]+", " ", product_name)
    if brand and brand != "Unclassified":
        clean = re.sub(rf"(?i)\b{re.escape(brand)}\b", " ", clean)
    clean = _UNIT_RE.sub(" ", clean)
    tokens = [
        t for t in clean.split()
        if len(t) > 1 and t.lower() not in _PROMO_NOISE and not t.isdigit()
    ]
    if not tokens:
        return "General", "General"
    ptype = " ".join(tokens[:3]).title()
    pfamily = " ".join(tokens[:2]).title()
    return ptype, pfamily


def _extract_target_entity(product_name: str, entity_rules: dict[str, list[str]] | None) -> str | None:
    pname_lower = product_name.replace("\xa0", " ").lower()
    rules = entity_rules or {"Dog": ["cho chó", "dành cho chó", "cún"], "Cat": ["cho mèo", "dành cho mèo"]}
    matched = [label for label, kws in rules.items() if any(str(kw).lower() in pname_lower for kw in kws)]
    return " & ".join(matched) if matched else None


def _extract_weight_range(product_name: str) -> str | None:
    m = _WEIGHT_RANGE_RE.search(product_name.replace("\xa0", " "))
    return m.group(1).strip() if m else None


def _extract_strength(product_name: str) -> str | None:
    m = _STRENGTH_RE.search(product_name)
    return m.group(1).strip() if m else None


def _extract_variant(product_name: str) -> str:
    m = _VARIANT_RE.search(product_name)
    return m.group(1).strip() if m else "Standard"


def _size_bucket(pack_val: float | None, pack_unit: str | None) -> str:
    if pack_val is None or pack_unit is None:
        return "unspecified_size"
    if pack_unit in ("g", "ml"):
        if pack_val < 100:
            return f"<100{pack_unit}"
        if pack_val <= 500:
            return f"100-500{pack_unit}"
        if pack_val <= 2000:
            return f"500-2000{pack_unit}"
        return f">2000{pack_unit}"
    return f"{int(pack_val)}_{pack_unit}"


def _infer_seller_type(shop_name: str) -> str:
    s = (shop_name or "").lower()
    if any(k in s for k in ("official", "mall", "flagship", "chính hãng")):
        return "official_or_brand_store"
    return "marketplace_seller"


def _classify_listing_category(product_name: str, price: float, pack_count: int, pack_val: float | None, pack_unit: str | None) -> str:
    pl_l = product_name.lower()
    if any(k in pl_l for k in ("quà tặng không bán", "hàng tặng không bán", "không bán lẻ", "free gift")) or (
        price <= 1000 and any(k in pl_l for k in ("quà tặng", "tặng"))
    ):
        return "GWP_NON_SALE"
    if any(k in pl_l for k in ("combo", "set ", "bộ ", "mua 1 tặng", "mua 2 tặng")):
        return "BUNDLE_DEAL"
    if pack_count > 1 or (pack_unit in ("viên", "gói", "túi", "ống", "tuýp") and (pack_val or 0) > 1):
        return "MULTI_PACK"
    return "COMMERCIAL_SINGLE"


def enrich_product_intelligence(df: pl.DataFrame, config: ResearchConfig) -> pl.DataFrame:
    """Apply deterministic, category-agnostic product normalization and relevance classification."""
    if df.is_empty():
        return df

    df = classify_category_relevance(df, config)
    rules: dict[str, Any] = config.category_rules or {}
    type_rules: dict[str, list[str]] | None = rules.get("product_type_rules")
    entity_rules: dict[str, list[str]] | None = rules.get("target_animal_rules")
    brand_aliases: dict[str, str] | None = rules.get("brand_aliases")
    ingredient_rules: dict[str, list[str]] | None = rules.get("active_ingredient_rules")

    valid_prices = df.filter(pl.col("listing_price") > 0)["listing_price"]
    if valid_prices.len() >= 3:
        p33 = float(valid_prices.quantile(0.33))
        p67 = float(valid_prices.quantile(0.67))
    else:
        p33, p67 = 50000.0, 200000.0

    rows_out: list[dict[str, Any]] = []
    for r in df.iter_rows(named=True):
        pname = str(r["product_name"])
        price = float(r["listing_price"] or 0.0)
        brand, brand_source = _extract_brand(pname, config.reference_brands, brand_aliases=brand_aliases)
        pack_val, pack_unit, pack_count = _extract_pack_size(pname)
        unit_price = _compute_unit_price(price, pack_val, pack_unit, pack_count)
        ptype, pfamily = _extract_product_type_and_family(pname, brand, type_rules=type_rules)
        target_animal = _extract_target_entity(pname, entity_rules)
        active_ingredient = _extract_target_entity(pname, ingredient_rules)
        listing_category = _classify_listing_category(pname, price, pack_count, pack_val, pack_unit)
        weight_range = _extract_weight_range(pname)
        strength_dosage = _extract_strength(pname)
        variant_name = _extract_variant(pname)
        gtin_barcode, model_code = extract_gtin_and_model(pname)
        canonical_id = build_canonical_product_id(
            brand=brand, product_type=ptype, model_code=model_code,
            pack_size_value=pack_val, pack_size_unit=pack_unit, pack_count=pack_count,
            strength_dosage=strength_dosage, weight_range=weight_range,
            variant_name=variant_name, gtin_barcode=gtin_barcode,
        )

        if price <= 0:
            segment = "Unknown"
        elif price <= p33:
            segment = "Economy"
        elif price <= p67:
            segment = "Mid-Tier"
        else:
            segment = "Premium"

        cat_label = r.get("subcategory") or r.get("category_name") or r.get("cat_id") or "all"
        model_part = f" | {model_code}" if model_code else " | STD"
        species_part = f" | {target_animal}" if target_animal else " | UNSPEC_SPECIES"
        size_part = f"{int(pack_val)}{pack_unit}" if (pack_val and pack_unit) else "unspecified_size"
        strength_part = f" | {strength_dosage}" if strength_dosage else ""
        weight_part = f" | {weight_range}" if weight_range else ""
        variant_part = f" | {variant_name}" if variant_name != "Standard" else ""
        comp_group = f"{cat_label} | {ptype}{model_part}{species_part} | {size_part}{strength_part}{weight_part}{variant_part}"

        provenance = {
            "api_verified": ["shop_id", "item_id", "cat_id", "listing_price", "product_name"],
            "title_inferred": [
                k for k, v in {
                    "brand": brand != "Unclassified",
                    "product_type": True,
                    "pack_size": pack_val is not None,
                    "target_animal": target_animal is not None,
                    "weight_range": weight_range is not None,
                    "strength_dosage": strength_dosage is not None,
                }.items() if v
            ],
            "manual_verified": [],
            "sku_variants_verified": False,
        }

        row_copy = dict(r)
        row_copy.update(
            {
                "product_key": f"{r['platform']}:{r['shop_id']}:{r['item_id']}",
                "seller_key": f"{r['platform']}:{r['shop_id']}",
                "variant_key": f"{r['platform']}:{r['shop_id']}:{r['item_id']}:{r.get('variant_id') or 'DEFAULT'}",
                "seller_type": _infer_seller_type(str(r.get("shop_name") or "")),
                "brand": brand,
                "brand_source": brand_source,
                "product_family": pfamily,
                "segment": segment,
                "product_type": ptype,
                "variant_name": variant_name,
                "target_animal": target_animal,
                "weight_range": weight_range,
                "strength_dosage": strength_dosage,
                "pack_size_value": pack_val,
                "pack_size_unit": pack_unit,
                "pack_count": pack_count,
                "unit_price_vnd": unit_price,
                "comparable_group": comp_group,
                "canonical_product_id": canonical_id,
                "gtin_barcode": gtin_barcode,
                "model_code": model_code,
                "listing_category": listing_category,
                "active_ingredient": active_ingredient,
                "attribute_provenance_json": json.dumps(provenance, ensure_ascii=False),
            }
        )
        rows_out.append(row_copy)

    return pl.DataFrame(
        rows_out,
        schema_overrides={
            "target_animal": pl.Utf8,
            "weight_range": pl.Utf8,
            "strength_dosage": pl.Utf8,
            "pack_size_value": pl.Float64,
            "pack_size_unit": pl.Utf8,
            "unit_price_vnd": pl.Float64,
            "subcategory": pl.Utf8,
            "canonical_product_id": pl.Utf8,
            "gtin_barcode": pl.Utf8,
            "model_code": pl.Utf8,
            "listing_category": pl.Utf8,
            "active_ingredient": pl.Utf8,
            "rating": pl.Float64,
            "original_price": pl.Float64,
        },
    )
