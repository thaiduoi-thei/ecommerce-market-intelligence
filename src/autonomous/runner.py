"""Autonomous API-first collection runner (6 modes + campaign refresh + missed-run recovery)."""

from __future__ import annotations

import argparse
import os
import time
import uuid
from contextlib import contextmanager, nullcontext
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Iterator

import polars as pl

from src.autonomous.campaign import classify_freshness_status, get_active_campaign_context, now_vn
from src.collectors.shopee_addlivetag import AddlivetagShopeeCollector
from src.collectors.shopee_category_guide import fetch_official_shopee_categories
from src.config import ADDLIVETAG_API_KEY, DATA_DIR, DB_PATH, EXCEL_PATH, ResearchConfig
from src.db.repository import MarketRepository, db_write_lock
from src.excel_io.workbook import export_workbook_from_db
from src.intelligence.insights import generate_commercial_insights
from src.intelligence.shop_benchmark import discover_competitors_for_unmatched
from src.pipeline import run_pipeline

LOCK_FILE = DATA_DIR / "autonomous.lock"


@contextmanager
def execution_lock(lock_path: Path = LOCK_FILE) -> Iterator[None]:
    """Prevent overlapping scheduled collection runs."""
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    if lock_path.exists():
        age = time.time() - lock_path.stat().st_mtime
        if age < 600:
            raise RuntimeError(f"Autonomous runner lock active ({lock_path}). Skipping overlapping run.")
    lock_path.write_text(str(os.getpid()), encoding="utf-8")
    try:
        yield
    finally:
        if lock_path.exists():
            lock_path.unlink(missing_ok=True)


def batch_price_refresh(
    repo: MarketRepository,
    item_ids: list[str],
    run_id: str,
    request_budget: int = 5,
    campaign_id: str | None = None,
    time_slot_id: str | None = None,
) -> dict[str, Any]:
    """
    API-first batch price refresh using product-data-batch.php (up to 100 items/request)
    without Shopee login or browser sessions. Preserves intraday observations & freshness provenance.
    """
    if not ADDLIVETAG_API_KEY:
        return {"status": "SKIPPED_NO_KEY", "requests_used": 0, "items_processed": 0}

    collector = AddlivetagShopeeCollector()
    unique_ids = list(dict.fromkeys([str(x) for x in item_ids if x]))
    if not unique_ids:
        return {"status": "NO_ITEMS", "requests_used": 0, "items_processed": 0}

    # Lookup latest known prices for delta detection
    latest_df = repo.query_df(
        """
        SELECT item_id, listing_price
        FROM (
            SELECT item_id, listing_price, ROW_NUMBER() OVER (PARTITION BY item_id ORDER BY captured_at DESC) AS rn
            FROM price_snapshot
        ) t WHERE rn = 1
        """
    )
    prev_prices = {r["item_id"]: r["listing_price"] for r in latest_df.iter_rows(named=True)}

    requests_used = 0
    cache_hits = 0
    stale_hits = 0
    fresh_api_hits = 0
    intraday_rows: list[dict[str, Any]] = []
    snap_rows: list[dict[str, Any]] = []
    obs_ts = now_vn().isoformat(timespec="seconds")

    for i in range(0, len(unique_ids), 100):
        if requests_used >= request_budget:
            break
        chunk = unique_ids[i : i + 100]
        payload, _ = collector._request_json(
            "POST",
            "product-data/product-data-batch.php",
            run_id=run_id,
            tag=f"batch_refresh_{i // 100}",
            json_body={"item_ids": chunk},
            use_cache=False,  # Use Addlivetag's own DB/API cache & limits telemetry directly
        )
        requests_used += 1

        summary = payload.get("summary") or {}
        cache_hits += int(summary.get("fromCache") or 0)
        stale_hits += int(summary.get("stale") or 0)
        fresh_api_hits += int(summary.get("fromApi") or 0)

        for item in payload.get("products", []):
            iid = str(item.get("itemId") or "")
            ds = str(item.get("dataSource") or item.get("status") or "unknown")
            pinfo = item.get("productInfo") or {}
            if not isinstance(pinfo, dict) or not iid:
                intraday_rows.append({
                    "obs_id": f"{run_id}:{iid}:UNAVAIL",
                    "platform": "shopee_vn", "shop_id": "", "product_id": iid, "sku_id": "DEFAULT",
                    "observed_at": obs_ts, "source_updated_at": None,
                    "campaign_id": campaign_id, "time_slot_id": time_slot_id,
                    "original_price": None, "listing_price": None, "verified_sku_price": None,
                    "price_type": "unavailable", "promotion_evidence": None,
                    "data_source": ds, "freshness_status": "SOURCE_UNAVAILABLE", "collection_run_id": run_id,
                })
                continue

            sid = str(pinfo.get("shopId") or "")
            price = float(pinfo.get("price") or 0.0)
            latest_ph = pinfo.get("latestPriceHistory") or {}
            orig_price = float(latest_ph["originalPrice"]) if latest_ph.get("originalPrice") is not None else None
            src_upd = pinfo.get("lastUpdate") or latest_ph.get("recordedTime")
            prev_p = prev_prices.get(iid)
            changed = (prev_p is not None and abs(price - float(prev_p)) > 0.01) if price > 0 else None
            freshness = classify_freshness_status(ds, price_changed=changed)

            promo_ev = None
            if latest_ph.get("flashSale") is True:
                promo_ev = "verified_flash_sale"
            elif latest_ph.get("discountPercent"):
                promo_ev = f"discount_{latest_ph['discountPercent']}pct"

            intraday_rows.append({
                "obs_id": f"{run_id}:{sid}:{iid}",
                "platform": "shopee_vn",
                "shop_id": sid,
                "product_id": iid,
                "sku_id": "DEFAULT",
                "observed_at": obs_ts,
                "source_updated_at": str(src_upd) if src_upd else None,
                "campaign_id": campaign_id,
                "time_slot_id": time_slot_id,
                "original_price": orig_price,
                "listing_price": price,
                "verified_sku_price": None,  # Never fabricate SKU-level price
                "price_type": "listing",
                "promotion_evidence": promo_ev,
                "data_source": ds,
                "freshness_status": freshness,
                "collection_run_id": run_id,
            })

            if sid and price > 0:
                pk = f"shopee_vn:{sid}:{iid}"
                vk = f"{pk}:DEFAULT"
                pstats = pinfo.get("priceStats") or {}
                snap_rows.append({
                    "snapshot_id": f"{run_id}:{vk}",
                    "run_id": run_id,
                    "product_key": pk,
                    "variant_key": vk,
                    "platform": "shopee_vn",
                    "shop_id": sid,
                    "item_id": iid,
                    "variant_id": "DEFAULT",
                    "listing_price": price,
                    "original_price": orig_price,
                    "price_min": float(pstats.get("minPrice") or price),
                    "price_max": float(pstats.get("maxPrice") or price),
                    "price_cv": 0.0,
                    "days_tracked": 1,
                    "unit_price_vnd": None,
                    "discount_pct": float(latest_ph["discountPercent"]) if latest_ph.get("discountPercent") is not None else None,
                    "currency": "VND",
                    "data_source": f"batch_{ds}",
                    "freshness_at": str(src_upd or obs_ts),
                })

    intraday_inserted = repo.insert_intraday_observations(pl.DataFrame(intraday_rows)) if intraday_rows else 0
    snaps_ins, snaps_skip = repo.insert_price_snapshots(pl.DataFrame(snap_rows)) if snap_rows else (0, 0)

    return {
        "status": "SUCCESS",
        "requests_used": requests_used,
        "items_processed": len(intraday_rows),
        "intraday_observations_inserted": intraday_inserted,
        "snapshots_inserted": snaps_ins,
        "snapshots_skipped_unchanged": snaps_skip,
        "from_cache": cache_hits,
        "from_stale": stale_hits,
        "from_live_api": fresh_api_hits,
    }


def run_autonomous_mode(
    mode: str,
    request_budget: int = 5,
    max_items: int = 200,
    db_path: Path | str = DB_PATH,
    sync_excel: bool = False,
    repo: MarketRepository | None = None,
) -> dict[str, Any]:
    """
    Execute one of the 6 autonomous collection modes (plus campaign_refresh)
    without requiring Shopee login, browser session, Streamlit, or Antigravity.
    """
    t0 = time.perf_counter()
    run_id = f"auto_{mode}_{datetime.now().strftime('%Y%m%d_%H%M%S')}_{uuid.uuid4().hex[:5]}"

    repo_ctx = nullcontext(repo) if repo is not None else MarketRepository(db_path)
    with execution_lock(), db_write_lock(db_path), repo_ctx as active_repo:
        ctx = get_active_campaign_context(active_repo)
        active_repo.start_run(run_id, mode, "shopee_vn", f"autonomous:{mode}")
        result: dict[str, Any] = {"run_id": run_id, "mode": mode, "operating_mode": ctx["operating_mode"]}

        try:
            repo = active_repo
            if mode in ("daily_price_refresh", "watchlist_refresh", "campaign_refresh"):
                if mode == "watchlist_refresh":
                    q = """
                        SELECT p.item_id FROM product_master p
                        LEFT JOIN product_priority pp ON p.product_key = pp.product_key
                        WHERE COALESCE(pp.priority_tier, 'P2') IN ('P0', 'P1')
                        LIMIT ?
                    """
                    ids = repo.query_df(q, [max_items])["item_id"].to_list()
                    if not ids:
                        ids = repo.query_df("SELECT item_id FROM product_master ORDER BY last_seen_at DESC LIMIT ?", [max_items])["item_id"].to_list()
                elif mode == "campaign_refresh":
                    # Prioritize P0/P1 first, deduplicated across overlapping slots
                    ids = repo.query_df(
                        """
                        SELECT p.item_id FROM product_master p
                        LEFT JOIN product_priority pp ON p.product_key = pp.product_key
                        ORDER BY CASE COALESCE(pp.priority_tier, 'P2') WHEN 'P0' THEN 1 WHEN 'P1' THEN 2 WHEN 'P2' THEN 3 ELSE 4 END,
                                 p.last_seen_at DESC
                        LIMIT ?
                        """,
                        [max_items],
                    )["item_id"].to_list()
                else:
                    ids = repo.query_df("SELECT DISTINCT item_id FROM product_master ORDER BY last_seen_at DESC LIMIT ?", [max_items])["item_id"].to_list()

                b_res = batch_price_refresh(
                    repo, ids, run_id=run_id, request_budget=request_budget,
                    campaign_id=ctx.get("campaign_id"), time_slot_id=ctx.get("time_slot_id"),
                )
                result.update(b_res)
                repo.finish_run(run_id, "SUCCESS", items_discovered=b_res["items_processed"], items_upserted=b_res["snapshots_inserted"], notes=str(b_res))

            elif mode == "weekly_discovery":
                profiles = repo.list_research_configs()
                total_disc = 0
                for prof in profiles[:2]:
                    p_res = run_pipeline(config=prof.model_copy(update={"max_items": min(prof.max_items, max_items)}), mode="live_api", db_path=db_path, sync_excel=False, repo=repo)
                    total_disc += p_res["items_discovered"]
                result.update({"profiles_refreshed": min(len(profiles), 2), "items_discovered": total_disc})
                repo.finish_run(run_id, "SUCCESS", items_discovered=total_disc)

            elif mode == "weekly_shop_refresh":
                profs = repo.list_shop_benchmark_profiles()
                total_new = 0
                for sp in profs[:3]:
                    sid = sp["target_shop_id"]
                    unm = repo.query_df("SELECT product_key, product_name, brand, cat_id FROM product_master WHERE shop_id = ? LIMIT 10", [sid])
                    d_res = discover_competitors_for_unmatched(repo, unm, target_shop_id=sid, max_queries=min(3, request_budget))
                    total_new += d_res["new_competitors_discovered"]
                result.update({"shop_profiles_refreshed": min(len(profs), 3), "new_competitors_discovered": total_new})
                repo.finish_run(run_id, "SUCCESS", items_discovered=total_new)

            elif mode == "monthly_category_sync":
                cats_df, rep = fetch_official_shopee_categories()
                up_cnt = repo.upsert_official_categories(cats_df)
                rec = repo.reconcile_official_vs_addlivetag()
                result.update({"official_categories_synced": up_cnt, "max_depth": rep["max_depth"], "reconciled": len(rec["matched"])})
                repo.finish_run(run_id, "SUCCESS", items_upserted=up_cnt)

            elif mode == "manual_deep_research":
                cfg = repo.get_active_research_config() or ResearchConfig(max_items=max_items)
                p_res = run_pipeline(config=cfg.model_copy(update={"max_items": max_items}), mode="live_api", db_path=db_path, sync_excel=sync_excel, repo=repo)
                result.update(p_res)
                repo.finish_run(run_id, "SUCCESS", items_discovered=p_res["items_discovered"], items_upserted=p_res["products_upserted"])
            else:
                raise ValueError(f"Unknown autonomous mode: {mode}")

            # Commercial insights refresh after successful collection
            insights = generate_commercial_insights(repo)
            result["insights_generated"] = len(insights)
            repo.update_schedule_job_state(mode, mode, "SUCCESS", notes=f"run_id={run_id}")
            if sync_excel:
                export_workbook_from_db(repo, EXCEL_PATH, import_existing_first=True)
        except Exception as exc:
            try:
                repo.conn.rollback()
            except Exception:
                pass
            repo.finish_run(run_id, "FAILED", notes=str(exc))
            repo.update_schedule_job_state(mode, mode, "FAILED", notes=str(exc))
            raise

    result["runtime_seconds"] = round(time.perf_counter() - t0, 2)
    return result


def check_and_recover_missed_runs(db_path: Path | str = DB_PATH) -> list[dict[str, Any]]:
    """Recover missed scheduled runs after machine restart without duplicate requests."""
    recovered: list[dict[str, Any]] = []
    with MarketRepository(db_path) as repo:
        jobs = repo.query_df("SELECT job_name, last_run_at FROM schedule_job_state").to_dicts()
        last_map = {j["job_name"]: j["last_run_at"] for j in jobs}

    now = datetime.now()
    if "daily_price_refresh" not in last_map or (now - last_map["daily_price_refresh"]) > timedelta(hours=24):
        res = run_autonomous_mode("daily_price_refresh", request_budget=2, max_items=100, db_path=db_path)
        recovered.append(res)
    return recovered


def main() -> None:
    parser = argparse.ArgumentParser(description="Autonomous Ecommerce Market Intelligence Runner")
    parser.add_argument(
        "--mode",
        required=True,
        choices=[
            "daily_price_refresh", "watchlist_refresh", "weekly_discovery",
            "weekly_shop_refresh", "monthly_category_sync", "manual_deep_research",
            "campaign_refresh", "recover_missed",
        ],
    )
    parser.add_argument("--budget", type=int, default=5)
    parser.add_argument("--max-items", type=int, default=200)
    parser.add_argument("--sync-excel", action="store_true")
    args = parser.parse_args()

    if args.mode == "recover_missed":
        out = check_and_recover_missed_runs()
        print("Recovered:", out)
    else:
        out = run_autonomous_mode(args.mode, request_budget=args.budget, max_items=args.max_items, sync_excel=args.sync_excel)
        for k, v in out.items():
            print(f"{k}: {v}")


if __name__ == "__main__":
    main()
