"""Addlivetag Data API collector for Shopee Vietnam (documented contracts only)."""

from __future__ import annotations

import hashlib
import json
import time
from datetime import datetime
from pathlib import Path
from typing import Any

import httpx
import polars as pl

from src.collectors.base import CollectorResult, PlatformCollector
from src.config import (
    ADDLIVETAG_API_KEY,
    ADDLIVETAG_BASE_URL,
    CACHE_TTL_SECONDS,
    RATE_LIMIT_RPS,
    RAW_DATA_DIR,
    REQUEST_TIMEOUT_SECONDS,
    ResearchConfig,
)


class AddlivetagShopeeCollector(PlatformCollector):
    """Shopee Vietnam collector backed by data.addlivetag.com documented endpoints."""

    platform = "shopee_vn"

    def __init__(
        self,
        api_key: str = ADDLIVETAG_API_KEY,
        base_url: str = ADDLIVETAG_BASE_URL,
        raw_dir: Path = RAW_DATA_DIR,
        cache_ttl_seconds: int = CACHE_TTL_SECONDS,
        rate_limit_rps: float = RATE_LIMIT_RPS,
        timeout_seconds: float = REQUEST_TIMEOUT_SECONDS,
    ) -> None:
        self.api_key = (api_key or "").strip()
        self.base_url = base_url.rstrip("/")
        self.raw_dir = Path(raw_dir)
        self.cache_dir = self.raw_dir / "_cache"
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        self.cache_ttl_seconds = cache_ttl_seconds
        self.min_interval = 1.0 / max(rate_limit_rps, 0.2)
        self.timeout_seconds = timeout_seconds
        self._last_request_ts = 0.0

    def get_auth_status(self) -> dict[str, Any]:
        if not self.api_key:
            return {
                "platform": self.platform,
                "authenticated": False,
                "reason": "Missing ADDLIVETAG_API_KEY in .env",
            }
        return {"platform": self.platform, "authenticated": True, "reason": "API key configured"}

    def _throttle(self) -> None:
        elapsed = time.monotonic() - self._last_request_ts
        if elapsed < self.min_interval:
            time.sleep(self.min_interval - elapsed)
        self._last_request_ts = time.monotonic()

    def _cache_key(self, endpoint: str, params: dict[str, Any]) -> Path:
        raw = json.dumps({"endpoint": endpoint, "params": params}, sort_keys=True, ensure_ascii=False)
        digest = hashlib.sha256(raw.encode("utf-8")).hexdigest()[:24]
        return self.cache_dir / f"{digest}.json"

    def _request_json(
        self,
        method: str,
        endpoint: str,
        run_id: str,
        tag: str,
        params: dict[str, Any] | None = None,
        json_body: dict[str, Any] | None = None,
        use_cache: bool = True,
        max_retries: int = 3,
    ) -> tuple[dict[str, Any], str | None]:
        """Execute HTTP request with rate-limiting, TTL cache, retry, and raw preservation."""
        if not self.api_key:
            raise RuntimeError("ADDLIVETAG_API_KEY is required for live API requests.")

        cache_payload = json_body if json_body is not None else (params or {})
        cache_file = self._cache_key(endpoint, cache_payload)
        if use_cache and cache_file.exists():
            age = time.time() - cache_file.stat().st_mtime
            if age <= self.cache_ttl_seconds:
                with open(cache_file, "r", encoding="utf-8-sig") as f:
                    return json.load(f), str(cache_file)

        url = f"{self.base_url}/{endpoint.lstrip('/')}"
        headers = {"X-API-Key": self.api_key, "Accept": "application/json"}

        last_err: Exception | None = None
        for attempt in range(max_retries):
            self._throttle()
            try:
                with httpx.Client(timeout=self.timeout_seconds) as client:
                    if method.upper() == "GET":
                        resp = client.get(url, headers=headers, params=params)
                    else:
                        resp = client.post(url, headers=headers, params=params, json=json_body)

                if resp.status_code in (429, 500, 502, 503, 504):
                    time.sleep(2.0 ** attempt)
                    continue
                resp.raise_for_status()
                data = resp.json()

                # Preserve raw response
                run_raw_dir = self.raw_dir / run_id
                run_raw_dir.mkdir(parents=True, exist_ok=True)
                raw_path = run_raw_dir / f"{tag}_{int(time.time() * 1000)}.json"
                with open(raw_path, "w", encoding="utf-8") as f:
                    json.dump(data, f, ensure_ascii=False, indent=2)

                with open(cache_file, "w", encoding="utf-8") as f:
                    json.dump(data, f, ensure_ascii=False)

                return data, str(raw_path)
            except Exception as exc:
                last_err = exc
                time.sleep(1.5 * (attempt + 1))

        raise RuntimeError(f"Addlivetag API request failed for {endpoint}: {last_err}")

    def validate_capabilities(self) -> dict[str, bool]:
        if not self.api_key:
            return {
                "live_api": False,
                "market_search": False,
                "product_detail_batch": False,
                "price_history": False,
                "sku_variants": False,
            }
        caps = {
            "live_api": True,
            "market_search": False,
            "product_detail_batch": False,
            "price_history": False,
            "sku_variants": False,  # Addlivetag productInfo is listing-level only
        }
        try:
            res, _ = self._request_json(
                "GET",
                "search/market.php",
                run_id="capability_check",
                tag="market_probe",
                params={"q": "test", "limit": 1, "offset": 0},
                use_cache=True,
                max_retries=1,
            )
            caps["market_search"] = isinstance(res, dict) and res.get("status") != "error"
        except Exception:
            caps["market_search"] = False

        try:
            res, _ = self._request_json(
                "POST",
                "price-tracking/history.php",
                run_id="capability_check",
                tag="history_probe",
                json_body={"item_ids": ["19556245088"], "days": 7, "type": "price", "format": "points"},
                use_cache=True,
                max_retries=1,
            )
            caps["price_history"] = isinstance(res, dict) and res.get("status") == "success"
        except Exception:
            caps["price_history"] = False

        try:
            res, _ = self._request_json(
                "POST",
                "product-data/product-data-batch.php",
                run_id="capability_check",
                tag="batch_probe",
                json_body={"item_ids": ["19556245088"]},
                use_cache=True,
                max_retries=1,
            )
            caps["product_detail_batch"] = isinstance(res, dict) and res.get("status") != "error"
        except Exception:
            caps["product_detail_batch"] = False

        return caps

    def collect(
        self,
        config: ResearchConfig,
        run_id: str,
        existing_keys: set[str] | None = None,
    ) -> CollectorResult:
        if not self.api_key:
            raise RuntimeError("Cannot run live collection without ADDLIVETAG_API_KEY.")

        existing_keys = existing_keys or set()
        raw_files: list[str] = []
        notes: list[str] = []
        discovered_items: dict[str, dict[str, Any]] = {}

        excl_lower = [k.lower() for k in config.excluded_keywords if k]
        keywords = config.seed_keywords or ([config.category_name] if config.category_name else [])
        if not keywords:
            raise ValueError(
                "Addlivetag search/market.php requires a non-empty keyword `q` (category-only discovery without `q` returns HTTP 400 missing_query). "
                "Provide at least one seed_keyword or category_name."
            )

        retrieved_total = 0
        duplicates_total = 0
        pages_fetched = 0
        pagination_completed = True
        api_catalog_counts: dict[str, int] = {}

        # 1. Market Search Discovery (offset-based pagination, verified limit <= 200)
        for kw_idx, kw in enumerate(keywords):
            offset = 0
            page_limit = min(200, config.max_items)
            while len(discovered_items) < config.max_items:
                params: dict[str, Any] = {
                    "q": kw,
                    "limit": page_limit,
                    "offset": offset,
                }
                if config.category_id:
                    params["cat_id"] = config.category_id
                if config.price_min is not None:
                    params["price_min"] = int(config.price_min)
                if config.price_max is not None:
                    params["price_max"] = int(config.price_max)

                payload, raw_path = self._request_json(
                    "GET",
                    "search/market.php",
                    run_id=run_id,
                    tag=f"market_kw{kw_idx}_off{offset}",
                    params=params,
                )
                pages_fetched += 1
                if raw_path:
                    raw_files.append(raw_path)

                mkt = payload.get("market") or {}
                if mkt.get("totalProducts") is not None:
                    api_catalog_counts[kw] = int(mkt["totalProducts"])

                products = payload.get("products") or []
                if not products:
                    break

                retrieved_total += len(products)
                for p in products:
                    item_id = str(p.get("itemId") or "")
                    shop_id = str(p.get("shopId") or "")
                    pname = str(p.get("productName") or "")
                    sname = str(p.get("shopName") or "")
                    if not item_id or not shop_id:
                        continue
                    if excl_lower and any(ex in pname.lower() for ex in excl_lower):
                        continue
                    if config.seller_scope == "specific_shops" and config.specific_shop_ids:
                        if shop_id not in {str(s).strip() for s in config.specific_shop_ids}:
                            continue
                    elif config.seller_scope == "official_mall":
                        if not any(tok in sname.lower() for tok in ("official", "mall", "flagship", "chính hãng")):
                            continue
                    key = f"{self.platform}:{shop_id}:{item_id}"
                    if key in discovered_items:
                        duplicates_total += 1
                    discovered_items[key] = p
                    if len(discovered_items) >= config.max_items:
                        pagination_completed = False
                        break

                if len(products) < page_limit:
                    break
                offset += page_limit

        # 2. Batch Product Detail Enrichment (listing-level: catName, lastUpdate, latestPriceHistory)
        batch_details: dict[str, dict[str, Any]] = {}
        all_item_ids = [str(v.get("itemId")) for v in discovered_items.values() if v.get("itemId")]
        batch_chunk = min(config.batch_size, 100)
        for i in range(0, len(all_item_ids), batch_chunk):
            chunk = all_item_ids[i : i + batch_chunk]
            try:
                b_payload, raw_path = self._request_json(
                    "POST",
                    "product-data/product-data-batch.php",
                    run_id=run_id,
                    tag=f"batch_b{i // batch_chunk}",
                    json_body={"item_ids": chunk},
                )
                if raw_path:
                    raw_files.append(raw_path)
                for b_item in b_payload.get("products", []):
                    pinfo = b_item.get("productInfo")
                    if isinstance(pinfo, dict) and b_item.get("itemId"):
                        batch_details[str(b_item["itemId"])] = pinfo
            except Exception as exc:
                notes.append(f"Batch detail chunk {i} failed gracefully: {exc}")

        # 3. Incremental Price History (max 50 item_ids per request)
        target_history_ids = [
            str(v.get("itemId"))
            for k, v in discovered_items.items()
            if k not in existing_keys and v.get("itemId")
        ] or all_item_ids[: min(50, len(all_item_ids))]

        history_rows: list[dict[str, Any]] = []
        meta_rows: list[dict[str, Any]] = []

        for i in range(0, min(len(target_history_ids), config.max_items), 50):
            chunk = target_history_ids[i : i + 50]
            try:
                h_payload, raw_path = self._request_json(
                    "POST",
                    "price-tracking/history.php",
                    run_id=run_id,
                    tag=f"history_b{i // 50}",
                    json_body={
                        "item_ids": chunk,
                        "days": config.history_days,
                        "type": "price",
                        "format": "points",
                    },
                )
                if raw_path:
                    raw_files.append(raw_path)
            except Exception as exc:
                notes.append(f"Price history chunk {i} failed gracefully: {exc}")
                continue

            for item in h_payload.get("items", []):
                item_id = str(item.get("itemId", ""))
                prod = item.get("product") or {}
                shop_id = str(prod.get("shopId", ""))
                price_block = item.get("price") or {}
                all_time = price_block.get("allTime") or {}
                points = price_block.get("points") or []
                meta_rows.append(
                    {
                        "platform": self.platform,
                        "shop_id": shop_id,
                        "item_id": item_id,
                        "history_status": item.get("status", "unknown"),
                        "history_reason": item.get("reason", ""),
                        "points_count": len(points),
                        "last_price_update": all_time.get("lastPriceUpdate"),
                        "current_price_alltime": all_time.get("currentPrice"),
                    }
                )
                for pt in points:
                    history_rows.append(
                        {
                            "platform": self.platform,
                            "shop_id": shop_id,
                            "item_id": item_id,
                            "variant_id": "DEFAULT",
                            "obs_date": pt.get("date"),
                            "price": float(pt["price"]) if pt.get("price") is not None else None,
                            "original_price": float(pt["originalPrice"]) if pt.get("originalPrice") is not None else None,
                            "discount_percent": float(pt["discountPercent"]) if pt.get("discountPercent") is not None else None,
                            "currency": pt.get("currency", "VND"),
                            "flash_sale": bool(pt.get("flashSale", False)),
                            "stock_available": int(pt.get("stockAvailable", 0)) if pt.get("stockAvailable") is not None else None,
                            "changed": bool(pt.get("changed", False)),
                            "recorded_time": pt.get("recordedTime"),
                            "data_source": "addlivetag_history_api",
                        }
                    )

        # 4. Assemble standardized listings DataFrame (listing-level only; no fabricated SKU variants)
        listing_rows = []
        now_iso = datetime.now().isoformat(timespec="seconds")
        for p in discovered_items.values():
            item_id = str(p.get("itemId") or "")
            pinfo = batch_details.get(item_id, {})
            latest_ph = pinfo.get("latestPriceHistory") or {}
            orig_price = latest_ph.get("originalPrice")
            cat_name = config.category_name or pinfo.get("catName") or ""
            freshness = pinfo.get("lastUpdate") or latest_ph.get("recordedTime") or now_iso

            listing_rows.append(
                {
                    "platform": self.platform,
                    "shop_id": str(p.get("shopId") or ""),
                    "item_id": item_id,
                    "variant_id": "DEFAULT",
                    "product_name": str(p.get("productName") or ""),
                    "shop_name": str(p.get("shopName") or ""),
                    "cat_id": str(p.get("catId") or pinfo.get("catId") or config.category_id or ""),
                    "category_name": str(cat_name),
                    "listing_price": float(p.get("price") or 0.0),
                    "original_price": float(orig_price) if orig_price is not None else None,
                    "price_min": float(p.get("priceMin") or p.get("price") or 0.0),
                    "price_max": float(p.get("priceMax") or p.get("price") or 0.0),
                    "price_cv": float(p.get("priceCv") or 0.0),
                    "days_tracked": int(p.get("daysTracked") or 0),
                    "product_link": str(p.get("productLink") or ""),
                    "image_url": str(p.get("imageUrl") or ""),
                    "rating": float(p["rating"]) if p.get("rating") is not None else None,
                    "data_source": "addlivetag_market+batch_api" if pinfo else "addlivetag_market_api",
                    "freshness_at": str(freshness),
                }
            )

        listings_df = pl.DataFrame(listing_rows) if listing_rows else pl.DataFrame()
        history_df = pl.DataFrame(history_rows) if history_rows else pl.DataFrame()
        history_meta_df = pl.DataFrame(meta_rows) if meta_rows else pl.DataFrame()
        notes.append(
            f"Live API discovered {len(listing_rows)} listings, enriched {len(batch_details)} via batch, "
            f"and collected {len(history_rows)} history points."
        )

        coverage = {
            "api_reported_catalog_count": max(api_catalog_counts.values()) if api_catalog_counts else None,
            "api_catalog_by_keyword": api_catalog_counts,
            "retrieved_listings": retrieved_total,
            "unique_listings": len(listing_rows),
            "duplicate_listings": duplicates_total,
            "pages_fetched": pages_fetched,
            "pagination_completed": pagination_completed,
            "history_items_with_data": sum(1 for m in meta_rows if m.get("history_status") == "success"),
            "history_items_requested": len(meta_rows),
            "coverage_note": "Addlivetag crawled warehouse subset only; NOT complete Shopee marketplace coverage.",
        }

        return CollectorResult(
            platform=self.platform,
            run_id=run_id,
            mode="live_api",
            listings_df=listings_df,
            history_df=history_df,
            history_meta_df=history_meta_df,
            capabilities=self.validate_capabilities(),
            coverage=coverage,
            raw_files=raw_files,
            notes=notes,
        )
