"""Editable Excel workbook for Research Input, Category Rules, Mapping, Manual Corrections, Manual Promotions, and Exception Review."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import openpyxl
from openpyxl.styles import Font, PatternFill
from openpyxl.utils import get_column_letter

from src.config import EXCEL_PATH, ResearchConfig
from src.db.repository import MarketRepository

HEADER_FILL = PatternFill(start_color="1F4E78", end_color="1F4E78", fill_type="solid")
HEADER_FONT = Font(color="FFFFFF", bold=True)


def _style_header(ws: openpyxl.worksheet.worksheet.Worksheet, headers: list[str]) -> None:
    ws.append(headers)
    for col_idx in range(1, len(headers) + 1):
        cell = ws.cell(row=1, column=col_idx)
        cell.fill = HEADER_FILL
        cell.font = HEADER_FONT
        ws.column_dimensions[get_column_letter(col_idx)].width = max(18, len(headers[col_idx - 1]) + 6)
    ws.freeze_panes = "A2"


def _read_sheet_dicts(wb: openpyxl.Workbook, sheet_name: str) -> list[dict[str, Any]]:
    if sheet_name not in wb.sheetnames:
        return []
    ws = wb[sheet_name]
    rows = list(ws.iter_rows(values_only=True))
    if len(rows) < 2:
        return []
    headers = [str(h).strip() if h is not None else "" for h in rows[0]]
    out: list[dict[str, Any]] = []
    for row in rows[1:]:
        if all(v is None or str(v).strip() == "" for v in row):
            continue
        out.append(dict(zip(headers, row)))
    return out


def _parse_category_rules_sheet(rows: list[dict[str, Any]]) -> dict[str, Any]:
    rules: dict[str, Any] = {
        "include_keywords": [],
        "exclude_keywords": [],
        "subcategory_rules": {},
        "product_type_rules": {},
        "target_animal_rules": {},
    }
    for r in rows:
        rtype = str(r.get("rule_type") or "").strip().lower()
        label = str(r.get("label") or "").strip()
        kws = [k.strip() for k in str(r.get("keywords_csv") or "").split(",") if k.strip()]
        if not kws:
            continue
        if rtype == "include_keyword":
            rules["include_keywords"].extend(kws)
        elif rtype == "exclude_keyword":
            rules["exclude_keywords"].extend(kws)
        elif rtype == "subcategory" and label:
            rules["subcategory_rules"][label] = kws
        elif rtype == "product_type" and label:
            rules["product_type_rules"][label] = kws
        elif rtype == "target_animal" and label:
            rules["target_animal_rules"][label] = kws
    return {k: v for k, v in rules.items() if v}


def import_workbook_to_db(repo: MarketRepository, excel_path: Path | str = EXCEL_PATH) -> dict[str, int]:
    """Import validated user edits from Excel into DuckDB without overwriting manual locks."""
    path = Path(excel_path)
    if not path.exists():
        return {"research_configs": 0, "manual_mappings_applied": 0}

    wb = openpyxl.load_workbook(path, data_only=True)
    configs_updated = 0
    mappings_to_apply: list[dict[str, Any]] = []

    # 1. Category Rules
    cr_rows = _read_sheet_dicts(wb, "Category Rules")
    parsed_cat_rules = _parse_category_rules_sheet(cr_rows) if cr_rows else None

    # 2. Research Input
    ri_rows = _read_sheet_dicts(wb, "Research Input")
    if ri_rows:
        kv = {str(r.get("parameter", "")).strip(): r.get("value") for r in ri_rows if r.get("parameter")}
        if kv.get("platform"):
            existing = repo.get_active_research_config() or ResearchConfig()
            cfg = ResearchConfig(
                config_id=str(kv.get("config_id") or existing.config_id),
                platform=str(kv.get("platform") or existing.platform),
                category_id=str(kv.get("category_id") or ""),
                category_name=str(kv.get("category_name") or ""),
                subcategory_name=str(kv.get("subcategory_name") or ""),
                seed_keywords=kv.get("seed_keywords") or [],
                excluded_keywords=kv.get("excluded_keywords") or [],
                reference_brands=kv.get("reference_brands") or [],
                seller_scope=str(kv.get("seller_scope") or "all"),
                specific_shop_ids=kv.get("specific_shop_ids") or [],
                price_min=float(kv["price_min"]) if kv.get("price_min") not in (None, "") else None,
                price_max=float(kv["price_max"]) if kv.get("price_max") not in (None, "") else None,
                max_items=int(kv["max_items"]) if kv.get("max_items") not in (None, "") else 500,
                history_days=int(kv["history_days"]) if kv.get("history_days") not in (None, "") else 90,
                batch_size=int(kv["batch_size"]) if kv.get("batch_size") not in (None, "") else 50,
                refresh_frequency=str(kv.get("refresh_frequency") or "manual"),
                category_rules=parsed_cat_rules if parsed_cat_rules is not None else existing.category_rules,
            )
            repo.upsert_research_config(cfg)
            configs_updated = 1

    # 3. Brand Mapping
    for r in _read_sheet_dicts(wb, "Brand Mapping"):
        raw_tok = str(r.get("raw_brand_or_token") or "").strip()
        canon = str(r.get("canonical_brand") or "").strip()
        if raw_tok and canon:
            mappings_to_apply.append(
                {
                    "mapping_type": "brand_alias",
                    "platform": str(r.get("platform") or "shopee_vn"),
                    "target_key": raw_tok,
                    "field_name": "brand",
                    "override_value": canon,
                    "notes": str(r.get("notes") or ""),
                    "updated_by": str(r.get("updated_by") or "excel_user"),
                }
            )

    # 4. Product Mapping (family, pack size, comparable group, relevance override)
    prod_override_cols = {
        "override_brand": "brand",
        "override_product_family": "product_family",
        "override_segment": "segment",
        "override_product_type": "product_type",
        "override_pack_size_value": "pack_size_value",
        "override_pack_size_unit": "pack_size_unit",
        "override_comparable_group": "comparable_group",
        "override_relevance_status": "relevance_status",
    }
    for r in _read_sheet_dicts(wb, "Product Mapping"):
        pk = str(r.get("product_key") or "").strip()
        if not pk:
            continue
        plat = pk.split(":")[0] if ":" in pk else "shopee_vn"
        for col, field in prod_override_cols.items():
            val = r.get(col)
            if val not in (None, ""):
                mappings_to_apply.append(
                    {
                        "mapping_type": "product_mapping",
                        "platform": plat,
                        "target_key": pk,
                        "field_name": field,
                        "override_value": val,
                        "notes": str(r.get("notes") or ""),
                        "updated_by": "excel_user",
                    }
                )

    # 5. Manual Corrections
    for r in _read_sheet_dicts(wb, "Manual Corrections"):
        tk = str(r.get("target_key") or "").strip()
        fn = str(r.get("field_name") or "").strip()
        ov = r.get("override_value")
        if tk and fn and ov not in (None, ""):
            mappings_to_apply.append(
                {
                    "mapping_type": str(r.get("mapping_type") or "manual_correction"),
                    "platform": str(r.get("platform") or "shopee_vn"),
                    "target_key": tk,
                    "field_name": fn,
                    "override_value": ov,
                    "notes": str(r.get("notes") or ""),
                    "updated_by": str(r.get("updated_by") or "excel_user"),
                }
            )

    # 6. Manual Promotions
    for r in _read_sheet_dicts(wb, "Manual Promotions"):
        pk = str(r.get("product_key") or "").strip()
        if not pk:
            continue
        plat = pk.split(":")[0] if ":" in pk else "shopee_vn"
        for col in ("manual_voucher_input", "manual_purchase_conditions"):
            val = r.get(col)
            if val not in (None, ""):
                mappings_to_apply.append(
                    {
                        "mapping_type": "manual_promotion",
                        "platform": plat,
                        "target_key": pk,
                        "field_name": col,
                        "override_value": str(val),
                        "notes": str(r.get("notes") or ""),
                        "updated_by": "excel_user",
                    }
                )

    # 7. Exception Review (only import edited/resolved rows)
    for r in _read_sheet_dicts(wb, "Exception Review"):
        ex_id = str(r.get("exception_id") or "").strip()
        status = str(r.get("status") or "").strip().upper()
        note = str(r.get("resolution_note") or "").strip()
        if ex_id and ((status in ("RESOLVED", "IGNORED")) or note):
            mappings_to_apply.append(
                {
                    "mapping_type": "exception_resolution",
                    "platform": str(r.get("platform") or "shopee_vn"),
                    "target_key": ex_id,
                    "field_name": "status",
                    "override_value": status or "RESOLVED",
                    "notes": note,
                    "updated_by": "excel_user",
                }
            )

    applied = repo.apply_manual_mappings(mappings_to_apply)
    return {"research_configs": configs_updated, "manual_mappings_applied": applied}


def export_workbook_from_db(
    repo: MarketRepository,
    excel_path: Path | str = EXCEL_PATH,
    import_existing_first: bool = True,
) -> Path:
    """Export DuckDB state to editable 7-sheet Excel workbook without overwriting manual edits."""
    path = Path(excel_path)
    path.parent.mkdir(parents=True, exist_ok=True)

    if import_existing_first and path.exists():
        import_workbook_to_db(repo, path)

    wb = openpyxl.Workbook()
    wb.remove(wb.active)

    # 1. Research Input
    ws_ri = wb.create_sheet("Research Input")
    _style_header(ws_ri, ["parameter", "value", "description"])
    cfg = repo.get_active_research_config() or ResearchConfig()
    ri_rows = [
        ("config_id", cfg.config_id, "Configuration identifier"),
        ("platform", cfg.platform, "shopee_vn | lazada_vn | tiktok_shop_vn"),
        ("category_id", cfg.category_id, "Platform category ID (e.g. 100631)"),
        ("category_name", cfg.category_name, "Human-readable category name"),
        ("subcategory_name", cfg.subcategory_name, "Optional subcategory name"),
        ("seed_keywords", ", ".join(cfg.seed_keywords), "Comma-separated search keywords"),
        ("excluded_keywords", ", ".join(cfg.excluded_keywords), "Comma-separated excluded keywords"),
        ("reference_brands", ", ".join(cfg.reference_brands), "Comma-separated reference brands"),
        ("seller_scope", cfg.seller_scope, "all | official_mall | top_sellers | specific_shops"),
        ("specific_shop_ids", ", ".join(cfg.specific_shop_ids), "Comma-separated shop IDs"),
        ("price_min", cfg.price_min if cfg.price_min is not None else "", "Minimum listing price (VND)"),
        ("price_max", cfg.price_max if cfg.price_max is not None else "", "Maximum listing price (VND)"),
        ("max_items", cfg.max_items, "Maximum items to collect/process"),
        ("history_days", cfg.history_days, "Price history lookback days (1-730)"),
        ("batch_size", cfg.batch_size, "Batch size for API calls (1-100)"),
        ("refresh_frequency", cfg.refresh_frequency, "manual | daily | weekly"),
    ]
    for row in ri_rows:
        ws_ri.append(list(row))

    # 2. Category Rules
    ws_cr = wb.create_sheet("Category Rules")
    _style_header(ws_cr, ["rule_type", "label", "keywords_csv"])
    rules = cfg.category_rules or {}
    if rules.get("include_keywords"):
        ws_cr.append(["include_keyword", "include", ", ".join(rules["include_keywords"])])
    if rules.get("exclude_keywords"):
        ws_cr.append(["exclude_keyword", "exclude", ", ".join(rules["exclude_keywords"])])
    for rtype, key in [("subcategory", "subcategory_rules"), ("product_type", "product_type_rules"), ("target_animal", "target_animal_rules")]:
        for lbl, kws in (rules.get(key) or {}).items():
            ws_cr.append([rtype, lbl, ", ".join(kws)])

    # 3. Brand Mapping
    ws_bm = wb.create_sheet("Brand Mapping")
    _style_header(ws_bm, ["platform", "raw_brand_or_token", "canonical_brand", "notes", "updated_by"])
    bm_df = repo.query_df(
        "SELECT platform, target_key, override_value, notes, updated_by FROM manual_mapping WHERE mapping_type = 'brand_alias'"
    )
    for r in bm_df.iter_rows():
        ws_bm.append(list(r))

    # 4. Product Mapping
    ws_pm = wb.create_sheet("Product Mapping")
    _style_header(
        ws_pm,
        [
            "product_key", "product_name", "current_brand", "current_family", "current_segment",
            "current_type", "current_comparable_group", "current_relevance",
            "override_brand", "override_product_family", "override_segment",
            "override_product_type", "override_pack_size_value", "override_pack_size_unit",
            "override_comparable_group", "override_relevance_status", "notes",
        ],
    )
    pm_df = repo.query_df(
        """
        SELECT product_key, product_name, brand, product_family, segment, product_type,
               comparable_group, relevance_status
        FROM product_master
        ORDER BY is_manual_locked DESC, last_seen_at DESC
        LIMIT 500
        """
    )
    for r in pm_df.iter_rows(named=True):
        ws_pm.append([
            r["product_key"], r["product_name"], r["brand"], r["product_family"],
            r["segment"], r["product_type"], r["comparable_group"] or "", r["relevance_status"] or "relevant",
            "", "", "", "", "", "", "", "", "",
        ])

    # 5. Manual Corrections
    ws_mc = wb.create_sheet("Manual Corrections")
    _style_header(ws_mc, ["mapping_type", "platform", "target_key", "field_name", "override_value", "notes", "updated_by"])
    mc_df = repo.query_df(
        """
        SELECT mapping_type, platform, target_key, field_name, override_value, notes, updated_by
        FROM manual_mapping
        WHERE mapping_type IN ('product_mapping', 'manual_correction')
        """
    )
    for r in mc_df.iter_rows():
        ws_mc.append(list(r))

    # 6. Manual Promotions
    ws_mp = wb.create_sheet("Manual Promotions")
    _style_header(ws_mp, ["product_key", "manual_voucher_input", "manual_purchase_conditions", "notes"])
    mp_df = repo.query_df(
        """
        SELECT DISTINCT product_key, manual_voucher_input, manual_purchase_conditions, '' AS notes
        FROM promotion_history
        WHERE manual_voucher_input IS NOT NULL OR manual_purchase_conditions IS NOT NULL
        LIMIT 500
        """
    )
    for r in mp_df.iter_rows():
        ws_mp.append(list(r))

    # 7. Exception Review
    ws_er = wb.create_sheet("Exception Review")
    _style_header(
        ws_er,
        ["exception_id", "platform", "product_key", "rule_code", "severity", "field_name", "observed_value", "message", "status", "resolution_note"],
    )
    er_df = repo.query_df(
        """
        SELECT exception_id, platform, product_key, rule_code, severity, field_name, observed_value, message, status, resolution_note
        FROM exception_queue
        ORDER BY CASE severity WHEN 'HIGH' THEN 1 WHEN 'MEDIUM' THEN 2 ELSE 3 END, created_at DESC
        LIMIT 1000
        """
    )
    for r in er_df.iter_rows():
        ws_er.append(list(r))

    # 8. Category Master (Official Shopee Taxonomy + Addlivetag Reconciliation)
    ws_cm = wb.create_sheet("Category Master")
    _style_header(
        ws_cm,
        ["category_id", "category_name", "level", "parent_id", "is_leaf", "path_names", "reconciliation_status", "product_evidence_count"],
    )
    cm_df = repo.query_df(
        """
        SELECT o.category_id, o.category_name, o.level, o.parent_id, o.is_leaf, o.path_names,
               COALESCE(cr.reconciliation_status, 'NOT_YET_OBSERVED') AS reconciliation_status,
               COALESCE(cr.product_evidence_count, 0) AS product_evidence_count
        FROM official_category_master o
        LEFT JOIN category_reconciliation cr ON o.category_id = cr.official_category_id
        ORDER BY o.level, o.category_id
        """
    )
    for r in cm_df.iter_rows():
        ws_cm.append(list(r))

    wb.save(path)
    return path
