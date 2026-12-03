"""Application configuration and Research Input schema."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Literal

from dotenv import load_dotenv
from pydantic import BaseModel, Field, field_validator

PROJECT_ROOT = Path(__file__).resolve().parent.parent
load_dotenv(PROJECT_ROOT / ".env", override=False)


def _get_setting(key: str, default: str = "") -> str:
    val = os.getenv(key)
    if val is not None and val.strip() != "":
        return val.strip()
    try:
        import streamlit as st

        if key in st.secrets:
            return str(st.secrets[key]).strip()
    except Exception:
        pass
    return default


DATA_DIR = PROJECT_ROOT / "data"
SEED_DIR = DATA_DIR / "seed"
RAW_DATA_DIR = Path(_get_setting("RAW_DATA_DIR", str(DATA_DIR / "raw")))
if not RAW_DATA_DIR.is_absolute():
    RAW_DATA_DIR = PROJECT_ROOT / RAW_DATA_DIR

_raw_db = _get_setting("DB_PATH", str(DATA_DIR / "market_intel.duckdb"))
if _raw_db.startswith("md:") or _raw_db == ":memory:":
    DB_PATH: Path | str = _raw_db
else:
    _db_p = Path(_raw_db)
    DB_PATH = _db_p if _db_p.is_absolute() else (PROJECT_ROOT / _db_p)

EXCEL_PATH = Path(_get_setting("EXCEL_PATH", str(DATA_DIR / "excel" / "market_intelligence_mapping.xlsx")))
if not EXCEL_PATH.is_absolute():
    EXCEL_PATH = PROJECT_ROOT / EXCEL_PATH

SEED_CSV_PATH = SEED_DIR / "SHOPEE_PET_CATEGORY.csv"
SEED_HISTORY_PATH = SEED_DIR / "SHOPEE_PRICE_HISTORY.json"

ADDLIVETAG_API_KEY = _get_setting("ADDLIVETAG_API_KEY", "")
ADDLIVETAG_BASE_URL = _get_setting("ADDLIVETAG_BASE_URL", "https://data.addlivetag.com").rstrip("/")
REQUEST_TIMEOUT_SECONDS = float(_get_setting("REQUEST_TIMEOUT_SECONDS", "20"))
RATE_LIMIT_RPS = float(_get_setting("RATE_LIMIT_RPS", "2.0"))
CACHE_TTL_SECONDS = int(_get_setting("CACHE_TTL_SECONDS", "10800"))
PUBLIC_READONLY_MODE = _get_setting("PUBLIC_READONLY_MODE", "false").lower() in ("1", "true", "yes")
ADMIN_PASSWORD = _get_setting("ADMIN_PASSWORD", "")


class ResearchConfig(BaseModel):
    """Reusable category-level research input configuration."""

    config_id: str = Field(default="default_research")
    platform: Literal["shopee_vn", "lazada_vn", "tiktok_shop_vn"] = "shopee_vn"
    category_id: str = Field(default="", description="Platform category ID, e.g. 100631")
    category_name: str = Field(default="", description="Human-readable category name")
    subcategory_name: str = Field(default="", description="Optional subcategory filter")
    seed_keywords: list[str] = Field(default_factory=list)
    excluded_keywords: list[str] = Field(default_factory=list)
    reference_brands: list[str] = Field(default_factory=list)
    seller_scope: Literal["all", "official_mall", "top_sellers", "specific_shops"] = "all"
    specific_shop_ids: list[str] = Field(default_factory=list)
    price_min: float | None = Field(default=None, ge=0)
    price_max: float | None = Field(default=None, ge=0)
    max_items: int = Field(default=500, ge=1, le=5000)
    history_days: int = Field(default=90, ge=1, le=730)
    batch_size: int = Field(default=50, ge=1, le=100)
    refresh_frequency: Literal["manual", "daily", "weekly"] = "manual"
    category_rules: dict[str, object] = Field(
        default_factory=dict,
        description="Configurable category relevance, target_entity, product_type, and exclusion rules.",
    )
    is_active: bool = True

    @field_validator("seed_keywords", "excluded_keywords", "reference_brands", "specific_shop_ids", mode="before")
    @classmethod
    def _split_csv_list(cls, v: object) -> list[str]:
        if v is None:
            return []
        if isinstance(v, str):
            return [x.strip() for x in v.split(",") if x.strip()]
        if isinstance(v, list):
            return [str(x).strip() for x in v if str(x).strip()]
        return []
