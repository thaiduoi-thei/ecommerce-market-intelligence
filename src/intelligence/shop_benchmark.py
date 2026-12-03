"""Shop & SKU Price Benchmarking Engine (Staged Matching, Bounded Competitor Discovery, Reliability)."""

from __future__ import annotations

import re
from typing import Any

import polars as pl

from src.collectors.shopee_addlivetag import AddlivetagShopeeCollector
from src.config import ADDLIVETAG_API_KEY, ResearchConfig
from src.db.repository import MarketRepository
from src.intelligence.product_intel import enrich_product_intelligence

_SHOP_URL_ID_RE = re.compile(r"shopee\.vn/(?:shop/|product/)(\d+)")
_SHOP_URL_USER_RE = re.compile(r"shopee\.vn/([A-Za-z0-9_.-]+)")


def parse_shop_input(raw_input: str) -> dict[str, str]:
    """Parse Shopee shop URL, username, or numeric shop ID."""
    s = (raw_input or "").strip()
    if not s:
        return {"type": "empty", "value": ""}
    if s.isdigit():
        return {"type": "shop_id", "value": s}
    m_id = _SHOP_URL_ID_RE.search(s)
    if m_id:
        return {"type": "shop_id", "value": m_id.group(1)}
    m_user = _SHOP_URL_USER_RE.search(s)
    if m_user:
        return {"type": "username", "value": m_user.group(1)}
    return {"type": "username", "value": s}


def resolve_shop_identity(
    repo: MarketRepository,
    raw_input: str,
    allow_live_probe: bool = True,
) -> dict[str, Any]:
    """Resolve shop URL / username / ID into canonical shop_id + shop_name using DB first, then bounded live probe."""
    parsed = parse_shop_input(raw_input)
    if parsed["type"] == "empty":
        return {"resolved": False, "reason": "Empty shop input"}

    if parsed["type"] == "shop_id":
        sid = parsed["value"]
        df = repo.query_df("SELECT shop_id, shop_name FROM seller_master WHERE shop_id = ? LIMIT 1", [sid])
        if not df.is_empty():
            cnt = int(repo.query_df("SELECT COUNT(*) FROM product_master WHERE shop_id = ?", [sid]).item(0, 0))
            return {
                "resolved": True,
                "shop_id": sid,
                "shop_name": df.item(0, "shop_name") or sid,
                "resolution_method": "seller_master_exact_id",
                "observed_listings": cnt,
                "verified_total_shop_catalog": None,
                "coverage_note": "Observed/cached listings only; Shopee storefront requires login and Addlivetag has no complete shop-catalog endpoint.",
            }
        return {
            "resolved": True,
            "shop_id": sid,
            "shop_name": sid,
            "resolution_method": "parsed_shop_id_not_in_db",
            "observed_listings": 0,
            "verified_total_shop_catalog": None,
            "coverage_note": "Shop ID parsed but 0 observed listings in DB; import product URLs or Excel catalog as fallback.",
        }

    uname = parsed["value"]
    # 1. Check saved shop benchmark profiles first (exact input or parsed username)
    prof_df = repo.query_df(
        "SELECT target_shop_id, target_shop_name FROM shop_benchmark_profile "
        "WHERE LOWER(target_shop_input) = LOWER(?) OR LOWER(target_shop_input) LIKE LOWER(?) LIMIT 1",
        [raw_input.strip(), f"%/{uname}%"],
    )
    if not prof_df.is_empty():
        sid = str(prof_df.item(0, "target_shop_id"))
        sname = str(prof_df.item(0, "target_shop_name") or sid)
        cnt = int(repo.query_df("SELECT COUNT(*) FROM product_master WHERE shop_id = ?", [sid]).item(0, 0))
        return {
            "resolved": True,
            "shop_id": sid,
            "shop_name": sname,
            "resolution_method": "saved_profile_match",
            "observed_listings": cnt,
            "verified_total_shop_catalog": None,
            "coverage_note": "Observed/cached listings only; Addlivetag does not expose complete shop catalogs.",
        }

    # 2. Check seller_master by substring or tokenized words (e.g. nexgard_frontline_vn -> nexgard, frontline)
    df = repo.query_df(
        "SELECT shop_id, shop_name FROM seller_master WHERE LOWER(shop_name) LIKE LOWER(?) LIMIT 5",
        [f"%{uname}%"],
    )
    tokens = [t for t in re.split(r"[_\-\s\.]+", uname.lower()) if len(t) >= 3 and t not in {"vn", "official", "store", "shop"}]
    if df.is_empty() and tokens:
        all_sellers = repo.query_df("SELECT shop_id, shop_name FROM seller_master")
        for s_row in all_sellers.iter_rows(named=True):
            sname_low = str(s_row.get("shop_name") or "").lower()
            if all(tok in sname_low for tok in tokens):
                df = pl.DataFrame([s_row])
                break
    if not df.is_empty():
        sid = str(df.item(0, "shop_id"))
        sname = str(df.item(0, "shop_name"))
        cnt = int(repo.query_df("SELECT COUNT(*) FROM product_master WHERE shop_id = ?", [sid]).item(0, 0))
        return {
            "resolved": True,
            "shop_id": sid,
            "shop_name": sname,
            "resolution_method": "seller_master_name_match",
            "observed_listings": cnt,
            "verified_total_shop_catalog": None,
            "coverage_note": "Observed/cached listings only; Shopee storefront requires login.",
        }

    if allow_live_probe and ADDLIVETAG_API_KEY:
        probe_q = " ".join(tokens) if tokens else uname
        try:
            collector = AddlivetagShopeeCollector()
            payload, _ = collector._request_json(
                "GET",
                "search/market.php",
                run_id="shop_probe",
                tag=f"shop_{uname[:12]}",
                params={"q": probe_q, "limit": 20, "offset": 0},
            )
            prods = payload.get("products") or []
            for p in prods:
                sname = str(p.get("shopName") or "")
                sname_low = sname.lower()
                if uname.lower() in sname_low or (tokens and all(tok in sname_low for tok in tokens)):
                    return {
                        "resolved": True,
                        "shop_id": str(p.get("shopId")),
                        "shop_name": sname,
                        "resolution_method": "addlivetag_live_keyword_probe",
                        "observed_listings": sum(1 for x in prods if str(x.get("shopId")) == str(p.get("shopId"))),
                        "verified_total_shop_catalog": None,
                        "coverage_note": "Discovered via bounded Addlivetag keyword probe (max 20); NOT complete shop catalog.",
                    }
        except Exception as exc:
            return {"resolved": False, "reason": f"Live shop probe failed: {exc}"}

    return {"resolved": False, "reason": f"Could not resolve '{raw_input}' in observed sellers or live probe."}


def _token_jaccard(a: str, b: str) -> float:
    ta = set(re.findall(r"[a-z0-9àáạảãâầấậẩẫăằắặẳẵèéẹẻẽêềếệểễìíịỉĩòóọỏõôồốộổỗơờớợởỡùúụủũưừứựửữỳýỵỷỹđ]+", a.lower()))
    tb = set(re.findall(r"[a-z0-9àáạảãâầấậẩẫăằắặẳẵèéẹẻẽêềếệểễìíịỉĩòóọỏõôồốộổỗơờớợởỡùúụủũưừứựửữỳýỵỷỹđ]+", b.lower()))
    if not ta or not tb:
        return 0.0
    return len(ta & tb) / len(ta | tb)


def discover_competitors_for_unmatched(
    repo: MarketRepository,
    unmatched_df: pl.DataFrame,
    target_shop_id: str,
    max_queries: int = 5,
    per_query_limit: int = 30,
) -> dict[str, Any]:
    """
    Bounded competitor discovery for unmatched target products.
    Generates product-specific search queries, reuses cache, deduplicates, and upserts new competitors.
    """
    if unmatched_df.is_empty() or not ADDLIVETAG_API_KEY:
        return {"queries_run": 0, "requests_used": 0, "new_competitors_discovered": 0, "queries": []}

    collector = AddlivetagShopeeCollector()
    seen_queries: set[str] = set()
    queries_to_run: list[tuple[str, str]] = []

    for r in unmatched_df.iter_rows(named=True):
        pname = str(r.get("product_name") or "")
        brand = str(r.get("brand") or "")
        cat_id = str(r.get("cat_id") or "")
        tokens = [t for t in re.split(r"[\s,\-\(\)\[\]/]+", pname) if len(t) > 1][:6]
        if brand != "Unclassified" and brand.lower() not in " ".join(tokens[:4]).lower():
            q = f"{brand} {' '.join(tokens[:3])}".strip()
        else:
            q = " ".join(tokens[:4]).strip()
        q = q[:80].strip()
        if q and q.lower() not in seen_queries:
            seen_queries.add(q.lower())
            queries_to_run.append((q, cat_id))
        if len(queries_to_run) >= max_queries:
            break

    discovered: dict[str, dict[str, Any]] = {}
    requests_used = 0
    for idx, (q, cat_id) in enumerate(queries_to_run):
        params: dict[str, Any] = {"q": q, "limit": per_query_limit, "offset": 0}
        if cat_id:
            params["cat_id"] = cat_id
        try:
            payload, _ = collector._request_json(
                "GET", "search/market.php", run_id="comp_discovery", tag=f"disc_{idx}", params=params, use_cache=True
            )
            requests_used += 1
            for p in payload.get("products") or []:
                sid = str(p.get("shopId") or "")
                iid = str(p.get("itemId") or "")
                if not sid or not iid or sid == str(target_shop_id):
                    continue
                key = f"shopee_vn:{sid}:{iid}"
                discovered[key] = {
                    "platform": "shopee_vn",
                    "shop_id": sid,
                    "item_id": iid,
                    "variant_id": "DEFAULT",
                    "product_name": str(p.get("productName") or ""),
                    "shop_name": str(p.get("shopName") or ""),
                    "cat_id": str(p.get("catId") or cat_id or ""),
                    "category_name": "",
                    "listing_price": float(p.get("price") or 0.0),
                    "original_price": None,
                    "price_min": float(p.get("priceMin") or p.get("price") or 0.0),
                    "price_max": float(p.get("priceMax") or p.get("price") or 0.0),
                    "price_cv": float(p.get("priceCv") or 0.0),
                    "days_tracked": int(p.get("daysTracked") or 0),
                    "product_link": str(p.get("productLink") or ""),
                    "image_url": str(p.get("imageUrl") or ""),
                    "rating": float(p["rating"]) if p.get("rating") is not None else None,
                    "data_source": "comp_discovery_api",
                    "freshness_at": "2026-12-02",
                }
        except Exception:
            continue

    upserted = 0
    if discovered:
        new_df = pl.DataFrame(list(discovered.values()))
        enrich_cfg = repo.get_active_research_config("NEXGARD_FRONTLINE_VN") or repo.get_active_research_config() or ResearchConfig()
        enriched = enrich_product_intelligence(new_df, enrich_cfg)
        snaps = enriched.with_columns([
            (pl.lit("comp_disc:") + pl.col("variant_key")).alias("snapshot_id"),
            pl.lit("comp_discovery").alias("run_id"),
            pl.lit(None, dtype=pl.Float64).alias("discount_pct"),
            pl.lit("VND").alias("currency"),
        ])

        def _write_disc() -> int:
            repo.upsert_sellers(enriched)
            cnt = repo.upsert_products(enriched)
            repo.upsert_variants(enriched)
            repo.insert_price_snapshots(snaps)
            return cnt

        upserted = repo.run_write_with_retry(_write_disc)

    return {
        "queries_run": len(queries_to_run),
        "requests_used": requests_used,
        "new_competitors_discovered": upserted,
        "queries": [q for q, _ in queries_to_run],
    }


def compute_shop_benchmarks(
    master_df: pl.DataFrame,
    target_shop_id: str,
    matching_mode: str = "Exact Product Match",
    competitor_scope: str = "All Observed Sellers",
    selected_competitor_ids: list[str] | None = None,
    min_matched_threshold: int = 3,
    min_coverage_pct: float = 15.0,
) -> tuple[pl.DataFrame, dict[str, Any], pl.DataFrame]:
    """
    Staged matching & commercial benchmark computation:
    - Stage 1: Exact canonical_product_id / gtin_barcode match
    - Stage 2: Strict normalized attribute match (brand + comparable_group)
    - Stage 3: Fuzzy title similarity -> candidates_df ONLY (never counted as verified exact match!)
    Returns (benchmark_df, summary_dict, fuzzy_candidates_df).
    """
    empty_cand = pl.DataFrame(schema={
        "target_product_key": pl.Utf8, "target_product_name": pl.Utf8,
        "candidate_product_key": pl.Utf8, "candidate_shop_name": pl.Utf8,
        "candidate_product_name": pl.Utf8, "candidate_price": pl.Float64,
        "title_similarity": pl.Float64, "review_status": pl.Utf8,
    })
    if master_df.is_empty():
        return pl.DataFrame(), {
            "matched_products": 0, "total_target_products": 0, "matching_coverage_pct": 0.0,
            "conclusion_reliable": False, "reliability_reason": "No products available.",
        }, empty_cand

    target_df = master_df.filter(
        (pl.col("shop_id") == str(target_shop_id))
        & (pl.col("listing_price") > 0)
        & (pl.col("listing_category").fill_null("COMMERCIAL_SINGLE") != "GWP_NON_SALE")
    ) if "listing_category" in master_df.columns else master_df.filter((pl.col("shop_id") == str(target_shop_id)) & (pl.col("listing_price") > 0))
    if target_df.is_empty():
        return pl.DataFrame(), {
            "matched_products": 0, "total_target_products": 0, "matching_coverage_pct": 0.0,
            "conclusion_reliable": False, "reliability_reason": "No listings found for target shop.",
        }, empty_cand

    comp_pool = master_df.filter(
        (pl.col("shop_id") != str(target_shop_id))
        & (pl.col("listing_price") > 0)
        & (pl.col("relevance_status").fill_null("relevant") == "relevant")
    )
    if competitor_scope == "Official Mall Only":
        comp_pool = comp_pool.filter(pl.col("seller_type") == "official_or_brand_store")
    elif competitor_scope == "Selected Competitor Shops" and selected_competitor_ids:
        comp_pool = comp_pool.filter(pl.col("shop_id").is_in([str(s) for s in selected_competitor_ids]))

    rows_out: list[dict[str, Any]] = []
    fuzzy_candidates: list[dict[str, Any]] = []
    unmatched_reasons: dict[str, int] = {}

    for t in target_df.iter_rows(named=True):
        t_price = float(t["listing_price"])
        t_unit = t.get("unit_price_vnd")
        t_brand = str(t.get("brand") or "Unclassified")
        t_ptype = str(t.get("product_type") or "")
        t_group = str(t.get("comparable_group") or "")
        t_pack_val = t.get("pack_size_value")
        t_pack_unit = t.get("pack_size_unit")
        t_canon = t.get("canonical_product_id")
        t_gtin = t.get("gtin_barcode")

        matches = pl.DataFrame()
        confidence = "NO_MATCH"
        match_stage = "UNMATCHED"
        evidence = ""
        unmatched_reason = ""

        if matching_mode == "Exact Product Match":
            t_animal = t.get("target_animal")
            t_weight = t.get("weight_range")
            t_strength = t.get("strength_dosage")
            t_lcat = t.get("listing_category") or "COMMERCIAL_SINGLE"
            # Enforce critical attributes before allowing exact match
            if t_brand == "Unclassified" or t_pack_val is None or not t_animal:
                unmatched_reason = "REVIEW_REQUIRED_MISSING_ATTRS"
                confidence = "REVIEW_REQUIRED"
                missing_list = [k for k, v in {
                    "brand": t_brand != "Unclassified",
                    "pack_size": t_pack_val is not None,
                    "target_animal": bool(t_animal),
                }.items() if not v]
                evidence = f"REVIEW_REQUIRED: missing {', '.join(missing_list)}"
            else:
                strict_pool = comp_pool.filter(pl.col("target_animal") == t_animal)
                if "listing_category" in strict_pool.columns:
                    strict_pool = strict_pool.filter(pl.col("listing_category").fill_null("COMMERCIAL_SINGLE") == t_lcat)
                if t_weight and "weight_range" in strict_pool.columns:
                    strict_pool = strict_pool.filter(pl.col("weight_range") == t_weight)
                if t_strength and "strength_dosage" in strict_pool.columns:
                    strict_pool = strict_pool.filter(pl.col("strength_dosage") == t_strength)

                # Stage 1: Exact identifier (GTIN or Canonical ID)
                if t_gtin and "gtin_barcode" in strict_pool.columns:
                    matches = strict_pool.filter(pl.col("gtin_barcode") == t_gtin)
                    if not matches.is_empty():
                        confidence, match_stage = "HIGH", "STAGE1_GTIN"
                        evidence = f"Exact GTIN={t_gtin}"

                if matches.is_empty() and t_canon and "canonical_product_id" in strict_pool.columns:
                    matches = strict_pool.filter(pl.col("canonical_product_id") == t_canon)
                    if not matches.is_empty():
                        confidence, match_stage = "HIGH", "STAGE1_CANONICAL_ID"
                        evidence = f"Canonical={t_canon}"

                # Stage 2: Strict normalized attribute matching
                if matches.is_empty():
                    matches = strict_pool.filter((pl.col("brand") == t_brand) & (pl.col("comparable_group") == t_group))
                    if not matches.is_empty():
                        confidence, match_stage = "HIGH", "STAGE2_STRICT_ATTRS"
                        evidence = f"Exact brand={t_brand} & group={t_group}"

            # Stage 3: Fuzzy candidate generation ONLY (never counted as verified exact match!)
            if matches.is_empty():
                if not unmatched_reason:
                    unmatched_reason = "NO_OBSERVED_COMPETITOR"
                    evidence = f"No exact competitor match for {t_brand} | {t_group}"

                # Generate top fuzzy candidates for manual review (pre-filtered by brand or product_type for speed)
                best_cands = []
                cand_pool = comp_pool.filter(
                    (pl.col("brand") == t_brand) | (pl.col("product_type") == t_ptype)
                ) if (t_brand != "Unclassified" or t_ptype) else comp_pool
                for c in cand_pool.iter_rows(named=True):
                    sim = _token_jaccard(str(t["product_name"]), str(c["product_name"]))
                    if sim >= 0.45:
                        best_cands.append((sim, c))
                best_cands.sort(key=lambda x: x[0], reverse=True)
                for sim, c in best_cands[:3]:
                    fuzzy_candidates.append({
                        "target_product_key": t["product_key"],
                        "target_product_name": t["product_name"],
                        "candidate_product_key": c["product_key"],
                        "candidate_shop_name": str(c.get("shop_name") or ""),
                        "candidate_product_name": c["product_name"],
                        "candidate_price": float(c["listing_price"]),
                        "title_similarity": round(sim, 3),
                        "review_status": "CANDIDATE_REVIEW_NEEDED",
                    })
                unmatched_reasons[unmatched_reason] = unmatched_reasons.get(unmatched_reason, 0) + 1

        elif matching_mode == "Normalized Unit Price Comparison":
            if t_unit is None or not t_pack_unit:
                confidence, unmatched_reason = "AMBIGUOUS_EXCLUDED", "MISSING_UNIT_PRICE"
                evidence = "Excluded: missing normalized unit price"
                unmatched_reasons[unmatched_reason] = unmatched_reasons.get(unmatched_reason, 0) + 1
            else:
                matches = comp_pool.filter(
                    (pl.col("product_type") == t_ptype)
                    & (pl.col("pack_size_unit") == t_pack_unit)
                    & (pl.col("unit_price_vnd").is_not_null())
                )
                if not matches.is_empty():
                    confidence, match_stage = "MEDIUM", "UNIT_PRICE_NORM"
                    evidence = f"Unit comparison: type={t_ptype}, unit={t_pack_unit}"
                else:
                    unmatched_reason = "NO_OBSERVED_COMPETITOR"
                    unmatched_reasons[unmatched_reason] = unmatched_reasons.get(unmatched_reason, 0) + 1
        else:
            matches = comp_pool.filter(pl.col("product_type") == t_ptype)
            if not matches.is_empty():
                confidence, match_stage = "LOW_ALTERNATIVE", "ALTERNATIVE_TYPE"
                evidence = f"Alternative benchmark: type={t_ptype}"
            else:
                unmatched_reason = "NO_OBSERVED_COMPETITOR"
                unmatched_reasons[unmatched_reason] = unmatched_reasons.get(unmatched_reason, 0) + 1

        if matches.is_empty():
            rows_out.append({
                "product_key": t["product_key"],
                "product_name": t["product_name"],
                "brand": t_brand,
                "product_type": t_ptype,
                "canonical_product_id": t_canon,
                "variant_id": t.get("variant_id") or "DEFAULT",
                "sku_price_verified": False,
                "matching_mode": matching_mode,
                "match_stage": match_stage,
                "match_confidence": confidence,
                "unmatched_reason": unmatched_reason,
                "match_evidence": evidence,
                "target_price": t_price,
                "target_unit_price": t_unit,
                "comp_shop_name": "No Verified Match",
                "comp_product_name": "",
                "comp_selling_price": None,
                "comp_product_link": "",
                "comp_seller_count": 0,
                "comp_min_price": None,
                "comp_median_price": None,
                "comp_max_price": None,
                "price_gap_vnd": None,
                "price_gap_pct": None,
                "price_index": None,
                "price_rank": None,
                "price_percentile": None,
                "alert_flag": "UNMATCHED",
                "freshness_at": str(t.get("freshness_at") or ""),
            })
            continue

        use_unit = matching_mode == "Normalized Unit Price Comparison"
        comp_vals = matches["unit_price_vnd"].to_list() if use_unit else matches["listing_price"].to_list()
        t_metric = float(t_unit) if use_unit else t_price
        c_min = float(min(comp_vals))
        c_max = float(max(comp_vals))
        c_med = float(matches["unit_price_vnd"].median() if use_unit else matches["listing_price"].median())
        rep_row = matches.sort("listing_price").row(0, named=True)
        gap_vnd = round(t_metric - c_med, 2)
        gap_pct = round((t_metric - c_med) / c_med * 100.0, 2) if c_med > 0 else None
        p_idx = round(t_metric / c_med * 100.0, 1) if c_med > 0 else None
        rank = 1 + sum(1 for v in comp_vals if v < t_metric)
        pct_rank = round((rank - 1) / max(len(comp_vals), 1) * 100.0, 1)
        alert = "OVERPRICED_>15%" if (gap_pct is not None and gap_pct > 15.0) else ("UNDERCUT_<-15%" if (gap_pct is not None and gap_pct < -15.0) else "COMPETITIVE")

        rows_out.append({
            "product_key": t["product_key"],
            "product_name": t["product_name"],
            "brand": t_brand,
            "product_type": t_ptype,
            "canonical_product_id": t_canon,
            "variant_id": t.get("variant_id") or "DEFAULT",
            "sku_price_verified": False,
            "matching_mode": matching_mode,
            "match_stage": match_stage,
            "match_confidence": confidence,
            "unmatched_reason": "",
            "match_evidence": evidence,
            "target_price": t_price,
            "target_unit_price": t_unit,
            "comp_shop_name": str(rep_row.get("shop_name") or rep_row.get("shop_id") or "Competitor"),
            "comp_product_name": str(rep_row.get("product_name") or ""),
            "comp_selling_price": float(rep_row.get("listing_price") or c_med),
            "comp_product_link": str(rep_row.get("product_link") or ""),
            "comp_seller_count": int(matches["shop_id"].n_unique()),
            "comp_min_price": round(c_min, 2),
            "comp_median_price": round(c_med, 2),
            "comp_max_price": round(c_max, 2),
            "price_gap_vnd": gap_vnd,
            "price_gap_pct": gap_pct,
            "price_index": p_idx,
            "price_rank": rank,
            "price_percentile": pct_rank,
            "alert_flag": alert,
            "freshness_at": str(t.get("freshness_at") or ""),
        })

    bench_df = pl.DataFrame(
        rows_out,
        schema_overrides={
            "canonical_product_id": pl.Utf8,
            "target_unit_price": pl.Float64,
            "comp_selling_price": pl.Float64,
            "comp_min_price": pl.Float64,
            "comp_median_price": pl.Float64,
            "comp_max_price": pl.Float64,
            "price_gap_vnd": pl.Float64,
            "price_gap_pct": pl.Float64,
            "price_index": pl.Float64,
            "price_rank": pl.Int64,
            "price_percentile": pl.Float64,
        },
    )
    matched_df = bench_df.filter(pl.col("comp_seller_count") > 0)
    # Prevent double counting duplicate target listings sharing the same canonical_product_id
    def _count_unique_canonical(frame: pl.DataFrame) -> int:
        if frame.is_empty():
            return 0
        if "canonical_product_id" in frame.columns:
            non_null = frame.filter(pl.col("canonical_product_id").is_not_null())
            null_c = frame.filter(pl.col("canonical_product_id").is_null())
            return int(non_null["canonical_product_id"].n_unique() + null_c.height)
        return frame.height

    unique_matched_cnt = _count_unique_canonical(matched_df)
    unique_target_cnt = _count_unique_canonical(bench_df)
    cov_pct = round(unique_matched_cnt / max(unique_target_cnt, 1) * 100.0, 1)
    listing_cov_pct = round(matched_df.height / max(bench_df.height, 1) * 100.0, 1)
    reliable = (unique_matched_cnt >= min_matched_threshold) and (cov_pct >= min_coverage_pct)
    rel_reason = (
        f"Reliable sample: {unique_matched_cnt}/{unique_target_cnt} unique canonical matches ({cov_pct}%)"
        if reliable
        else f"Insufficient sample coverage ({unique_matched_cnt}/{unique_target_cnt} unique matched < {min_matched_threshold} or {cov_pct}% < {min_coverage_pct}%): shop-wide positioning suppressed."
    )

    cand_df = pl.DataFrame(fuzzy_candidates) if fuzzy_candidates else empty_cand
    summary = {
        "total_target_products": bench_df.height,
        "unique_target_products": unique_target_cnt,
        "matched_products": unique_matched_cnt,
        "matched_listing_rows": matched_df.height,
        "matching_coverage_pct": cov_pct,
        "listing_coverage_pct": listing_cov_pct,
        "avg_price_index": round(float(matched_df["price_index"].mean()), 1) if (reliable and not matched_df.is_empty()) else None,
        "overpriced_count": bench_df.filter(pl.col("alert_flag") == "OVERPRICED_>15%").height,
        "competitive_count": bench_df.filter(pl.col("alert_flag") == "COMPETITIVE").height,
        "undercut_count": bench_df.filter(pl.col("alert_flag") == "UNDERCUT_<-15%").height,
        "unmatched_reasons": unmatched_reasons,
        "fuzzy_candidates_count": cand_df.height,
        "conclusion_reliable": reliable,
        "reliability_reason": rel_reason,
    }
    return bench_df, summary, cand_df


def get_competitor_pairs_for_product(
    master_df: pl.DataFrame,
    target_product_key: str,
    target_shop_id: str,
    matching_mode: str = "Exact Product Match",
) -> pl.DataFrame:
    """Return verified matched competitor listings (shop, product, price, gap, URL) for a single target product."""
    if master_df.is_empty():
        return pl.DataFrame()
    t_rows = master_df.filter(pl.col("product_key") == target_product_key)
    if t_rows.is_empty():
        return pl.DataFrame()
    t = t_rows.row(0, named=True)
    comp_pool = master_df.filter(
        (pl.col("shop_id") != str(target_shop_id))
        & (pl.col("listing_price") > 0)
        & (pl.col("relevance_status").fill_null("relevant") == "relevant")
    )
    if comp_pool.is_empty():
        return pl.DataFrame()

    t_brand = str(t.get("brand") or "Unclassified")
    t_group = str(t.get("comparable_group") or "")
    t_canon = t.get("canonical_product_id")
    t_gtin = t.get("gtin_barcode")
    t_ptype = str(t.get("product_type") or "")
    t_pack_val = t.get("pack_size_value")
    t_animal = t.get("target_animal")

    matches = pl.DataFrame()
    if matching_mode == "Exact Product Match":
        if t_brand == "Unclassified" or t_pack_val is None or not t_animal:
            return pl.DataFrame()
        t_weight = t.get("weight_range")
        t_strength = t.get("strength_dosage")
        t_lcat = t.get("listing_category") or "COMMERCIAL_SINGLE"
        strict_pool = comp_pool.filter(pl.col("target_animal") == t_animal)
        if "listing_category" in strict_pool.columns:
            strict_pool = strict_pool.filter(pl.col("listing_category").fill_null("COMMERCIAL_SINGLE") == t_lcat)
        if t_weight and "weight_range" in strict_pool.columns:
            strict_pool = strict_pool.filter(pl.col("weight_range") == t_weight)
        if t_strength and "strength_dosage" in strict_pool.columns:
            strict_pool = strict_pool.filter(pl.col("strength_dosage") == t_strength)
        if t_gtin and "gtin_barcode" in strict_pool.columns:
            matches = strict_pool.filter(pl.col("gtin_barcode") == t_gtin)
        if matches.is_empty() and t_canon and "canonical_product_id" in strict_pool.columns:
            matches = strict_pool.filter(pl.col("canonical_product_id") == t_canon)
        if matches.is_empty() and t_group:
            matches = strict_pool.filter((pl.col("brand") == t_brand) & (pl.col("comparable_group") == t_group))
    elif matching_mode == "Alternative Product Benchmark" and t_ptype:
        matches = comp_pool.filter(pl.col("product_type") == t_ptype)

    if matches.is_empty():
        return pl.DataFrame()

    matches = matches.unique(subset=["product_key"])
    t_price = float(t["listing_price"])
    return matches.with_columns([
        (pl.lit(t_price) - pl.col("listing_price")).round(0).alias("price_gap_vnd"),
        ((pl.lit(t_price) - pl.col("listing_price")) / pl.col("listing_price") * 100.0).round(2).alias("price_gap_pct"),
        (pl.lit(t_price) / pl.col("listing_price") * 100.0).round(1).alias("price_index"),
    ]).select([
        "product_key", "shop_name", "product_name", "listing_price",
        "price_gap_vnd", "price_gap_pct", "price_index", "freshness_at", "product_link",
    ]).sort("listing_price")


def classify_seller_tier(seller_type: str | None, shop_name: str | None, is_verified_dist: bool = False) -> str:
    """Classify seller into OFFICIAL, VERIFIED_DISTRIBUTOR, UNVERIFIED_RESELLER, or UNKNOWN_SELLER."""
    if is_verified_dist:
        return "VERIFIED_DISTRIBUTOR"
    st_low = (seller_type or "").lower()
    sn_low = (shop_name or "").lower()
    if st_low == "official_or_brand_store" or any(k in sn_low for k in ("official", "mall", "flagship", "chính hãng")):
        return "OFFICIAL"
    if sn_low:
        return "UNVERIFIED_RESELLER"
    return "UNKNOWN_SELLER"


def get_relevant_competitors_for_product(
    master_df: pl.DataFrame,
    target_product_key: str,
    include_category_related: bool = False,
) -> pl.DataFrame:
    """
    Smart competitor matching for Price Tracking & Benchmarking.
    Classifies candidates into EXACT_MATCH, COMPARABLE_PRODUCT, CATEGORY_RELATED, or UNRELATED.
    Excludes UNRELATED items (e.g., pate, cat food, cat litter) from default results.
    """
    cols = [
        "product_key", "shop_id", "shop_name", "seller_tier", "brand", "product_type",
        "product_name", "target_animal", "weight_range", "pack_size_value", "pack_size_unit",
        "listing_price", "unit_price_vnd", "price_gap_pct", "match_tier", "confidence_score",
        "matching_reason", "freshness_at", "product_link",
    ]
    if master_df.is_empty():
        return pl.DataFrame(schema={c: pl.Utf8 for c in cols})

    t_rows = master_df.filter(pl.col("product_key") == target_product_key)
    if t_rows.is_empty():
        return pl.DataFrame(schema={c: pl.Utf8 for c in cols})
    t = t_rows.row(0, named=True)
    t_sid = str(t.get("shop_id") or "")
    t_brand = str(t.get("brand") or "Unclassified")
    t_ptype = str(t.get("product_type") or "")
    t_cat = str(t.get("category_name") or "")
    t_animal = str(t.get("target_animal") or "")
    t_weight = str(t.get("weight_range") or "")
    t_group = str(t.get("comparable_group") or "")
    t_canon = str(t.get("canonical_product_id") or "")
    t_pack_v = t.get("pack_size_value")
    t_pack_u = str(t.get("pack_size_unit") or "")
    t_lcat = str(t.get("listing_category") or "COMMERCIAL_SINGLE")
    t_price = float(t.get("listing_price") or 0.0)
    t_name = str(t.get("product_name") or "")

    pool = master_df.filter(
        (pl.col("product_key") != target_product_key)
        & (pl.col("listing_price") > 0)
        & (pl.col("relevance_status").fill_null("relevant") == "relevant")
    )
    if "listing_category" in pool.columns:
        pool = pool.filter(pl.col("listing_category").fill_null("COMMERCIAL_SINGLE") != "GWP_NON_SALE")

    # Pre-filter pool to same brand or same product_type/category to avoid scanning unrelated items
    if t_brand != "Unclassified":
        pool = pool.filter(
            (pl.col("brand") == t_brand)
            | ((pl.col("product_type") == t_ptype) & (pl.col("product_type") != ""))
            | ((pl.col("category_name") == t_cat) & (pl.col("category_name") != ""))
        )

    out_rows: list[dict[str, Any]] = []
    for c in pool.iter_rows(named=True):
        c_brand = str(c.get("brand") or "Unclassified")
        c_ptype = str(c.get("product_type") or "")
        c_animal = str(c.get("target_animal") or "")
        c_weight = str(c.get("weight_range") or "")
        c_group = str(c.get("comparable_group") or "")
        c_canon = str(c.get("canonical_product_id") or "")
        c_pack_v = c.get("pack_size_value")
        c_pack_u = str(c.get("pack_size_unit") or "")
        c_lcat = str(c.get("listing_category") or "COMMERCIAL_SINGLE")
        c_price = float(c.get("listing_price") or 0.0)
        c_name = str(c.get("product_name") or "")

        # Exclude opposite species when both are known
        if t_animal and c_animal and t_animal != c_animal and " &" not in t_animal and " &" not in c_animal:
            continue

        sim = _token_jaccard(t_name, c_name)
        tier = "UNRELATED"
        conf = 0.0
        reason = ""

        is_exact_id = (t_canon and c_canon and t_canon == c_canon) or (
            t_brand != "Unclassified" and t_brand == c_brand and t_group and t_group == c_group
        )
        if (
            is_exact_id
            and t_brand != "Unclassified"
            and t_pack_v is not None
            and c_pack_v is not None
            and t_pack_v == c_pack_v
            and t_pack_u == c_pack_u
            and (not t_animal or not c_animal or t_animal == c_animal)
            and (not t_weight or not c_weight or t_weight == c_weight)
            and t_lcat == c_lcat
        ):
            tier = "EXACT_MATCH"
            conf = 0.96
            reason = f"Exact {t_brand} | {c_pack_v:g}{c_pack_u}" + (f" | {t_weight}" if t_weight else "")
        elif t_brand != "Unclassified" and c_brand == t_brand and sim >= 0.30:
            tier = "SAME_BRAND_DIFF_PRODUCT"
            conf = round(min(0.85, 0.55 + sim * 0.4), 2)
            reason = f"Same brand {t_brand}, different spec/pack/variant (sim {sim:.2f})"
        elif include_category_related and t_ptype and c_ptype == t_ptype and sim >= 0.40 and (
            t_pack_u == c_pack_u or not t_pack_u or not c_pack_u
        ):
            tier = "COMPARABLE_COMPETITOR"
            conf = round(min(0.74, 0.45 + sim * 0.35), 2)
            reason = f"Comparable {t_ptype} competitor ({c_brand}, sim {sim:.2f})"
        elif include_category_related and t_ptype and c_ptype == t_ptype and sim >= 0.25:
            tier = "CATEGORY_RELATED"
            conf = round(min(0.60, 0.30 + sim * 0.35), 2)
            reason = f"Category related {t_ptype} ({c_brand})"
        else:
            continue

        gap_pct = round((t_price - c_price) / c_price * 100.0, 2) if (t_price > 0 and c_price > 0) else None
        out_rows.append({
            "product_key": c["product_key"],
            "shop_id": str(c.get("shop_id") or ""),
            "shop_name": str(c.get("shop_name") or c.get("shop_id") or ""),
            "seller_tier": classify_seller_tier(c.get("seller_type"), c.get("shop_name")),
            "brand": c_brand,
            "product_type": c_ptype,
            "product_name": c_name,
            "target_animal": c_animal,
            "weight_range": c_weight,
            "pack_size_value": c_pack_v,
            "pack_size_unit": c_pack_u,
            "listing_price": c_price,
            "unit_price_vnd": c.get("unit_price_vnd"),
            "price_gap_pct": gap_pct,
            "match_tier": tier,
            "confidence_score": conf,
            "matching_reason": reason,
            "freshness_at": str(c.get("freshness_at") or ""),
            "product_link": str(c.get("product_link") or ""),
        })

    if not out_rows:
        return pl.DataFrame()
    return pl.DataFrame(out_rows).sort(["confidence_score", "listing_price"], descending=[True, False])


def suggest_generic_keywords(
    product_names: list[str] | None = None,
    brand_names: list[str] | None = None,
    category_name: str = "",
    limit: int = 5,
) -> list[str]:
    """
    Auto-suggest generic (non-brand) product/use-case keywords from product titles and category.
    Never hardcodes any specific brand.
    """
    from src.intelligence.adaptive_discovery import generate_initial_keywords

    brands_low = {b.strip().lower() for b in (brand_names or []) if b and b.strip()}
    stop = {"cho", "mèo", "chó", "dành", "phòng", "trị", "viên", "hộp", "tuýp", "ống", "combo", "chính", "hãng", "size", "kg", "ml", "gr", "loại"} | brands_low
    token_counts: dict[str, int] = {}
    for pname in (product_names or [])[:30]:
        clean = re.sub(r"[\[\]\(\),.\-–/!?:]+", " ", str(pname).replace("\xa0", " "))
        words = [w.strip() for w in clean.split() if len(w.strip()) >= 3 and not w.strip().isdigit() and w.strip().lower() not in stop]
        for i in range(len(words) - 1):
            bg = f"{words[i]} {words[i+1]}".lower()
            token_counts[bg] = token_counts.get(bg, 0) + 1

    out: list[str] = [k for k, _ in sorted(token_counts.items(), key=lambda x: x[1], reverse=True)[:limit]]
    if len(out) < limit and category_name:
        for gk in generate_initial_keywords(category_name, category_name, category_name):
            if gk.lower() not in {x.lower() for x in out} and gk.lower() not in brands_low:
                out.append(gk)
            if len(out) >= limit:
                break
    return out[:limit]


def discover_shop_products(
    repo: MarketRepository,
    raw_shop_input: str,
    keywords: list[str] | None = None,
    category_name: str = "",
    max_items: int = 40,
) -> dict[str, Any]:
    """
    Validate & resolve Shop ID/URL/Username and attempt bounded discovery via Addlivetag search/market.php.
    Explicitly distinguishes INVALID_SHOP, READY_IN_DB, DISCOVERED, and LIMITED_COVERAGE.
    """
    raw_s = (raw_shop_input or "").strip()
    parsed = parse_shop_input(raw_s)
    pval = parsed.get("value", "")
    is_valid = bool(pval) and (
        (parsed["type"] == "shop_id" and pval.isdigit() and len(pval) >= 4 and int(pval) > 0)
        or (parsed["type"] == "username" and bool(re.match(r"^[A-Za-z0-9_.\-]{2,}$", pval)))
    )
    if not is_valid:
        return {
            "status": "INVALID_SHOP",
            "shop_resolved": False,
            "shop_id": "",
            "shop_name": raw_s,
            "listings_collected": 0,
            "verified_shop_listings": 0,
            "coverage_limitation": f"Shop ID / URL '{raw_s}' không hợp lệ.",
            "errors": ["INVALID_SHOP_INPUT"],
        }

    resolved = resolve_shop_identity(repo, raw_s, allow_live_probe=True)
    sid = str(resolved.get("shop_id") or pval)
    existing_cnt = int(repo.query_df("SELECT COUNT(*) FROM product_master WHERE shop_id = ?", [sid]).item(0, 0)) if sid else 0

    if not ADDLIVETAG_API_KEY:
        return {
            "status": "READY_IN_DB" if existing_cnt > 0 else "LIMITED_COVERAGE",
            "shop_resolved": bool(resolved.get("resolved")),
            "shop_id": sid,
            "shop_name": resolved.get("shop_name") or sid,
            "listings_collected": 0,
            "verified_shop_listings": existing_cnt,
            "coverage_limitation": "ADDLIVETAG_API_KEY not configured." if existing_cnt == 0 else "",
            "errors": [],
        }

    search_kws = [k.strip() for k in (keywords or []) if k.strip()]
    if not search_kws:
        if resolved.get("shop_name") and resolved["shop_name"] != sid:
            search_kws = [resolved["shop_name"]]
        elif category_name:
            search_kws = suggest_generic_keywords(category_name=category_name, limit=3)
        else:
            cfg = repo.get_active_research_config()
            if cfg and cfg.seed_keywords:
                search_kws = cfg.seed_keywords[:3]

    if not search_kws:
        return {
            "status": "READY_IN_DB" if existing_cnt > 0 else "LIMITED_COVERAGE",
            "shop_resolved": bool(resolved.get("resolved")),
            "shop_id": sid,
            "shop_name": resolved.get("shop_name") or sid,
            "listings_collected": 0,
            "verified_shop_listings": existing_cnt,
            "coverage_limitation": (
                f"Limited Coverage: Addlivetag không hỗ trợ lấy catalog trực tiếp cho Shop {sid} khi chưa có từ khóa/danh mục."
                if existing_cnt == 0 else ""
            ),
            "errors": [],
        }

    collector = AddlivetagShopeeCollector()
    collected_items: dict[str, dict[str, Any]] = {}
    errors: list[str] = []
    for idx, kw in enumerate(search_kws[:4]):
        try:
            payload, _ = collector._request_json(
                "GET",
                "search/market.php",
                run_id="shop_discovery",
                tag=f"sdisc_{idx}",
                params={"q": kw, "limit": min(max_items, 40), "offset": 0},
                use_cache=True,
            )
            for p in payload.get("products") or []:
                psid = str(p.get("shopId") or "")
                piid = str(p.get("itemId") or "")
                if not psid or not piid:
                    continue
                key = f"shopee_vn:{psid}:{piid}"
                collected_items[key] = {
                    "platform": "shopee_vn",
                    "shop_id": psid,
                    "item_id": piid,
                    "variant_id": "DEFAULT",
                    "product_name": str(p.get("productName") or ""),
                    "shop_name": str(p.get("shopName") or ""),
                    "cat_id": str(p.get("catId") or ""),
                    "category_name": "",
                    "listing_price": float(p.get("price") or 0.0),
                    "original_price": None,
                    "price_min": float(p.get("priceMin") or p.get("price") or 0.0),
                    "price_max": float(p.get("priceMax") or p.get("price") or 0.0),
                    "price_cv": float(p.get("priceCv") or 0.0),
                    "days_tracked": int(p.get("daysTracked") or 0),
                    "product_link": str(p.get("productLink") or ""),
                    "image_url": str(p.get("imageUrl") or ""),
                    "rating": float(p["rating"]) if p.get("rating") is not None else None,
                    "data_source": "shop_discovery_api",
                    "freshness_at": "2026-12-03",
                }
        except Exception as exc:
            errors.append(f"Keyword '{kw}': {exc}")

    upserted = 0
    shop_hits = 0
    if collected_items:
        new_df = pl.DataFrame(list(collected_items.values()))
        shop_hits = new_df.filter(pl.col("shop_id") == sid).height if sid else 0
        cfg_use = repo.get_active_research_config("NEXGARD_FRONTLINE_VN") or repo.get_active_research_config() or ResearchConfig()
        enriched = enrich_product_intelligence(new_df, cfg_use)

        def _write_shop_disc() -> int:
            repo.upsert_sellers(enriched)
            cnt = repo.upsert_products(enriched)
            repo.upsert_variants(enriched)
            return cnt

        upserted = repo.run_write_with_retry(_write_shop_disc)

    after_cnt = int(repo.query_df("SELECT COUNT(*) FROM product_master WHERE shop_id = ?", [sid]).item(0, 0)) if sid else 0
    limitation = ""
    status = "DISCOVERED" if shop_hits > 0 else ("READY_IN_DB" if after_cnt > 0 else "LIMITED_COVERAGE")
    if after_cnt == 0:
        limitation = (
            f"Limited Coverage: Addlivetag search/market.php không hỗ trợ lọc trực tiếp theo shop_id={sid} và chưa trả về sản phẩm của Shop này qua từ khóa {', '.join(search_kws[:3])}. "
            "Sử dụng fallback: nhập Product URL của Shop hoặc Excel catalog (trong chế độ Admin/Local)."
        )
    return {
        "status": status,
        "shop_resolved": bool(resolved.get("resolved")),
        "shop_id": sid,
        "shop_name": resolved.get("shop_name") or sid,
        "listings_collected": upserted,
        "shop_hits_in_batch": shop_hits,
        "verified_shop_listings": after_cnt,
        "coverage_limitation": limitation,
        "errors": errors,
    }
