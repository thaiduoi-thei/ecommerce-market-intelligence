"""Abstract base collector interface for multi-platform expansion (Shopee, Lazada, TikTok Shop)."""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Any

import polars as pl

from src.config import ResearchConfig


@dataclass
class CollectorResult:
    """Standardized output returned by any platform collector."""

    platform: str
    run_id: str
    mode: str  # 'seed' | 'live_api'
    listings_df: pl.DataFrame
    history_df: pl.DataFrame
    history_meta_df: pl.DataFrame
    capabilities: dict[str, bool] = field(default_factory=dict)
    coverage: dict[str, Any] = field(default_factory=dict)
    raw_files: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)


class PlatformCollector(ABC):
    """Base interface for ecommerce platform collectors."""

    platform: str = "unknown"

    @abstractmethod
    def validate_capabilities(self) -> dict[str, bool]:
        """Validate available API capabilities before enabling them."""

    @abstractmethod
    def collect(self, config: ResearchConfig, run_id: str, existing_keys: set[str] | None = None) -> CollectorResult:
        """Execute discovery, detail/variant, and history collection."""

    def supports_incremental(self) -> bool:
        return True

    def get_auth_status(self) -> dict[str, Any]:
        return {"platform": self.platform, "authenticated": False, "reason": "Not implemented"}
