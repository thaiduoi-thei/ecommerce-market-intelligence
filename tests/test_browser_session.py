"""Tests for Persistent Browser Session, concurrency lock, states, and checkpoints."""

from pathlib import Path

import pytest

from src.browser.session_manager import (
    PLATFORM_CONFIGS,
    PersistentBrowserSession,
    ProfileLockError,
    get_browser_profile_dir,
)
from src.db.repository import MarketRepository


def test_profile_dir_is_isolated_under_localappdata():
    p = get_browser_profile_dir("shopee_vn")
    assert "EcommerceMarketIntelligence" in str(p)
    assert "BrowserProfiles" in str(p)
    assert "Google\\Chrome\\User Data" not in str(p)
    assert set(PLATFORM_CONFIGS.keys()) == {"shopee_vn", "lazada_vn", "tiktok_shop_vn"}


def test_profile_concurrency_lock(tmp_path: Path):
    sess = PersistentBrowserSession("shopee_vn", profile_dir=tmp_path / "ShopeeProfile")
    with sess.acquire_lock():
        with pytest.raises(ProfileLockError):
            with sess.acquire_lock():
                pass


def test_session_state_classification_and_disconnect(tmp_path: Path):
    prof = tmp_path / "ShopeeProfile"
    sess = PersistentBrowserSession("shopee_vn", profile_dir=prof)
    assert sess.check_session()["state"] == "NOT_CONNECTED"

    assert PersistentBrowserSession._classify_page_state("https://shopee.vn/buyer/login", "", False) == "AUTH_REQUIRED"
    assert PersistentBrowserSession._classify_page_state("https://shopee.vn/buyer/login", "", True) == "SESSION_EXPIRED"
    assert PersistentBrowserSession._classify_page_state("https://shopee.vn/shop/39373808", "Verify you are human", True) == "ACCESS_BLOCKED"
    assert PersistentBrowserSession._classify_page_state("https://shopee.vn/shop/39373808", "LUTPET Official", True) == "CONNECTED"

    prof.mkdir(parents=True, exist_ok=True)
    (prof / "Cookies").write_text("dummy", encoding="utf-8")
    assert sess.is_profile_initialized() is True
    assert sess.disconnect_and_clear() is True
    assert sess.is_profile_initialized() is False


def test_connection_and_checkpoint_persistence(tmp_path: Path):
    db_file = tmp_path / "conn_cp.duckdb"
    with MarketRepository(db_file) as repo:
        repo.upsert_platform_connection("shopee_vn", "AUTH_REQUIRED", str(tmp_path), detail="Need login", authenticated_now=False)
        conn = repo.get_platform_connection("shopee_vn")
        assert conn is not None and conn["state"] == "AUTH_REQUIRED"

        repo.save_research_checkpoint("cp_lutpet", "shopee_vn", "shop_catalog", "https://shopee.vn/shop/39373808", {"max": 30}, ["item1"])
        cp = repo.get_pending_checkpoint("shopee_vn")
        assert cp is not None and cp["checkpoint_id"] == "cp_lutpet"
        repo.mark_checkpoint_completed("cp_lutpet")
        assert repo.get_pending_checkpoint("shopee_vn") is None
