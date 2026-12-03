"""DuckDB repository for idempotent upserts, manual mapping preservation, and queries."""

from __future__ import annotations

import json
import os
import threading
import time
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Iterator, TypeVar

import duckdb
import polars as pl

from src.config import ResearchConfig
from src.db.schema import init_database

_WRITE_THREAD_LOCK = threading.RLock()
_LOCK_DEPTH: dict[str, int] = {}
_T = TypeVar("_T")


@contextmanager
def db_write_lock(db_path: str | Path, timeout_s: float = 15.0) -> Iterator[None]:
    """Serialize DuckDB write operations across threads and processes on Windows (re-entrant)."""
    with _WRITE_THREAD_LOCK:
        path_str = str(db_path)
        if path_str == ":memory:" or path_str.startswith("md:"):
            yield
            return
        norm_key = str(Path(path_str).resolve())
        depth = _LOCK_DEPTH.get(norm_key, 0)
        if depth > 0:
            _LOCK_DEPTH[norm_key] = depth + 1
            try:
                yield
            finally:
                _LOCK_DEPTH[norm_key] -= 1
            return

        lock_file = Path(f"{norm_key}.write.lock")
        lock_file.parent.mkdir(parents=True, exist_ok=True)
        fh = open(lock_file, "a+", encoding="utf-8")
        acquired = False
        try:
            if os.name == "nt":
                import msvcrt

                deadline = time.monotonic() + timeout_s
                while True:
                    try:
                        fh.seek(0)
                        msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
                        acquired = True
                        break
                    except OSError:
                        if time.monotonic() >= deadline:
                            raise TimeoutError(f"Timed out waiting for DuckDB write lock: {lock_file}")
                        time.sleep(0.1)
            _LOCK_DEPTH[norm_key] = 1
            yield
        finally:
            _LOCK_DEPTH[norm_key] = max(_LOCK_DEPTH.get(norm_key, 1) - 1, 0)
            if acquired and os.name == "nt":
                import msvcrt

                try:
                    fh.seek(0)
                    msvcrt.locking(fh.fileno(), msvcrt.LK_UNLCK, 1)
                except OSError:
                    pass
            fh.close()


def make_product_key(platform: str, shop_id: str | int, item_id: str | int) -> str:
    return f"{platform}:{shop_id}:{item_id}"


def make_seller_key(platform: str, shop_id: str | int) -> str:
    return f"{platform}:{shop_id}"


def make_variant_key(platform: str, shop_id: str | int, item_id: str | int, variant_id: str = "DEFAULT") -> str:
    vid = variant_id or "DEFAULT"
    return f"{platform}:{shop_id}:{item_id}:{vid}"


class MarketRepository:
    """Encapsulates all DuckDB reads and idempotent writes."""

    def __init__(self, db_path: str | Path) -> None:
        path_str = str(db_path)
        if path_str == ":memory:" or path_str.startswith("md:"):
            self.db_path: Path | str = path_str
        else:
            self.db_path = Path(db_path)
            self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.conn: duckdb.DuckDBPyConnection = init_database(path_str)

    def close(self) -> None:
        self.conn.close()

    def __enter__(self) -> "MarketRepository":
        return self

    def __exit__(self, *args: object) -> None:
        self.close()

    def run_write_with_retry(self, fn: Callable[[], _T], retries: int = 4) -> _T:
        """Execute a DuckDB write operation with lock, rollback on conflict, and bounded retry."""
        with db_write_lock(self.db_path):
            for attempt in range(retries):
                try:
                    return fn()
                except (duckdb.TransactionException, duckdb.IOException):
                    try:
                        self.conn.rollback()
                    except Exception:
                        pass
                    if attempt == retries - 1:
                        raise
                    time.sleep(0.15 * (attempt + 1))
        raise RuntimeError("Unreachable retry exit")

    def _exec_with_tmp(self, tmp_name: str, arrow_tbl: Any, sql: str) -> None:
        """Register an Arrow table, execute SQL on an isolated cursor, and unregister safely."""
        with self.conn.cursor() as cur:
            cur.register(tmp_name, arrow_tbl)
            try:
                cur.execute(sql)
            finally:
                try:
                    cur.unregister(tmp_name)
                except Exception:
                    pass

    # ------------------------------------------------------------------
    # Run Log & Research Configuration
    # ------------------------------------------------------------------
    def start_run(self, run_id: str, config_id: str, platform: str, mode: str, notes: str = "") -> None:
        self.conn.execute(
            """
            INSERT INTO run_log (run_id, config_id, platform, mode, status, started_at, notes)
            VALUES (?, ?, ?, ?, 'RUNNING', now(), ?)
            ON CONFLICT(run_id) DO UPDATE SET status='RUNNING', started_at=excluded.started_at, notes=excluded.notes
            """,
            [run_id, config_id, platform, mode, notes],
        )

    def finish_run(
        self,
        run_id: str,
        status: str,
        items_discovered: int = 0,
        items_upserted: int = 0,
        history_points_upserted: int = 0,
        exceptions_logged: int = 0,
        notes: str = "",
        coverage: dict[str, Any] | None = None,
    ) -> None:
        self.conn.execute(
            """
            UPDATE run_log
            SET status = ?, finished_at = CURRENT_TIMESTAMP,
                items_discovered = ?, items_upserted = ?,
                history_points_upserted = ?, exceptions_logged = ?, notes = ?,
                coverage_json = ?
            WHERE run_id = ?
            """,
            [
                status, items_discovered, items_upserted,
                history_points_upserted, exceptions_logged, notes,
                json.dumps(coverage or {}, ensure_ascii=False),
                run_id,
            ],
        )

    def upsert_research_config(self, cfg: ResearchConfig) -> None:
        self.conn.execute(
            """
            INSERT INTO research_configuration (
                config_id, platform, category_id, category_name, subcategory_name,
                seed_keywords_json, excluded_keywords_json, reference_brands_json,
                seller_scope, specific_shop_ids_json, price_min, price_max,
                max_items, history_days, batch_size, refresh_frequency, category_rules_json, is_active, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, now())
            ON CONFLICT(config_id) DO UPDATE SET
                platform = excluded.platform,
                category_id = excluded.category_id,
                category_name = excluded.category_name,
                subcategory_name = excluded.subcategory_name,
                seed_keywords_json = excluded.seed_keywords_json,
                excluded_keywords_json = excluded.excluded_keywords_json,
                reference_brands_json = excluded.reference_brands_json,
                seller_scope = excluded.seller_scope,
                specific_shop_ids_json = excluded.specific_shop_ids_json,
                price_min = excluded.price_min,
                price_max = excluded.price_max,
                max_items = excluded.max_items,
                history_days = excluded.history_days,
                batch_size = excluded.batch_size,
                refresh_frequency = excluded.refresh_frequency,
                category_rules_json = excluded.category_rules_json,
                is_active = excluded.is_active,
                updated_at = excluded.updated_at
            """,
            [
                cfg.config_id,
                cfg.platform,
                cfg.category_id,
                cfg.category_name,
                cfg.subcategory_name,
                json.dumps(cfg.seed_keywords, ensure_ascii=False),
                json.dumps(cfg.excluded_keywords, ensure_ascii=False),
                json.dumps(cfg.reference_brands, ensure_ascii=False),
                cfg.seller_scope,
                json.dumps(cfg.specific_shop_ids, ensure_ascii=False),
                cfg.price_min,
                cfg.price_max,
                cfg.max_items,
                cfg.history_days,
                cfg.batch_size,
                cfg.refresh_frequency,
                json.dumps(cfg.category_rules, ensure_ascii=False),
                cfg.is_active,
            ],
        )

    def get_active_research_config(self, config_id: str = "default_research") -> ResearchConfig | None:
        row = self.conn.execute(
            "SELECT * FROM research_configuration WHERE config_id = ? LIMIT 1", [config_id]
        ).fetchone()
        if not row:
            return None
        cols = [d[0] for d in self.conn.description]
        data = dict(zip(cols, row))
        return ResearchConfig(
            config_id=data["config_id"],
            platform=data["platform"],
            category_id=data["category_id"] or "",
            category_name=data["category_name"] or "",
            subcategory_name=data["subcategory_name"] or "",
            seed_keywords=json.loads(data["seed_keywords_json"] or "[]"),
            excluded_keywords=json.loads(data["excluded_keywords_json"] or "[]"),
            reference_brands=json.loads(data["reference_brands_json"] or "[]"),
            seller_scope=data["seller_scope"] or "all",
            specific_shop_ids=json.loads(data["specific_shop_ids_json"] or "[]"),
            price_min=data["price_min"],
            price_max=data["price_max"],
            max_items=data["max_items"] or 500,
            history_days=data["history_days"] or 90,
            batch_size=data["batch_size"] or 50,
            refresh_frequency=data["refresh_frequency"] or "manual",
            category_rules=json.loads(data.get("category_rules_json") or "{}"),
            is_active=bool(data["is_active"]),
        )

    def list_research_configs(self) -> list[ResearchConfig]:
        df = self.query_df("SELECT config_id FROM research_configuration ORDER BY updated_at DESC")
        out: list[ResearchConfig] = []
        for cid in df["config_id"].to_list():
            cfg = self.get_active_research_config(cid)
            if cfg:
                out.append(cfg)
        return out

    # ------------------------------------------------------------------
    # Sellers, Products, Variants, Snapshots (Idempotent & Manual-Safe)
    # ------------------------------------------------------------------
    def upsert_sellers(self, df: pl.DataFrame) -> int:
        if df.is_empty():
            return 0
        sellers = (
            df.select(["seller_key", "platform", "shop_id", "shop_name", "seller_type"])
            .unique(subset=["seller_key"], keep="last")
        )
        self._exec_with_tmp(
            "_tmp_sellers",
            sellers.to_arrow(),
            """
            INSERT INTO seller_master (seller_key, platform, shop_id, shop_name, seller_type, first_seen_at, last_seen_at, updated_at)
            SELECT seller_key, platform, shop_id, shop_name, seller_type, now(), now(), now()
            FROM _tmp_sellers
            ON CONFLICT(seller_key) DO UPDATE SET
                shop_name = COALESCE(NULLIF(excluded.shop_name, ''), seller_master.shop_name),
                seller_type = CASE WHEN seller_master.seller_type = 'unknown' THEN excluded.seller_type ELSE seller_master.seller_type END,
                last_seen_at = excluded.last_seen_at,
                updated_at = excluded.updated_at
            """,
        )
        return sellers.height

    def upsert_products(self, df: pl.DataFrame) -> int:
        if df.is_empty():
            return 0
        cols = [
            "product_key", "platform", "shop_id", "item_id", "cat_id", "category_name",
            "subcategory", "relevance_status", "relevance_reason",
            "product_name", "product_link", "image_url", "rating",
            "brand", "brand_source", "product_family", "segment", "product_type",
            "target_animal", "weight_range", "strength_dosage",
            "pack_size_value", "pack_size_unit", "pack_count", "comparable_group",
            "canonical_product_id", "gtin_barcode", "model_code",
            "listing_category", "active_ingredient",
            "attribute_provenance_json",
        ]
        prods = df.select(cols).unique(subset=["product_key"], keep="last")
        self._exec_with_tmp(
            "_tmp_products",
            prods.to_arrow(),
            """
            INSERT INTO product_master (
                product_key, platform, shop_id, item_id, cat_id, category_name,
                subcategory, relevance_status, relevance_reason,
                product_name, product_link, image_url, rating,
                brand, brand_source, product_family, segment, product_type,
                target_animal, weight_range, strength_dosage,
                pack_size_value, pack_size_unit, pack_count, comparable_group,
                canonical_product_id, gtin_barcode, model_code,
                listing_category, active_ingredient,
                attribute_provenance_json,
                is_manual_locked, first_seen_at, last_seen_at, updated_at
            )
            SELECT
                product_key, platform, shop_id, item_id, cat_id, category_name,
                subcategory, relevance_status, relevance_reason,
                product_name, product_link, image_url, rating,
                brand, brand_source, product_family, segment, product_type,
                target_animal, weight_range, strength_dosage,
                pack_size_value, pack_size_unit, pack_count, comparable_group,
                canonical_product_id, gtin_barcode, model_code,
                listing_category, active_ingredient,
                attribute_provenance_json,
                FALSE, now(), now(), now()
            FROM _tmp_products
            ON CONFLICT(product_key) DO UPDATE SET
                cat_id = COALESCE(NULLIF(excluded.cat_id, ''), product_master.cat_id),
                category_name = COALESCE(NULLIF(excluded.category_name, ''), product_master.category_name),
                subcategory = CASE WHEN product_master.is_manual_locked THEN product_master.subcategory ELSE COALESCE(NULLIF(excluded.subcategory, ''), product_master.subcategory) END,
                relevance_status = CASE WHEN product_master.is_manual_locked THEN product_master.relevance_status ELSE excluded.relevance_status END,
                relevance_reason = CASE WHEN product_master.is_manual_locked THEN product_master.relevance_reason ELSE excluded.relevance_reason END,
                product_name = excluded.product_name,
                product_link = COALESCE(NULLIF(excluded.product_link, ''), product_master.product_link),
                image_url = COALESCE(NULLIF(excluded.image_url, ''), product_master.image_url),
                rating = COALESCE(excluded.rating, product_master.rating),
                brand = CASE WHEN product_master.is_manual_locked THEN product_master.brand ELSE excluded.brand END,
                brand_source = CASE WHEN product_master.is_manual_locked THEN product_master.brand_source ELSE excluded.brand_source END,
                product_family = CASE WHEN product_master.is_manual_locked THEN product_master.product_family ELSE excluded.product_family END,
                segment = CASE WHEN product_master.is_manual_locked THEN product_master.segment ELSE excluded.segment END,
                product_type = CASE WHEN product_master.is_manual_locked THEN product_master.product_type ELSE excluded.product_type END,
                target_animal = CASE WHEN product_master.is_manual_locked THEN product_master.target_animal ELSE excluded.target_animal END,
                weight_range = CASE WHEN product_master.is_manual_locked THEN product_master.weight_range ELSE excluded.weight_range END,
                strength_dosage = CASE WHEN product_master.is_manual_locked THEN product_master.strength_dosage ELSE excluded.strength_dosage END,
                pack_size_value = CASE WHEN product_master.is_manual_locked THEN product_master.pack_size_value ELSE excluded.pack_size_value END,
                pack_size_unit = CASE WHEN product_master.is_manual_locked THEN product_master.pack_size_unit ELSE excluded.pack_size_unit END,
                pack_count = CASE WHEN product_master.is_manual_locked THEN product_master.pack_count ELSE excluded.pack_count END,
                comparable_group = CASE WHEN product_master.is_manual_locked THEN product_master.comparable_group ELSE excluded.comparable_group END,
                canonical_product_id = CASE WHEN product_master.is_manual_locked THEN product_master.canonical_product_id ELSE excluded.canonical_product_id END,
                gtin_barcode = CASE WHEN product_master.is_manual_locked THEN product_master.gtin_barcode ELSE excluded.gtin_barcode END,
                model_code = CASE WHEN product_master.is_manual_locked THEN product_master.model_code ELSE excluded.model_code END,
                listing_category = CASE WHEN product_master.is_manual_locked THEN product_master.listing_category ELSE excluded.listing_category END,
                active_ingredient = CASE WHEN product_master.is_manual_locked THEN product_master.active_ingredient ELSE excluded.active_ingredient END,
                attribute_provenance_json = CASE WHEN product_master.is_manual_locked THEN product_master.attribute_provenance_json ELSE excluded.attribute_provenance_json END,
                last_seen_at = excluded.last_seen_at,
                updated_at = excluded.updated_at
            """,
        )
        return prods.height

    def upsert_variants(self, df: pl.DataFrame) -> int:
        if df.is_empty():
            return 0
        cols = [
            "variant_key", "product_key", "platform", "shop_id", "item_id",
            "variant_id", "variant_name", "pack_size_value", "pack_size_unit", "unit_price_vnd",
        ]
        vars_df = df.select(cols).unique(subset=["variant_key"], keep="last")
        self._exec_with_tmp(
            "_tmp_variants",
            vars_df.to_arrow(),
            """
            INSERT INTO variant_master (
                variant_key, product_key, platform, shop_id, item_id,
                variant_id, variant_name, pack_size_value, pack_size_unit, unit_price_vnd,
                is_manual_locked, updated_at
            )
            SELECT
                variant_key, product_key, platform, shop_id, item_id,
                variant_id, variant_name, pack_size_value, pack_size_unit, unit_price_vnd,
                FALSE, now()
            FROM _tmp_variants
            ON CONFLICT(variant_key) DO UPDATE SET
                variant_name = CASE WHEN variant_master.is_manual_locked THEN variant_master.variant_name ELSE excluded.variant_name END,
                pack_size_value = CASE WHEN variant_master.is_manual_locked THEN variant_master.pack_size_value ELSE excluded.pack_size_value END,
                pack_size_unit = CASE WHEN variant_master.is_manual_locked THEN variant_master.pack_size_unit ELSE excluded.pack_size_unit END,
                unit_price_vnd = excluded.unit_price_vnd,
                updated_at = excluded.updated_at
            """,
        )
        return vars_df.height

    def insert_price_snapshots(self, df: pl.DataFrame) -> tuple[int, int]:
        """Insert only genuinely new or changed snapshots; skip identical reprocessed observations."""
        if df.is_empty():
            return 0, 0
        cols = [
            "snapshot_id", "run_id", "product_key", "variant_key", "platform",
            "shop_id", "item_id", "variant_id", "listing_price", "original_price",
            "price_min", "price_max", "price_cv", "days_tracked", "unit_price_vnd",
            "discount_pct", "currency", "data_source", "freshness_at",
        ]
        snaps = df.select(cols).unique(subset=["variant_key"], keep="last")

        # Fetch latest snapshot per variant_key to avoid duplicate unchanged snapshots
        latest_df = self.query_df(
            """
            SELECT variant_key, listing_price, original_price, price_min, price_max, price_cv, days_tracked
            FROM (
                SELECT *, ROW_NUMBER() OVER (PARTITION BY variant_key ORDER BY captured_at DESC) AS rn
                FROM price_snapshot
            ) t
            WHERE rn = 1
            """
        )
        if not latest_df.is_empty():
            latest_map = {
                r["variant_key"]: (
                    r["listing_price"], r["original_price"], r["price_min"],
                    r["price_max"], r["price_cv"], r["days_tracked"],
                )
                for r in latest_df.iter_rows(named=True)
            }
            changed_rows = []
            for r in snaps.iter_rows(named=True):
                prev = latest_map.get(r["variant_key"])
                curr = (
                    r["listing_price"], r["original_price"], r["price_min"],
                    r["price_max"], r["price_cv"], r["days_tracked"],
                )
                if prev != curr:
                    changed_rows.append(r)
            skipped_cnt = snaps.height - len(changed_rows)
            if not changed_rows:
                return 0, skipped_cnt
            snaps = pl.DataFrame(changed_rows, schema=snaps.schema)
        else:
            skipped_cnt = 0

        self._exec_with_tmp(
            "_tmp_snaps",
            snaps.to_arrow(),
            """
            INSERT INTO price_snapshot (
                snapshot_id, run_id, product_key, variant_key, platform,
                shop_id, item_id, variant_id, listing_price, original_price,
                price_min, price_max, price_cv, days_tracked, unit_price_vnd,
                discount_pct, currency, data_source, freshness_at, captured_at
            )
            SELECT
                snapshot_id, run_id, product_key, variant_key, platform,
                shop_id, item_id, variant_id, listing_price, original_price,
                price_min, price_max, price_cv, days_tracked, unit_price_vnd,
                discount_pct, currency, data_source, freshness_at, CURRENT_TIMESTAMP
            FROM _tmp_snaps
            ON CONFLICT(snapshot_id) DO NOTHING
            """,
        )
        return snaps.height, skipped_cnt

    def upsert_price_history(self, df: pl.DataFrame) -> int:
        if df.is_empty():
            return 0
        cols = [
            "history_key", "product_key", "variant_key", "platform", "shop_id", "item_id",
            "variant_id", "obs_date", "price", "original_price", "discount_percent",
            "currency", "flash_sale", "stock_available", "changed", "recorded_time", "data_source",
        ]
        hist = df.select(cols).unique(subset=["history_key"], keep="last")
        self._exec_with_tmp(
            "_tmp_hist",
            hist.to_arrow(),
            """
            INSERT INTO price_history (
                history_key, product_key, variant_key, platform, shop_id, item_id,
                variant_id, obs_date, price, original_price, discount_percent,
                currency, flash_sale, stock_available, changed, recorded_time, data_source, ingested_at
            )
            SELECT
                history_key, product_key, variant_key, platform, shop_id, item_id,
                variant_id, obs_date, price, original_price, discount_percent,
                currency, flash_sale, stock_available, changed, recorded_time, data_source, CURRENT_TIMESTAMP
            FROM _tmp_hist
            ON CONFLICT(history_key) DO UPDATE SET
                price = excluded.price,
                original_price = excluded.original_price,
                discount_percent = excluded.discount_percent,
                flash_sale = excluded.flash_sale,
                stock_available = excluded.stock_available,
                changed = excluded.changed,
                recorded_time = excluded.recorded_time,
                data_source = excluded.data_source
            """,
        )
        return hist.height

    def upsert_promotion_history(self, df: pl.DataFrame) -> int:
        if df.is_empty():
            return 0
        cols = [
            "promo_key", "product_key", "variant_key", "obs_date", "original_price",
            "listing_price", "discount_pct", "flash_sale_verified", "voucher_signal",
            "combo_signal", "gift_signal", "purchase_conditions",
            "manual_voucher_input", "manual_purchase_conditions",
            "verified_fields_json", "inferred_fields_json", "manual_fields_json", "unavailable_fields_json",
            "checkout_price_verified", "data_source",
        ]
        promos = df.select(cols).unique(subset=["promo_key"], keep="last")
        self._exec_with_tmp(
            "_tmp_promos",
            promos.to_arrow(),
            """
            INSERT INTO promotion_history (
                promo_key, product_key, variant_key, obs_date, original_price,
                listing_price, discount_pct, flash_sale_verified, voucher_signal,
                combo_signal, gift_signal, purchase_conditions,
                manual_voucher_input, manual_purchase_conditions,
                verified_fields_json, inferred_fields_json, manual_fields_json, unavailable_fields_json,
                checkout_price_verified, data_source, updated_at
            )
            SELECT
                promo_key, product_key, variant_key, obs_date, original_price,
                listing_price, discount_pct, flash_sale_verified, voucher_signal,
                combo_signal, gift_signal, purchase_conditions,
                manual_voucher_input, manual_purchase_conditions,
                verified_fields_json, inferred_fields_json, manual_fields_json, unavailable_fields_json,
                checkout_price_verified, data_source, now()
            FROM _tmp_promos
            ON CONFLICT(promo_key) DO UPDATE SET
                original_price = excluded.original_price,
                listing_price = excluded.listing_price,
                discount_pct = excluded.discount_pct,
                flash_sale_verified = excluded.flash_sale_verified,
                voucher_signal = excluded.voucher_signal,
                combo_signal = excluded.combo_signal,
                gift_signal = excluded.gift_signal,
                purchase_conditions = excluded.purchase_conditions,
                manual_voucher_input = COALESCE(promotion_history.manual_voucher_input, excluded.manual_voucher_input),
                manual_purchase_conditions = COALESCE(promotion_history.manual_purchase_conditions, excluded.manual_purchase_conditions),
                verified_fields_json = excluded.verified_fields_json,
                inferred_fields_json = excluded.inferred_fields_json,
                manual_fields_json = COALESCE(promotion_history.manual_fields_json, excluded.manual_fields_json),
                unavailable_fields_json = excluded.unavailable_fields_json,
                checkout_price_verified = excluded.checkout_price_verified,
                updated_at = excluded.updated_at
            """,
        )
        return promos.height

    def insert_exceptions(self, df: pl.DataFrame) -> int:
        if df.is_empty():
            return 0
        cols = [
            "exception_id", "run_id", "product_key", "platform", "shop_id", "item_id",
            "rule_code", "severity", "field_name", "observed_value", "message", "status",
        ]
        ex = df.select(cols).unique(subset=["exception_id"], keep="last")
        self.conn.register("_tmp_ex", ex.to_arrow())
        self.conn.execute(
            """
            INSERT INTO exception_queue (
                exception_id, run_id, product_key, platform, shop_id, item_id,
                rule_code, severity, field_name, observed_value, message, status, created_at, updated_at
            )
            SELECT
                exception_id, run_id, product_key, platform, shop_id, item_id,
                rule_code, severity, field_name, observed_value, message, status, now(), now()
            FROM _tmp_ex
            ON CONFLICT(exception_id) DO UPDATE SET
                observed_value = excluded.observed_value,
                message = excluded.message,
                updated_at = excluded.updated_at
            """
        )
        self.conn.unregister("_tmp_ex")
        return ex.height

    # ------------------------------------------------------------------
    # Manual Mapping & Corrections
    # ------------------------------------------------------------------
    def apply_manual_mappings(self, mappings: list[dict[str, Any]]) -> int:
        """Persist manual mappings and apply them to product_master / variant_master / exception_queue."""
        applied = 0
        allowed_product_fields = {
            "brand", "product_family", "segment", "product_type",
            "pack_size_value", "pack_size_unit", "pack_count", "comparable_group",
            "category_name", "subcategory", "relevance_status", "target_animal",
            "weight_range", "strength_dosage",
        }
        for m in mappings:
            mapping_type = str(m.get("mapping_type", "")).strip()
            platform = str(m.get("platform", "shopee_vn")).strip() or "shopee_vn"
            target_key = str(m.get("target_key", "")).strip()
            field_name = str(m.get("field_name", "")).strip()
            override_value = m.get("override_value")
            notes = str(m.get("notes", "") or "")
            updated_by = str(m.get("updated_by", "excel_user") or "excel_user")
            if not target_key or not field_name or override_value in (None, ""):
                continue

            mapping_id = f"{mapping_type}:{platform}:{target_key}:{field_name}"
            self.conn.execute(
                """
                INSERT INTO manual_mapping (
                    mapping_id, mapping_type, platform, target_key, field_name, override_value, notes, updated_by, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, now())
                ON CONFLICT(mapping_id) DO UPDATE SET
                    override_value = excluded.override_value,
                    notes = excluded.notes,
                    updated_by = excluded.updated_by,
                    updated_at = excluded.updated_at
                """,
                [mapping_id, mapping_type, platform, target_key, field_name, str(override_value), notes, updated_by],
            )

            if mapping_type == "brand_alias":
                # target_key is raw_brand or keyword, override_value is canonical brand
                self.conn.execute(
                    """
                    UPDATE product_master
                    SET brand = ?, brand_source = 'manual_brand_alias', is_manual_locked = TRUE, updated_at = CURRENT_TIMESTAMP
                    WHERE platform = ? AND LOWER(brand) = LOWER(?)
                    """,
                    [str(override_value), platform, target_key],
                )
            elif mapping_type in ("product_mapping", "manual_correction") and field_name in allowed_product_fields:
                self.conn.execute(
                    f"""
                    UPDATE product_master
                    SET {field_name} = ?, is_manual_locked = TRUE,
                        brand_source = CASE WHEN ? = 'brand' THEN 'manual' ELSE brand_source END,
                        updated_at = CURRENT_TIMESTAMP
                    WHERE product_key = ?
                    """,
                    [override_value, field_name, target_key],
                )
            elif mapping_type == "manual_promotion" and field_name in ("manual_voucher_input", "manual_purchase_conditions"):
                self.conn.execute(
                    f"""
                    UPDATE promotion_history
                    SET {field_name} = ?, manual_fields_json = '["{field_name}"]', updated_at = now()
                    WHERE product_key = ?
                    """,
                    [str(override_value), target_key],
                )
            elif mapping_type == "exception_resolution":
                self.conn.execute(
                    """
                    UPDATE exception_queue
                    SET status = ?, resolution_note = ?, updated_at = CURRENT_TIMESTAMP
                    WHERE exception_id = ?
                    """,
                    [str(override_value), notes, target_key],
                )
            applied += 1
        return applied

    # ------------------------------------------------------------------
    # Official Category Master & Addlivetag Reconciliation
    # ------------------------------------------------------------------
    def upsert_official_categories(self, df: pl.DataFrame) -> int:
        """Incremental taxonomy sync detecting new, renamed, moved, and inactive categories."""
        if df.is_empty():
            return 0
        cols = ["category_id", "category_name", "level", "parent_id", "is_leaf", "path_ids", "path_names", "mtime", "source"]
        cats = df.select(cols).unique(subset=["category_id"], keep="last")
        version = f"v{datetime.now().strftime('%Y%m%d_%H%M%S')}"

        existing_df = self.query_df(
            "SELECT category_id, category_name, parent_id, is_active FROM official_category_master"
        )
        existing_map = {
            r["category_id"]: (r["category_name"], r["parent_id"], bool(r["is_active"]))
            for r in existing_df.iter_rows(named=True)
        }
        incoming_ids = set(cats["category_id"].to_list())
        new_cnt = renamed_cnt = moved_cnt = 0
        for r in cats.iter_rows(named=True):
            cid = r["category_id"]
            if cid not in existing_map:
                new_cnt += 1
            else:
                old_name, old_parent, _ = existing_map[cid]
                if old_name != r["category_name"]:
                    renamed_cnt += 1
                if (old_parent or "") != (r["parent_id"] or ""):
                    moved_cnt += 1

        inactivate_ids = [cid for cid, (_, _, active) in existing_map.items() if cid not in incoming_ids and active]
        inactivated_cnt = len(inactivate_ids)
        if inactivate_ids:
            placeholders = ", ".join(["?"] * len(inactivate_ids))
            self.conn.execute(
                f"UPDATE official_category_master SET is_active = FALSE, updated_at = now() WHERE category_id IN ({placeholders})",
                inactivate_ids,
            )

        cats_v = cats.with_columns(
            [
                pl.lit(True).alias("is_active"),
                pl.lit(version).alias("taxonomy_version"),
            ]
        )
        self.conn.register("_tmp_cats", cats_v.to_arrow())
        self.conn.execute(
            """
            INSERT INTO official_category_master (
                category_id, category_name, level, parent_id, is_leaf, path_ids, path_names, mtime, source, is_active, taxonomy_version, updated_at
            )
            SELECT category_id, category_name, level, parent_id, is_leaf, path_ids, path_names, mtime, source, is_active, taxonomy_version, now()
            FROM _tmp_cats
            ON CONFLICT(category_id) DO UPDATE SET
                category_name = excluded.category_name,
                level = excluded.level,
                parent_id = excluded.parent_id,
                is_leaf = excluded.is_leaf,
                path_ids = excluded.path_ids,
                path_names = excluded.path_names,
                mtime = excluded.mtime,
                source = excluded.source,
                is_active = TRUE,
                taxonomy_version = excluded.taxonomy_version,
                updated_at = excluded.updated_at
            """
        )
        self.conn.unregister("_tmp_cats")

        self.conn.execute(
            """
            INSERT INTO taxonomy_sync_log (sync_id, taxonomy_version, source, total_nodes, new_count, renamed_count, moved_count, inactivated_count, synced_at)
            VALUES (?, ?, 'shopee_seller_edu_v3', ?, ?, ?, ?, ?, now())
            """,
            [f"sync_{version}_{uuid.uuid4().hex[:6]}", version, cats.height, new_cnt, renamed_cnt, moved_cnt, inactivated_cnt],
        )
        return cats.height

    def reconcile_official_vs_addlivetag(self, platform: str = "shopee_vn") -> dict[str, Any]:
        """
        Reconcile Addlivetag observed cat_ids in product_master against official_category_master
        using actual product evidence. Never assumes IDs are interchangeable without evidence.
        """
        obs_df = self.query_df(
            """
            SELECT p.cat_id AS addlivetag_cat_id,
                   COUNT(*) AS product_evidence_count,
                   MIN(p.product_name) AS sample_product_name,
                   o.category_id AS official_category_id,
                   o.category_name AS official_category_name,
                   o.level AS official_level,
                   o.path_names AS official_path_names
            FROM product_master p
            LEFT JOIN official_category_master o ON p.cat_id = o.category_id
            WHERE p.platform = ? AND p.cat_id IS NOT NULL AND p.cat_id != ''
            GROUP BY p.cat_id, o.category_id, o.category_name, o.level, o.path_names
            """,
            [platform],
        )
        matched = []
        unmatched = []
        for r in obs_df.iter_rows(named=True):
            status = "VERIFIED_EXACT_ID" if r["official_category_id"] else "UNMATCHED_ADDLIVETAG_ID"
            rec_id = f"{platform}:{r['addlivetag_cat_id']}"
            self.conn.execute(
                """
                INSERT INTO category_reconciliation (
                    reconciliation_id, platform, addlivetag_cat_id, official_category_id,
                    official_category_name, official_level, official_path_names,
                    product_evidence_count, sample_product_name, reconciliation_status, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, now())
                ON CONFLICT(reconciliation_id) DO UPDATE SET
                    official_category_id = excluded.official_category_id,
                    official_category_name = excluded.official_category_name,
                    official_level = excluded.official_level,
                    official_path_names = excluded.official_path_names,
                    product_evidence_count = excluded.product_evidence_count,
                    sample_product_name = excluded.sample_product_name,
                    reconciliation_status = excluded.reconciliation_status,
                    updated_at = excluded.updated_at
                """,
                [
                    rec_id, platform, r["addlivetag_cat_id"], r["official_category_id"],
                    r["official_category_name"], r["official_level"], r["official_path_names"],
                    int(r["product_evidence_count"]), r["sample_product_name"], status,
                ],
            )
            entry = {
                "addlivetag_cat_id": r["addlivetag_cat_id"],
                "official_category_id": r["official_category_id"],
                "official_category_name": r["official_category_name"],
                "official_level": r["official_level"],
                "product_evidence_count": int(r["product_evidence_count"]),
                "status": status,
            }
            if status == "VERIFIED_EXACT_ID":
                matched.append(entry)
            else:
                unmatched.append(entry)
        return {"matched": matched, "unmatched": unmatched, "total_observed_cat_ids": obs_df.height}

    # ------------------------------------------------------------------
    # Shop Benchmark Profiles
    # ------------------------------------------------------------------
    def save_shop_benchmark_profile(
        self,
        profile_id: str,
        target_shop_input: str,
        target_shop_id: str,
        target_shop_name: str,
        competitor_scope: str,
        competitor_shop_ids: list[str],
        matching_mode: str,
        category_filter: str = "All",
        watchlist_keys: list[str] | None = None,
    ) -> None:
        self.conn.execute(
            """
            INSERT INTO shop_benchmark_profile (
                profile_id, target_shop_input, target_shop_id, target_shop_name,
                competitor_scope, competitor_shop_ids_json, matching_mode,
                category_filter, watchlist_keys_json, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, now())
            ON CONFLICT(profile_id) DO UPDATE SET
                target_shop_input = excluded.target_shop_input,
                target_shop_id = excluded.target_shop_id,
                target_shop_name = excluded.target_shop_name,
                competitor_scope = excluded.competitor_scope,
                competitor_shop_ids_json = excluded.competitor_shop_ids_json,
                matching_mode = excluded.matching_mode,
                category_filter = excluded.category_filter,
                watchlist_keys_json = excluded.watchlist_keys_json,
                updated_at = excluded.updated_at
            """,
            [
                profile_id, target_shop_input, target_shop_id, target_shop_name,
                competitor_scope, json.dumps(competitor_shop_ids), matching_mode,
                category_filter, json.dumps(watchlist_keys or []),
            ],
        )

    def list_shop_benchmark_profiles(self) -> list[dict[str, Any]]:
        df = self.query_df("SELECT * FROM shop_benchmark_profile ORDER BY updated_at DESC")
        return df.to_dicts() if not df.is_empty() else []

    # ------------------------------------------------------------------
    # Platform Connections & Research Checkpoints
    # ------------------------------------------------------------------
    def upsert_platform_connection(
        self,
        platform: str,
        state: str,
        profile_dir: str,
        detail: str = "",
        authenticated_now: bool = False,
    ) -> None:
        self.conn.execute(
            """
            INSERT INTO platform_connection (
                platform, state, profile_dir, last_checked_at, last_authenticated_at, detail, updated_at
            ) VALUES (?, ?, ?, now(), CASE WHEN ? THEN now() ELSE NULL END, ?, now())
            ON CONFLICT(platform) DO UPDATE SET
                state = excluded.state,
                profile_dir = excluded.profile_dir,
                last_checked_at = excluded.last_checked_at,
                last_authenticated_at = CASE WHEN ? THEN now() ELSE platform_connection.last_authenticated_at END,
                detail = excluded.detail,
                updated_at = excluded.updated_at
            """,
            [platform, state, profile_dir, authenticated_now, detail, authenticated_now],
        )

    def get_platform_connection(self, platform: str) -> dict[str, Any] | None:
        df = self.query_df("SELECT * FROM platform_connection WHERE platform = ? LIMIT 1", [platform])
        return df.row(0, named=True) if not df.is_empty() else None

    def save_research_checkpoint(
        self,
        checkpoint_id: str,
        platform: str,
        task_type: str,
        target_input: str,
        config_dict: dict[str, Any] | None = None,
        completed_keys: list[str] | None = None,
        status: str = "PENDING",
    ) -> None:
        self.conn.execute(
            """
            INSERT INTO research_checkpoint (
                checkpoint_id, platform, task_type, target_input, config_json, completed_keys_json, status, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, now(), now())
            ON CONFLICT(checkpoint_id) DO UPDATE SET
                completed_keys_json = excluded.completed_keys_json,
                status = excluded.status,
                updated_at = excluded.updated_at
            """,
            [
                checkpoint_id, platform, task_type, target_input,
                json.dumps(config_dict or {}), json.dumps(completed_keys or []), status,
            ],
        )

    def get_pending_checkpoint(self, platform: str = "shopee_vn") -> dict[str, Any] | None:
        df = self.query_df(
            "SELECT * FROM research_checkpoint WHERE platform = ? AND status = 'PENDING' ORDER BY updated_at DESC LIMIT 1",
            [platform],
        )
        return df.row(0, named=True) if not df.is_empty() else None

    def mark_checkpoint_completed(self, checkpoint_id: str) -> None:
        self.conn.execute(
            "UPDATE research_checkpoint SET status = 'COMPLETED', updated_at = now() WHERE checkpoint_id = ?",
            [checkpoint_id],
        )

    # ------------------------------------------------------------------
    # Campaign Calendar, Time Slots, Priority Tiers & Intraday Observations
    # ------------------------------------------------------------------
    def upsert_campaign(
        self,
        campaign_id: str,
        campaign_name: str,
        campaign_type: str,
        start_at: str,
        end_at: str,
        platform: str = "shopee_vn",
        category_scope: str = "All",
        brand_scope: str = "All",
        shop_scope: str = "All",
        product_scope: str = "All",
        is_active: bool = True,
    ) -> None:
        self.conn.execute(
            """
            INSERT INTO campaign_calendar (
                campaign_id, campaign_name, campaign_type, platform, start_at, end_at,
                timezone, category_scope, brand_scope, shop_scope, product_scope, is_active, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, 'Asia/Ho_Chi_Minh', ?, ?, ?, ?, ?, now())
            ON CONFLICT(campaign_id) DO UPDATE SET
                campaign_name = excluded.campaign_name,
                campaign_type = excluded.campaign_type,
                start_at = excluded.start_at,
                end_at = excluded.end_at,
                category_scope = excluded.category_scope,
                brand_scope = excluded.brand_scope,
                shop_scope = excluded.shop_scope,
                product_scope = excluded.product_scope,
                is_active = excluded.is_active,
                updated_at = excluded.updated_at
            """,
            [campaign_id, campaign_name, campaign_type, platform, start_at, end_at, category_scope, brand_scope, shop_scope, product_scope, is_active],
        )

    def upsert_time_slot(
        self,
        slot_id: str,
        campaign_id: str,
        slot_label: str,
        slot_start: str,
        slot_end: str,
        pre_slot_minutes: int = 5,
        post_slot_minutes: int = 5,
    ) -> None:
        self.conn.execute(
            """
            INSERT INTO campaign_time_slot (slot_id, campaign_id, slot_label, slot_start, slot_end, pre_slot_minutes, post_slot_minutes, is_active)
            VALUES (?, ?, ?, ?, ?, ?, ?, TRUE)
            ON CONFLICT(slot_id) DO UPDATE SET
                slot_label = excluded.slot_label,
                slot_start = excluded.slot_start,
                slot_end = excluded.slot_end,
                pre_slot_minutes = excluded.pre_slot_minutes,
                post_slot_minutes = excluded.post_slot_minutes
            """,
            [slot_id, campaign_id, slot_label, slot_start, slot_end, pre_slot_minutes, post_slot_minutes],
        )

    def set_product_priority(self, product_key: str, priority_tier: str, reason: str = "") -> None:
        self.conn.execute(
            """
            INSERT INTO product_priority (product_key, priority_tier, reason, updated_at)
            VALUES (?, ?, ?, now())
            ON CONFLICT(product_key) DO UPDATE SET
                priority_tier = excluded.priority_tier,
                reason = excluded.reason,
                updated_at = excluded.updated_at
            """,
            [product_key, priority_tier, reason],
        )

    def insert_intraday_observations(self, df: pl.DataFrame) -> int:
        if df.is_empty():
            return 0
        cols = [
            "obs_id", "platform", "shop_id", "product_id", "sku_id",
            "observed_at", "source_updated_at", "campaign_id", "time_slot_id",
            "original_price", "listing_price", "verified_sku_price", "price_type",
            "promotion_evidence", "data_source", "freshness_status", "collection_run_id",
        ]
        obs = df.select(cols).unique(subset=["obs_id"], keep="last")
        self.conn.register("_tmp_intraday", obs.to_arrow())
        self.conn.execute(
            """
            INSERT INTO intraday_price_observation
            SELECT * FROM _tmp_intraday
            ON CONFLICT(obs_id) DO NOTHING
            """
        )
        self.conn.unregister("_tmp_intraday")
        return obs.height

    def update_schedule_job_state(self, job_name: str, cadence: str, status: str, notes: str = "", recovered: int = 0) -> None:
        self.conn.execute(
            """
            INSERT INTO schedule_job_state (job_name, cadence, last_run_at, last_status, missed_runs_recovered, notes, updated_at)
            VALUES (?, ?, now(), ?, ?, ?, now())
            ON CONFLICT(job_name) DO UPDATE SET
                last_run_at = excluded.last_run_at,
                last_status = excluded.last_status,
                missed_runs_recovered = schedule_job_state.missed_runs_recovered + excluded.missed_runs_recovered,
                notes = excluded.notes,
                updated_at = excluded.updated_at
            """,
            [job_name, cadence, status, recovered, notes],
        )

    # ------------------------------------------------------------------
    # Query Helpers
    # ------------------------------------------------------------------
    def query_df(self, sql: str, params: list[Any] | None = None) -> pl.DataFrame:
        with self.conn.cursor() as cur:
            cur.execute(sql, params or [])
            return pl.from_arrow(cur.to_arrow_table())

    def get_table_counts(self) -> dict[str, int]:
        tables = [
            "product_master", "seller_master", "variant_master",
            "price_snapshot", "price_history", "promotion_history",
            "research_configuration", "manual_mapping", "exception_queue", "run_log",
        ]
        counts: dict[str, int] = {}
        for t in tables:
            counts[t] = self.conn.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]
        return counts
