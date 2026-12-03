"""Persistent Playwright browser session manager with concurrency lock & checkpoint recovery."""

from __future__ import annotations

import os
import re
import shutil
import time
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from typing import Any, Iterator, Literal

SessionState = Literal[
    "NOT_CONNECTED",
    "CONNECTED",
    "SESSION_EXPIRED",
    "AUTH_REQUIRED",
    "WAITING_FOR_USER",
    "ACCESS_BLOCKED",
]

PLATFORM_CONFIGS: dict[str, dict[str, str]] = {
    "shopee_vn": {
        "folder": "Shopee",
        "login_url": "https://shopee.vn/buyer/login",
        "verify_url": "https://shopee.vn/shop/39373808",
    },
    "lazada_vn": {
        "folder": "Lazada",
        "login_url": "https://member.lazada.vn/user/login",
        "verify_url": "https://www.lazada.vn/",
    },
    "tiktok_shop_vn": {
        "folder": "TikTokShop",
        "login_url": "https://seller-vn.tiktok.com/",
        "verify_url": "https://seller-vn.tiktok.com/",
    },
}


def get_browser_profile_dir(platform: str = "shopee_vn") -> Path:
    """Return dedicated local browser profile directory under %LOCALAPPDATA% (never in repo or personal Chrome)."""
    local_app_data = os.getenv("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
    folder = PLATFORM_CONFIGS.get(platform, {}).get("folder", platform)
    return Path(local_app_data) / "EcommerceMarketIntelligence" / "BrowserProfiles" / folder


class ProfileLockError(RuntimeError):
    """Raised when another process holds the browser profile lock."""


class PersistentBrowserSession:
    """Manages a dedicated Playwright persistent context per platform without storing secrets."""

    def __init__(self, platform: str = "shopee_vn", profile_dir: Path | None = None) -> None:
        if platform not in PLATFORM_CONFIGS:
            raise ValueError(f"Unsupported platform: {platform}")
        self.platform = platform
        self.profile_dir = Path(profile_dir) if profile_dir else get_browser_profile_dir(platform)
        self.lock_file = self.profile_dir / "profile.lock"

    @contextmanager
    def acquire_lock(self) -> Iterator[None]:
        """Prevent concurrent access to the same browser profile."""
        self.profile_dir.mkdir(parents=True, exist_ok=True)
        if self.lock_file.exists():
            try:
                pid_str = self.lock_file.read_text(encoding="utf-8").strip()
                age = time.time() - self.lock_file.stat().st_mtime
                if age < 300:
                    raise ProfileLockError(f"Browser profile is currently locked (PID={pid_str}).")
            except ProfileLockError:
                raise
            except Exception:
                pass
        self.lock_file.write_text(str(os.getpid()), encoding="utf-8")
        try:
            yield
        finally:
            try:
                if self.lock_file.exists():
                    self.lock_file.unlink()
            except Exception:
                pass

    def is_profile_initialized(self) -> bool:
        return self.profile_dir.exists() and any(
            p.name != "profile.lock" for p in self.profile_dir.iterdir()
        )

    def disconnect_and_clear(self) -> bool:
        """Delete local persistent browser profile cleanly."""
        if not self.profile_dir.exists():
            return False
        with self.acquire_lock():
            for child in list(self.profile_dir.iterdir()):
                if child.name == "profile.lock":
                    continue
                if child.is_dir():
                    shutil.rmtree(child, ignore_errors=True)
                else:
                    child.unlink(missing_ok=True)
        return True

    @staticmethod
    def _classify_page_state(url: str, body_text: str, had_prior_profile: bool, product_link_count: int | None = None) -> SessionState:
        u = (url or "").lower()
        txt = (body_text or "").lower()
        if any(k in txt for k in ("verify you are human", "captcha", "slider", "xác minh bảo mật")):
            return "ACCESS_BLOCKED"
        if "/buyer/login" in u or "/verify/traffic/error" in u or "login required" in txt or "đăng nhập để tiếp tục" in txt:
            return "SESSION_EXPIRED" if had_prior_profile else "AUTH_REQUIRED"
        if product_link_count is not None and product_link_count == 0:
            return "SESSION_EXPIRED" if had_prior_profile else "AUTH_REQUIRED"
        return "CONNECTED"

    def check_session(self, test_url: str | None = None) -> dict[str, Any]:
        """Validate existing persistent session against actual accessible shop content."""
        if not self.is_profile_initialized():
            return {
                "platform": self.platform,
                "state": "NOT_CONNECTED",
                "checked_at": datetime.now().isoformat(timespec="seconds"),
                "detail": "No local browser profile initialized yet.",
            }

        from playwright.sync_api import sync_playwright

        target = test_url or PLATFORM_CONFIGS[self.platform]["verify_url"]
        with self.acquire_lock():
            with sync_playwright() as p:
                ctx = p.chromium.launch_persistent_context(
                    user_data_dir=str(self.profile_dir),
                    headless=True,
                )
                try:
                    page = ctx.pages[0] if ctx.pages else ctx.new_page()
                    page.goto(target, wait_until="domcontentloaded", timeout=25000)
                    page.wait_for_timeout(3000)
                    url = page.url
                    txt = page.inner_text("body")[:2000] if page.locator("body").count() else ""
                    link_cnt = page.locator("a[href*='-i.'], a[href*='/product/']").count()
                    state = self._classify_page_state(url, txt, had_prior_profile=True, product_link_count=link_cnt)
                finally:
                    ctx.close()

        return {
            "platform": self.platform,
            "state": state,
            "checked_at": datetime.now().isoformat(timespec="seconds"),
            "observed_url": url,
            "verified_product_links": link_cnt,
        }

    def open_login_window(self, timeout_seconds: int = 180) -> dict[str, Any]:
        """Open visible Playwright browser for manual operator login; wait boundedly until authenticated."""
        from playwright.sync_api import sync_playwright

        login_url = PLATFORM_CONFIGS[self.platform]["login_url"]
        verify_url = PLATFORM_CONFIGS[self.platform]["verify_url"]

        with self.acquire_lock():
            with sync_playwright() as p:
                ctx = p.chromium.launch_persistent_context(
                    user_data_dir=str(self.profile_dir),
                    headless=False,
                    viewport={"width": 1280, "height": 860},
                    args=["--disable-gpu"],
                )
                try:
                    page = ctx.pages[0] if ctx.pages else ctx.new_page()
                    page.goto(login_url, wait_until="domcontentloaded", timeout=30000)

                    deadline = time.monotonic() + timeout_seconds
                    final_state: SessionState = "WAITING_FOR_USER"
                    while time.monotonic() < deadline:
                        try:
                            curr_url = page.url.lower()
                            if "/buyer/login" not in curr_url and "/verify/" not in curr_url and "login" not in curr_url:
                                # Verify authorized access on verify_url
                                page.goto(verify_url, wait_until="domcontentloaded", timeout=20000)
                                page.wait_for_timeout(2000)
                                txt = page.inner_text("body")[:2000] if page.locator("body").count() else ""
                                final_state = self._classify_page_state(page.url, txt, had_prior_profile=True)
                                if final_state in ("CONNECTED", "ACCESS_BLOCKED"):
                                    break
                        except Exception:
                            pass
                        try:
                            page.wait_for_timeout(2000)
                        except Exception:
                            break

                    if final_state == "WAITING_FOR_USER":
                        final_state = "AUTH_REQUIRED"
                finally:
                    ctx.close()

        return {
            "platform": self.platform,
            "state": final_state,
            "checked_at": datetime.now().isoformat(timespec="seconds"),
        }

    def collect_shop_catalog_authorized(self, shop_url: str, max_items: int = 40) -> dict[str, Any]:
        """Collect accessible shop catalog & product links using authorized persistent session."""
        from playwright.sync_api import sync_playwright

        if not self.is_profile_initialized():
            return {"state": "NOT_CONNECTED", "products": [], "detail": "Connect platform session first."}

        with self.acquire_lock():
            with sync_playwright() as p:
                ctx = p.chromium.launch_persistent_context(
                    user_data_dir=str(self.profile_dir),
                    headless=True,
                )
                try:
                    page = ctx.pages[0] if ctx.pages else ctx.new_page()
                    page.goto(shop_url, wait_until="domcontentloaded", timeout=30000)
                    page.wait_for_timeout(3000)
                    txt = page.inner_text("body")[:2000] if page.locator("body").count() else ""
                    state = self._classify_page_state(page.url, txt, had_prior_profile=True)
                    if state != "CONNECTED":
                        return {"state": state, "products": [], "observed_url": page.url}

                    # Extract rendered product links from shop storefront
                    links = page.eval_on_selector_all(
                        "a[href*='-i.'], a[href*='/product/']",
                        "els => els.map(e => ({href: e.href, text: (e.innerText || '').trim()}))",
                    )
                    seen: set[str] = set()
                    products: list[dict[str, str]] = []
                    for item in links:
                        href = item.get("href", "")
                        if href and href not in seen:
                            seen.add(href)
                            products.append({"product_link": href, "raw_text": item.get("text", "")[:200]})
                        if len(products) >= max_items:
                            break
                    return {
                        "state": "CONNECTED",
                        "observed_url": page.url,
                        "products": products,
                        "shop_title": page.title(),
                    }
                finally:
                    ctx.close()
