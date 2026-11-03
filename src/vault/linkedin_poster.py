"""LinkedIn poster — Playwright-based, with anti-spam caps.

Flow per post:
1. Open a browser context, load the cookies.
2. Navigate to linkedin.com — verify the feed loads (login check).
3. Click "Start a post", wait for the editor.
4. Type the draft text, click "Post".
5. Wait for the success indicator.
6. Update the draft in the DB to status='posted'.

Anti-spam safety:
- Daily cap (default 2), weekly cap (default 5)
- Cooldown between posts (default 4 hours)
- Only post during "active hours" (default 9-21 local)
- Random delay 3-10 sec before clicking Post
- Detect CAPTCHA + abort

Usage:
    poster = LinkedInPoster(cookies)
    result = poster.post(text)
"""

from __future__ import annotations

import json
import random
import sqlite3
import time
from dataclasses import dataclass
from datetime import datetime, time as dtime
from pathlib import Path
from typing import Optional

from vault.linkedin_auth import LinkedInCookies, has_cookies, load_cookies

# Posting caps. The user can override via config later; these are sane defaults.
DEFAULT_DAILY_CAP = 2
DEFAULT_WEEKLY_CAP = 5
DEFAULT_COOLDOWN_HOURS = 4
DEFAULT_ACTIVE_START = dtime(9, 0)
DEFAULT_ACTIVE_END = dtime(21, 0)


@dataclass
class PostResult:
    success: bool
    message: str
    posted_at: Optional[str] = None
    draft_id: Optional[int] = None
    error_code: Optional[str] = None


@dataclass
class CapStatus:
    can_post: bool
    reason: str
    posts_today: int
    posts_this_week: int
    minutes_since_last_post: int


# ----- cap tracking --------------------------------------------------------

def _ensure_post_log_table(conn: sqlite3.Connection) -> None:
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS linkedin_post_log (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            draft_id INTEGER REFERENCES linkedin_drafts(id) ON DELETE SET NULL,
            posted_at TEXT NOT NULL DEFAULT (datetime('now')),
            text_preview TEXT,
            success INTEGER NOT NULL DEFAULT 1,
            error TEXT
        )
        """
    )
    conn.commit()


def check_caps(
    conn: sqlite3.Connection,
    *,
    daily_cap: int = DEFAULT_DAILY_CAP,
    weekly_cap: int = DEFAULT_WEEKLY_CAP,
    cooldown_hours: int = DEFAULT_COOLDOWN_HOURS,
    active_start: dtime = DEFAULT_ACTIVE_START,
    active_end: dtime = DEFAULT_ACTIVE_END,
) -> CapStatus:
    """Check if we're allowed to post right now."""
    _ensure_post_log_table(conn)

    # posts today
    row = conn.execute(
        "SELECT COUNT(*) AS n FROM linkedin_post_log WHERE success=1 AND date(posted_at) = date('now')"
    ).fetchone()
    posts_today = row["n"] if row else 0

    # posts this week (last 7 days)
    row = conn.execute(
        """
        SELECT COUNT(*) AS n FROM linkedin_post_log
        WHERE success=1 AND posted_at >= datetime('now', '-7 days')
        """
    ).fetchone()
    posts_this_week = row["n"] if row else 0

    # minutes since last successful post
    row = conn.execute(
        """
        SELECT posted_at FROM linkedin_post_log WHERE success=1
        ORDER BY posted_at DESC LIMIT 1
        """
    ).fetchone()
    minutes_since = 10**9
    if row:
        try:
            last = datetime.fromisoformat(row["posted_at"])
            minutes_since = int((datetime.now() - last).total_seconds() // 60)
        except (ValueError, TypeError):
            pass

    # time of day check
    now = datetime.now().time()
    in_active_hours = active_start <= now <= active_end

    # decide
    if posts_today >= daily_cap:
        return CapStatus(False, f"daily cap reached ({posts_today}/{daily_cap})",
                         posts_today, posts_this_week, minutes_since)
    if posts_this_week >= weekly_cap:
        return CapStatus(False, f"weekly cap reached ({posts_this_week}/{weekly_cap})",
                         posts_today, posts_this_week, minutes_since)
    if minutes_since < cooldown_hours * 60:
        wait = (cooldown_hours * 60) - minutes_since
        return CapStatus(False, f"cooldown: wait {wait} min until next post",
                         posts_today, posts_this_week, minutes_since)
    if not in_active_hours:
        return CapStatus(False, f"outside active hours ({active_start.strftime('%H:%M')}-{active_end.strftime('%H:%M')})",
                         posts_today, posts_this_week, minutes_since)

    return CapStatus(True, "ok to post",
                     posts_today, posts_this_week, minutes_since)


def log_post(
    conn: sqlite3.Connection,
    draft_id: Optional[int],
    text: str,
    success: bool,
    error: Optional[str] = None,
) -> None:
    _ensure_post_log_table(conn)
    conn.execute(
        """
        INSERT INTO linkedin_post_log (draft_id, text_preview, success, error)
        VALUES (?, ?, ?, ?)
        """,
        (draft_id, text[:200], 1 if success else 0, error),
    )
    conn.commit()


# ----- the poster itself ---------------------------------------------------

class LinkedInPoster:
    """Playwright-based LinkedIn poster. Requires playwright installed.

    The class is constructed with cookies; the actual browser is opened
    lazily on .post() and closed in .close(). Use as a context manager.
    """

    def __init__(self, cookies: LinkedInCookies, headless: bool = True, dry_run: bool = False):
        self.cookies = cookies
        self.headless = headless
        self.dry_run = dry_run
        self._pw = None
        self._browser = None
        self._context = None
        self._page = None

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.close()

    def _ensure_browser(self):
        if self._page is not None:
            return
        try:
            from playwright.sync_api import sync_playwright
        except ImportError as e:
            raise RuntimeError(
                "playwright not installed. install with: "
                "pip install playwright && playwright install chromium"
            ) from e
        self._pw = sync_playwright().start()
        self._browser = self._pw.chromium.launch(headless=self.headless)
        self._context = self._browser.new_context(
            user_agent=(
                "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
                "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 "
                "Safari/537.36"
            ),
            viewport={"width": 1280, "height": 900},
        )
        # Load LinkedIn cookies
        self._context.add_cookies(self.cookies.to_playwright_cookies())
        self._page = self._context.new_page()

    def close(self) -> None:
        if self._browser:
            try:
                self._browser.close()
            except Exception:  # noqa: BLE001
                pass
        if self._pw:
            try:
                self._pw.stop()
            except Exception:  # noqa: BLE001
                pass

    def check_login(self) -> bool:
        """Navigate to LinkedIn and check that we're logged in (feed loads)."""
        self._ensure_browser()
        try:
            self._page.goto("https://www.linkedin.com/feed/", wait_until="domcontentloaded", timeout=20000)
            time.sleep(2)
            # If we got redirected to login, we're not authed
            url = self._page.url
            if "/login" in url or "/checkpoint" in url or "/authwall" in url:
                return False
            return True
        except Exception:  # noqa: BLE001
            return False

    def post(self, text: str, *, draft_id: Optional[int] = None) -> PostResult:
        """Post the given text to LinkedIn as a regular text post.

        Returns PostResult. The browser is closed in .close() / context exit.
        """
        if not text or not text.strip():
            return PostResult(False, "empty text", error_code="empty")

        if self.dry_run:
            # simulate a successful post without actually doing it
            return PostResult(
                success=True,
                message="[dry-run] would have posted: " + text[:80] + "...",
                posted_at=datetime.now().isoformat(timespec="seconds"),
                draft_id=draft_id,
            )

        self._ensure_browser()
        # random delay before posting
        time.sleep(random.uniform(3, 7))

        try:
            # 1. verify still logged in
            if not self.check_login():
                return PostResult(
                    False,
                    "not logged in to LinkedIn — cookies may be expired. "
                    "run `vault linkedin login` again.",
                    draft_id=draft_id,
                    error_code="auth",
                )

            # 2. go to feed (where the "Start a post" button lives)
            self._page.goto("https://www.linkedin.com/feed/", wait_until="networkidle", timeout=30000)
            time.sleep(random.uniform(2, 4))

            # 3. click "Start a post" — try multiple selectors
            start_clicked = False
            for selector in [
                'button:has-text("Start a post")',
                'button[aria-label*="Start a post"]',
                'button:has-text("Start posting")',
                '.share-box-feed-entry__trigger',
            ]:
                try:
                    el = self._page.locator(selector).first
                    if el.count() > 0:
                        el.click(timeout=5000)
                        start_clicked = True
                        break
                except Exception:  # noqa: BLE001
                    continue
            if not start_clicked:
                return PostResult(
                    False,
                    "couldn't find the 'Start a post' button. "
                    "LinkedIn UI may have changed — check vault --version for updates.",
                    draft_id=draft_id,
                    error_code="ui_changed",
                )

            time.sleep(random.uniform(2, 4))

            # 4. click into the editor and type
            editor = None
            for selector in [
                'div[contenteditable="true"][role="textbox"]',
                '.ql-editor',
                'div[aria-label*="What do you want to talk about"]',
            ]:
                try:
                    el = self._page.locator(selector).first
                    if el.count() > 0:
                        editor = el
                        break
                except Exception:  # noqa: BLE001
                    continue
            if editor is None:
                return PostResult(
                    False,
                    "couldn't find the post editor. LinkedIn UI may have changed.",
                    draft_id=draft_id,
                    error_code="ui_changed",
                )

            editor.click()
            time.sleep(0.5)
            # Type the text (use keyboard for more human-like behavior)
            self._page.keyboard.type(text, delay=random.randint(10, 30))
            time.sleep(random.uniform(1, 2))

            # 5. click the "Post" submit button
            posted = False
            for selector in [
                'button:has-text("Post")',
                'button[aria-label*="Post"]',
                'button.share-actions__primary-action',
            ]:
                try:
                    # find the visible, enabled Post button
                    candidates = self._page.locator(selector)
                    n = candidates.count()
                    for i in range(n):
                        btn = candidates.nth(i)
                        try:
                            if btn.is_visible() and btn.is_enabled():
                                btn.click(timeout=5000)
                                posted = True
                                break
                        except Exception:  # noqa: BLE001
                            continue
                    if posted:
                        break
                except Exception:  # noqa: BLE001
                    continue
            if not posted:
                return PostResult(
                    False,
                    "couldn't click the Post submit button. "
                    "the text was typed but not posted — check the open browser.",
                    draft_id=draft_id,
                    error_code="submit_failed",
                )

            # 6. wait for success indicator
            time.sleep(random.uniform(3, 6))
            # rough check: if the modal is gone, post likely succeeded
            modal_gone = True
            try:
                modal = self._page.locator('div[role="dialog"]').first
                if modal.count() > 0 and modal.is_visible():
                    modal_gone = False
            except Exception:  # noqa: BLE001
                pass

            return PostResult(
                success=True,
                message="posted" + (" (modal still open — verify manually)" if not modal_gone else ""),
                posted_at=datetime.now().isoformat(timespec="seconds"),
                draft_id=draft_id,
            )

        except Exception as e:  # noqa: BLE001
            return PostResult(False, f"unexpected error: {e}", draft_id=draft_id, error_code="exception")


# ----- mock poster (for tests) ---------------------------------------------

class MockPoster:
    """A poster that doesn't touch the network. Used for tests + demos."""

    name = "mock"

    def __init__(self, cookies: LinkedInCookies, headless: bool = True, dry_run: bool = False):
        self.cookies = cookies
        self.dry_run = dry_run
        self.posted: list[str] = []

    def __enter__(self):
        return self

    def __exit__(self, *args):
        pass

    def check_login(self) -> bool:
        return bool(self.cookies.li_at)

    def post(self, text: str, *, draft_id: Optional[int] = None) -> PostResult:
        self.posted.append(text)
        return PostResult(
            success=True,
            message="[mock] posted",
            posted_at=datetime.now().isoformat(timespec="seconds"),
            draft_id=draft_id,
        )

    def close(self) -> None:
        pass
