"""Configurable, category-agnostic Category Relevance Intelligence."""

from __future__ import annotations

from typing import Any

import polars as pl

from src.config import ResearchConfig


def classify_category_relevance(df: pl.DataFrame, config: ResearchConfig) -> pl.DataFrame:
    """
    Classify listings into 'relevant', 'irrelevant', or 'uncertain' using
    configurable inclusion/exclusion keywords, category_id, and subcategory_rules.
    No category-specific rules are hardcoded in this engine.
    """
    if df.is_empty():
        return df

    rules: dict[str, Any] = config.category_rules or {}
    include_kws = [str(k).lower().strip() for k in (rules.get("include_keywords") or config.seed_keywords) if str(k).strip()]
    exclude_kws = [str(k).lower().strip() for k in (rules.get("exclude_keywords") or config.excluded_keywords) if str(k).strip()]
    subcat_rules: dict[str, list[str]] = rules.get("subcategory_rules") or {}

    statuses: list[str] = []
    reasons: list[str] = []
    subcats: list[str] = []

    for r in df.iter_rows(named=True):
        pname = str(r.get("product_name") or "").lower()
        cat_id = str(r.get("cat_id") or "")

        # 1. Exclusion check first
        matched_excl = next((ek for ek in exclude_kws if ek in pname), None)
        if matched_excl:
            statuses.append("irrelevant")
            reasons.append(f"excluded_keyword:{matched_excl}")
            subcats.append(config.subcategory_name or "")
            continue

        # 2. Category ID mismatch check (if target category_id is configured)
        if config.category_id and cat_id and cat_id != str(config.category_id):
            # Check if it still matches include_kws -> uncertain, else irrelevant
            if include_kws and any(ik in pname for ik in include_kws):
                statuses.append("uncertain")
                reasons.append(f"cat_id_mismatch_but_keyword_match:{cat_id}")
            else:
                statuses.append("irrelevant")
                reasons.append(f"cat_id_mismatch:{cat_id}")
            subcats.append(config.subcategory_name or "")
            continue

        # 3. Subcategory & inclusion keyword check
        matched_subcat = config.subcategory_name or ""
        for sub_name, kws in subcat_rules.items():
            if any(str(kw).lower() in pname for kw in kws):
                matched_subcat = sub_name
                break

        if include_kws:
            matched_incl = next((ik for ik in include_kws if ik in pname), None)
            if matched_incl:
                statuses.append("relevant")
                reasons.append(f"matched_include_keyword:{matched_incl}")
            else:
                statuses.append("uncertain")
                reasons.append("no_include_keyword_match")
        else:
            statuses.append("relevant")
            reasons.append("category_scope_match")

        subcats.append(matched_subcat)

    return df.with_columns(
        [
            pl.Series("relevance_status", statuses, dtype=pl.Utf8),
            pl.Series("relevance_reason", reasons, dtype=pl.Utf8),
            pl.Series("subcategory", subcats, dtype=pl.Utf8),
        ]
    )
