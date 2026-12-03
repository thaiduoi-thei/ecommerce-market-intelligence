"""End-to-end deterministic pipeline orchestrator."""

from __future__ import annotations

import uuid
from contextlib import nullcontext
from datetime import datetime
from pathlib import Path
from typing import Any

import polars as pl

from src.collectors.base import CollectorResult
from src.collectors.seed_loader import SeedCollector
from src.collectors.shopee_addlivetag import AddlivetagShopeeCollector
from src.config import ADDLIVETAG_API_KEY, DB_PATH, EXCEL_PATH, ResearchConfig
from src.db.repository import MarketRepository, db_write_lock
from src.excel_io.workbook import export_workbook_from_db, import_workbook_to_db
from src.intelligence.product_intel import enrich_product_intelligence
from src.intelligence.promo_intel import build_promotion_records
from src.quality.validator import run_quality_checks


def run_pipeline(
    config: ResearchConfig | None = None,
    mode: str = "auto",  # 'auto' | 'seed' | 'live_api'
    db_path: Path | str = DB_PATH,
    excel_path: Path | str = EXCEL_PATH,
    sync_excel: bool = True,
    repo: MarketRepository | None = None,
) -> dict[str, Any]:
    """
    Execute the complete Market Intelligence pipeline:
    1. Import any manual edits from Excel first (so manual locks are preserved).
    2. Save active ResearchConfig.
    3. Collect data (seed or live Addlivetag API).
    4. Run Data Quality checks & Exception Queue.
    5. Run Product & Promotion Intelligence.
    6. Upsert idempotently into DuckDB.
    7. Export updated Excel workbook without overwriting manual edits.
    """
    run_id = f"run_{datetime.now().strftime('%Y%m%d_%H%M%S')}_{uuid.uuid4().hex[:6]}"
    cfg = config or ResearchConfig(max_items=5000)

    repo_ctx = nullcontext(repo) if repo is not None else MarketRepository(db_path)
    with db_write_lock(db_path), repo_ctx as active_repo:
        # 1. Preserve manual edits from Excel before anything else
        excel_import_stats = {"research_configs": 0, "manual_mappings_applied": 0}
        if sync_excel and Path(excel_path).exists():
            excel_import_stats = import_workbook_to_db(active_repo, excel_path)
            if config is None:
                loaded_cfg = active_repo.get_active_research_config()
                if loaded_cfg:
                    cfg = loaded_cfg

        active_repo.upsert_research_config(cfg)
        active_repo.start_run(run_id, cfg.config_id, cfg.platform, mode)

        try:
            # 2. Select collector
            if mode == "live_api" or (mode == "auto" and ADDLIVETAG_API_KEY):
                collector = AddlivetagShopeeCollector()
                existing_df = active_repo.query_df("SELECT product_key FROM product_master WHERE platform = ?", [cfg.platform])
                existing_keys = set(existing_df["product_key"].to_list()) if not existing_df.is_empty() else set()
                result: CollectorResult = collector.collect(cfg, run_id, existing_keys=existing_keys)
            else:
                collector = SeedCollector()
                result = collector.collect(cfg, run_id)

            # 3. Data Quality
            deduped_df, exceptions_df, q_summary = run_quality_checks(
                result.listings_df,
                result.history_df,
                result.history_meta_df,
                cfg,
                run_id,
            )

            # 4. Product Intelligence
            enriched_df = enrich_product_intelligence(deduped_df, cfg)

            # 5. Build snapshots & variants
            if not enriched_df.is_empty():
                snaps_df = enriched_df.with_columns(
                    [
                        (pl.lit(run_id + ":") + pl.col("variant_key")).alias("snapshot_id"),
                        pl.lit(run_id).alias("run_id"),
                        pl.lit(None, dtype=pl.Float64).alias("discount_pct"),
                        pl.lit("VND").alias("currency"),
                    ]
                )
            else:
                snaps_df = pl.DataFrame()

            # 6. Promotion Intelligence
            promo_df = build_promotion_records(enriched_df, result.history_df)

            # 7. Idempotent DuckDB Upserts with rollback + bounded retry
            def _write_all() -> tuple[int, int, int, int, int, int, int, int]:
                s_cnt = active_repo.upsert_sellers(enriched_df)
                p_cnt = active_repo.upsert_products(enriched_df)
                v_cnt = active_repo.upsert_variants(enriched_df)
                sn_cnt, sn_skip = active_repo.insert_price_snapshots(snaps_df)
                h_cnt = 0
                if not result.history_df.is_empty():
                    hist_in = result.history_df.with_columns(
                        [
                            (pl.col("platform") + ":" + pl.col("shop_id") + ":" + pl.col("item_id")).alias("product_key"),
                            (pl.col("platform") + ":" + pl.col("shop_id") + ":" + pl.col("item_id") + ":" + pl.col("variant_id")).alias("variant_key"),
                        ]
                    ).with_columns(
                        (pl.col("variant_key") + ":" + pl.col("obs_date").cast(pl.Utf8)).alias("history_key")
                    )
                    h_cnt = active_repo.upsert_price_history(hist_in)
                pr_cnt = active_repo.upsert_promotion_history(promo_df) if not promo_df.is_empty() else 0
                ex_c = active_repo.insert_exceptions(exceptions_df) if not exceptions_df.is_empty() else 0
                manual_rows = active_repo.query_df(
                    "SELECT mapping_type, platform, target_key, field_name, override_value, notes, updated_by FROM manual_mapping"
                )
                if not manual_rows.is_empty():
                    active_repo.apply_manual_mappings(manual_rows.to_dicts())
                return s_cnt, p_cnt, v_cnt, sn_cnt, sn_skip, h_cnt, pr_cnt, ex_c

            sellers_cnt, products_cnt, variants_cnt, snaps_cnt, snaps_skipped, hist_cnt, promo_cnt, ex_cnt = active_repo.run_write_with_retry(_write_all)

            active_repo.finish_run(
                run_id=run_id,
                status="SUCCESS",
                items_discovered=result.listings_df.height,
                items_upserted=products_cnt,
                history_points_upserted=hist_cnt,
                exceptions_logged=ex_cnt,
                notes="; ".join(result.notes),
                coverage=result.coverage,
            )

            # 8. Export Excel workbook
            if sync_excel:
                export_workbook_from_db(active_repo, excel_path, import_existing_first=False)

            return {
                "run_id": run_id,
                "mode": result.mode,
                "status": "SUCCESS",
                "items_discovered": result.listings_df.height,
                "sellers_upserted": sellers_cnt,
                "products_upserted": products_cnt,
                "variants_upserted": variants_cnt,
                "snapshots_inserted": snaps_cnt,
                "snapshots_skipped_unchanged": snaps_skipped,
                "history_points_upserted": hist_cnt,
                "promotions_upserted": promo_cnt,
                "exceptions_logged": ex_cnt,
                "quality_summary": q_summary,
                "coverage": result.coverage,
                "excel_import": excel_import_stats,
                "table_counts": active_repo.get_table_counts(),
            }
        except Exception as exc:
            try:
                active_repo.conn.rollback()
            except Exception:
                pass
            active_repo.finish_run(run_id=run_id, status="FAILED", notes=str(exc))
            raise


if __name__ == "__main__":
    summary = run_pipeline(mode="auto", sync_excel=True)
    for k, v in summary.items():
        print(f"{k}: {v}")
