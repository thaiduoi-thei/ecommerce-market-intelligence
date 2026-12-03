"""Campaign Calendar, Time-Slot Phase Detection, Priority Tiers, and Freshness Classification."""

from __future__ import annotations

from datetime import datetime, time as dt_time, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from src.db.repository import MarketRepository

VN_TZ = ZoneInfo("Asia/Ho_Chi_Minh")

CAMPAIGN_TYPES = [
    "Payday",
    "Double Day",
    "Mega Campaign",
    "Brand Day",
    "Super Brand Day",
    "Flash Sale",
    "Preheat",
    "Custom Campaign",
]

PRIORITY_TIERS: dict[str, dict[str, Any]] = {
    "P0": {"label": "Hero & Direct Competitors", "bau_target": "twice_daily", "campaign_target": "15-30_min", "effective_min_interval_min": 180},
    "P1": {"label": "Watchlist & Key Competitors", "bau_target": "daily", "campaign_target": "hourly", "effective_min_interval_min": 180},
    "P2": {"label": "Active Category Products", "bau_target": "daily", "campaign_target": "4-6_hours", "effective_min_interval_min": 240},
    "P3": {"label": "Reference Products", "bau_target": "weekly", "campaign_target": "on_demand", "effective_min_interval_min": 1440},
}


def now_vn() -> datetime:
    return datetime.now(VN_TZ).replace(tzinfo=None)


def classify_freshness_status(
    data_source: str,
    price_changed: bool | None = None,
    is_duplicate: bool = False,
) -> str:
    """Strictly separate fresh verified changes from cached, stale, or unavailable responses."""
    if is_duplicate:
        return "DUPLICATE_INGESTION"
    ds = (data_source or "").lower()
    if ds in ("not_found", "gone", "error", "unavailable"):
        return "SOURCE_UNAVAILABLE"
    if "stale" in ds:
        return "STALE_DATA"
    if "cache" in ds:
        return "CACHED_RESPONSE"
    if ds in ("api", "addlivetag_api", "addlivetag_market+batch_api"):
        if price_changed is True:
            return "FRESH_CHANGED"
        if price_changed is False:
            return "FRESH_UNCHANGED"
        return "FRESH_UNCHANGED"
    return "UNKNOWN_FRESHNESS"


def _parse_hhmm(hhmm: str) -> dt_time:
    parts = hhmm.strip().split(":")
    return dt_time(int(parts[0]), int(parts[1]))


def determine_slot_phase(now_dt: datetime, slot_start: str, slot_end: str, pre_min: int = 5, post_min: int = 5) -> str | None:
    """Classify current time relative to a campaign time slot (PRE_SLOT, SLOT_START, IN_SLOT, PRE_CLOSE, POST_SLOT)."""
    t_now = now_dt.time()
    s_dt = datetime.combine(now_dt.date(), _parse_hhmm(slot_start))
    e_dt = datetime.combine(now_dt.date(), _parse_hhmm(slot_end))
    if e_dt <= s_dt:
        e_dt += timedelta(days=1)

    pre_start = (s_dt - timedelta(minutes=pre_min)).time()
    start_window_end = (s_dt + timedelta(minutes=10)).time()
    pre_close_start = (e_dt - timedelta(minutes=pre_min)).time()
    post_end = (e_dt + timedelta(minutes=post_min)).time()

    if pre_start <= t_now < s_dt.time():
        return "PRE_SLOT"
    if s_dt.time() <= t_now <= start_window_end:
        return "SLOT_START"
    if start_window_end < t_now < pre_close_start:
        return "IN_SLOT"
    if pre_close_start <= t_now <= e_dt.time():
        return "PRE_CLOSE"
    if e_dt.time() < t_now <= post_end:
        return "POST_SLOT"
    return None


def get_active_campaign_context(repo: MarketRepository, ref_dt: datetime | None = None) -> dict[str, Any]:
    """Return active operating mode (BAU vs CAMPAIGN), active campaigns, and active time-slot phases."""
    cur_dt = ref_dt or now_vn()
    df = repo.query_df(
        "SELECT * FROM campaign_calendar WHERE is_active = TRUE AND start_at <= ? AND end_at >= ?",
        [cur_dt, cur_dt],
    )
    if df.is_empty():
        return {"operating_mode": "BAU", "active_campaigns": [], "active_slots": [], "campaign_id": None, "time_slot_id": None}

    campaigns = df.to_dicts()
    active_slots: list[dict[str, Any]] = []
    for c in campaigns:
        slots_df = repo.query_df(
            "SELECT * FROM campaign_time_slot WHERE campaign_id = ? AND is_active = TRUE",
            [c["campaign_id"]],
        )
        for s in slots_df.to_dicts():
            phase = determine_slot_phase(cur_dt, s["slot_start"], s["slot_end"], s["pre_slot_minutes"], s["post_slot_minutes"])
            if phase:
                active_slots.append({**s, "phase": phase})

    return {
        "operating_mode": "CAMPAIGN",
        "active_campaigns": campaigns,
        "active_slots": active_slots,
        "campaign_id": campaigns[0]["campaign_id"],
        "time_slot_id": active_slots[0]["slot_id"] if active_slots else None,
        "slot_phase": active_slots[0]["phase"] if active_slots else None,
    }
