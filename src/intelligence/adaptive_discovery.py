"""Adaptive Keyword Discovery engine with marginal yield tracking and broad-query rejection."""

from __future__ import annotations

import re
from collections import Counter
from typing import Any

import polars as pl

from src.collectors.shopee_category_guide import suggest_seed_keywords_for_category

_STOP_WORDS = {
    "cho", "và", "của", "với", "từ", "tại", "hcm", "hn", "freeship", "chính", "hãng",
    "combo", "giá", "rẻ", "siêu", "mới", "hot", "sale", "nhập", "khẩu", "loại",
}


def generate_initial_keywords(
    category_name: str,
    path_names: str = "",
    subcategory_name: str = "",
) -> list[str]:
    """Generate initial focused keywords from official category path."""
    kws = suggest_seed_keywords_for_category(subcategory_name or category_name, path_names)
    if subcategory_name and category_name and subcategory_name.lower() != category_name.lower():
        if category_name not in kws:
            kws.append(category_name)
    return kws[:5]


def expand_keywords_from_products(
    products_df: pl.DataFrame,
    existing_keywords: list[str],
    reference_brands: list[str] | None = None,
    max_new: int = 3,
) -> list[str]:
    """Expand search keywords from observed relevant product names, brands, and families."""
    if products_df.is_empty():
        return []

    existing_l = {k.lower().strip() for k in existing_keywords}
    candidates: Counter[str] = Counter()

    # 1. Brands observed in relevant products
    if "brand" in products_df.columns:
        for b in products_df["brand"].to_list():
            if b and b != "Unclassified" and b.lower() not in existing_l:
                candidates[b] += 3

    for b in (reference_brands or []):
        if b and b.lower() not in existing_l:
            candidates[b] += 2

    # 2. Frequent 2-word Vietnamese product phrases
    for pname in products_df["product_name"].to_list()[:100]:
        clean = re.sub(r"[\[\]\(\)\|/\-,.\d]+", " ", str(pname).lower())
        toks = [t for t in clean.split() if len(t) > 1 and t not in _STOP_WORDS]
        for i in range(len(toks) - 1):
            bg = f"{toks[i]} {toks[i + 1]}"
            if bg not in existing_l:
                candidates[bg] += 1

    return [kw for kw, _ in candidates.most_common(max_new)]


def evaluate_keyword_yield(
    keyword: str,
    retrieved: int,
    new_unique: int,
    relevant_count: int,
    api_reported_total: int | None = None,
    max_broad_total: int = 25000,
) -> dict[str, Any]:
    """Evaluate marginal discovery yield and reject overly broad low-relevance responses."""
    yield_rate = round(new_unique / max(retrieved, 1), 3)
    relevance_rate = round(relevant_count / max(retrieved, 1), 3)
    too_broad = (
        api_reported_total is not None
        and api_reported_total > max_broad_total
        and relevance_rate < 0.50
    )
    accepted = (new_unique > 0) and not too_broad
    return {
        "keyword": keyword,
        "retrieved": retrieved,
        "new_unique": new_unique,
        "relevant_count": relevant_count,
        "yield_rate": yield_rate,
        "relevance_rate": relevance_rate,
        "api_reported_total": api_reported_total,
        "rejected_too_broad": too_broad,
        "accepted": accepted,
    }
