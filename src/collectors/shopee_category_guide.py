"""Official Shopee Vietnam Seller Education Category Guide extractor & validator."""

from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path
from typing import Any

import httpx
import polars as pl

from src.config import RAW_DATA_DIR

SHOPEE_CATEGORY_LIST_URL = "https://banhang.shopee.vn/help/api/v3/global_category/list/"


def fetch_official_shopee_categories(
    raw_dir: Path = RAW_DATA_DIR,
    timeout_seconds: float = 20.0,
) -> tuple[pl.DataFrame, dict[str, Any]]:
    """
    Fetch all public category records from Shopee VN Seller Education Category Guide,
    preserve raw JSON, expand full hierarchy, and validate integrity.
    """
    all_leaves: list[dict[str, Any]] = []
    api_total = 0
    page = 1
    size = 1000
    out_dir = Path(raw_dir) / "category_guide"
    out_dir.mkdir(parents=True, exist_ok=True)
    raw_files: list[str] = []

    with httpx.Client(timeout=timeout_seconds) as client:
        while True:
            resp = client.get(SHOPEE_CATEGORY_LIST_URL, params={"page": page, "size": size})
            resp.raise_for_status()
            payload = resp.json()
            if payload.get("code") != 0:
                raise RuntimeError(f"Shopee category API error: {payload}")

            raw_path = out_dir / f"category_list_p{page}_{datetime.now().strftime('%Y%m%d')}.json"
            raw_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
            raw_files.append(str(raw_path))

            data = payload.get("data") or {}
            api_total = int(data.get("total") or 0)
            cats = data.get("global_cats") or []
            if not cats:
                break
            all_leaves.extend(cats)
            if len(all_leaves) >= api_total or len(cats) < size:
                break
            page += 1

    return parse_and_validate_categories(all_leaves, api_total=api_total, raw_files=raw_files)


def parse_and_validate_categories(
    raw_leaves: list[dict[str, Any]],
    api_total: int | None = None,
    raw_files: list[str] | None = None,
) -> tuple[pl.DataFrame, dict[str, Any]]:
    """Expand path arrays into normalized hierarchy nodes and validate integrity."""
    nodes: dict[str, dict[str, Any]] = {}
    duplicate_ids: list[str] = []
    leaf_ids: set[str] = set()

    for leaf in raw_leaves:
        leaf_id = str(leaf.get("category_id") or "")
        if leaf_id in leaf_ids:
            duplicate_ids.append(leaf_id)
        leaf_ids.add(leaf_id)

        path = leaf.get("path") or []
        mtime = leaf.get("mtime")
        for idx, pnode in enumerate(path):
            cid = str(pnode.get("category_id") or "")
            cname = str(pnode.get("category_name") or "").strip()
            if not cid:
                continue
            level = idx + 1
            parent_id = str(path[idx - 1]["category_id"]) if idx > 0 else ""
            path_ids = " > ".join(str(x["category_id"]) for x in path[: idx + 1])
            path_names = " > ".join(str(x["category_name"]).strip() for x in path[: idx + 1])
            is_leaf = cid == leaf_id

            if cid not in nodes:
                nodes[cid] = {
                    "category_id": cid,
                    "category_name": cname,
                    "level": level,
                    "parent_id": parent_id,
                    "is_leaf": is_leaf,
                    "path_ids": path_ids,
                    "path_names": path_names,
                    "mtime": int(mtime) if mtime is not None else None,
                    "source": "shopee_seller_edu_v3",
                }
            elif is_leaf:
                nodes[cid]["is_leaf"] = True

    df = pl.DataFrame(list(nodes.values())) if nodes else pl.DataFrame()

    # Validate hierarchy integrity: missing parents
    all_ids = set(nodes.keys())
    missing_parents = [
        n["category_id"]
        for n in nodes.values()
        if n["level"] > 1 and n["parent_id"] not in all_ids
    ]

    level_counts: dict[int, int] = {}
    if not df.is_empty():
        for r in df.group_by("level").len().sort("level").iter_rows(named=True):
            level_counts[int(r["level"])] = int(r["len"])

    report = {
        "api_reported_total_leaves": api_total if api_total is not None else len(raw_leaves),
        "extracted_leaves": len(leaf_ids),
        "total_unique_nodes": len(nodes),
        "level_counts": level_counts,
        "max_depth": max(level_counts.keys()) if level_counts else 0,
        "duplicate_leaf_ids": duplicate_ids,
        "missing_parent_ids": missing_parents,
        "extraction_complete": (api_total is None or len(leaf_ids) == api_total) and not missing_parents,
        "raw_files": raw_files or [],
    }
    return df, report


def suggest_seed_keywords_for_category(category_name: str, path_names: str = "") -> list[str]:
    """Automatically initialize category-specific seed keywords for Adaptive Keyword Discovery."""
    kws: list[str] = []
    seen: set[str] = set()

    def _add(tok: str) -> None:
        t = tok.strip().lower()
        if t and len(t) >= 2 and t not in seen:
            seen.add(t)
            kws.append(tok.strip())

    _add(category_name)
    for part in category_name.replace("&", ",").replace("/", ",").split(","):
        _add(part)
    if path_names:
        parts = [p.strip() for p in path_names.split(">") if p.strip()]
        if len(parts) >= 2:
            _add(parts[-1])
            _add(f"{parts[-1]} {parts[-2]}".strip()[:80])
    return kws[:5]
