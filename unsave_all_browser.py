"""Unsave Reddit items through old Reddit's normal browser interface.

This fallback is for accounts that cannot create a Reddit OAuth client. It
launches installed Brave with a temporary profile, asks the user to log in,
and clicks the same ``unsave`` controls available in the saved-items page.
The temporary browser profile is discarded when the script exits.
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import re
import sys
import tempfile
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

LOGGER = logging.getLogger(__name__)
USERNAME_PATTERN = re.compile(r"^[A-Za-z0-9_-]{3,20}$")
DEFAULT_DELAY_SECONDS = 2.0
LOGIN_REDIRECT_TIMEOUT_MS = 10_000
REDDIT_API_PATHS = {"/api/save", "/api/unsave"}


class RedditRateLimitError(RuntimeError):
    """Raised when Reddit rejects browser actions with HTTP 429."""


@dataclass(frozen=True)
class SavedItem:
    """Metadata visible for one item on old Reddit's saved page."""

    fullname: str
    title: str
    permalink: str


def import_playwright() -> Any:
    """Import Playwright with an actionable dependency error."""
    try:
        from playwright.sync_api import sync_playwright
    except ImportError as exc:
        raise RuntimeError(
            "Playwright is not installed. Run: "
            "python -m pip install -r requirements-browser.txt"
        ) from exc
    return sync_playwright


def find_brave_executable(override: Path | None) -> Path:
    """Find the installed Brave executable on Windows."""
    if override is not None:
        resolved_override = override.expanduser().resolve()
        if not resolved_override.is_file():
            raise FileNotFoundError(f"Brave executable not found: {resolved_override}")
        return resolved_override

    candidates: list[Path] = []
    for variable in ("PROGRAMFILES", "PROGRAMFILES(X86)", "LOCALAPPDATA"):
        base_path = os.getenv(variable)
        if base_path:
            candidates.append(
                Path(base_path)
                / "BraveSoftware"
                / "Brave-Browser"
                / "Application"
                / "brave.exe"
            )

    for candidate in candidates:
        if candidate.is_file():
            return candidate.resolve()
    raise FileNotFoundError("Brave was not found. Pass its path with --brave-path.")


def get_logged_in_username(page: Any) -> str | None:
    """Read the account name displayed in old Reddit's top navigation."""
    user_area = page.locator("span.user")
    if user_area.count() == 0:
        return None
    links = user_area.locator("a")
    for index in range(links.count()):
        text = links.nth(index).inner_text().strip()
        href = links.nth(index).get_attribute("href") or ""
        if "/user/" in href and text:
            return text.removeprefix("u/")
    return None


def is_saved_page(current_url: str, saved_url: str) -> bool:
    """Return whether two URLs identify the same Reddit saved-items page."""
    current = urlsplit(current_url)
    expected = urlsplit(saved_url)
    return (
        current.netloc.casefold() == expected.netloc.casefold()
        and current.path.rstrip("/") == expected.path.rstrip("/")
    )


def raise_if_rate_limited(page: Any, response_status: int | None = None) -> None:
    """Raise a clear error if Reddit is displaying or returning HTTP 429."""
    if response_status == 429:
        raise RedditRateLimitError(
            "Reddit returned HTTP 429. Wait at least 10-15 minutes before retrying."
        )
    if response_status is not None:
        return

    body = page.locator("body")
    if body.count() == 0:
        return
    body_text = body.first.inner_text(timeout=2_000).casefold()
    rate_limit_markers = (
        "http error 429",
        "too many requests",
        "you are doing that too much",
    )
    if any(marker in body_text for marker in rate_limit_markers):
        raise RedditRateLimitError(
            "Reddit is displaying HTTP 429. Wait at least 10-15 minutes "
            "without refreshing or logging in again, then rerun the script."
        )


def open_saved_page(
    page: Any, saved_url: str, *, force_navigation: bool = False
) -> None:
    """Open the saved-items page and wait for its current navigation to settle."""
    from playwright.sync_api import Error as PlaywrightError
    from playwright.sync_api import TimeoutError as PlaywrightTimeoutError

    if force_navigation or not is_saved_page(page.url, saved_url):
        try:
            response = page.goto(saved_url, wait_until="commit")
        except PlaywrightError as exc:
            if "interrupted by another navigation" not in str(exc):
                raise

            # Reddit may replace our navigation with the same saved-page URL
            # plus a cache-busting query parameter. Follow that navigation
            # instead of treating it as a failure.
            try:
                page.wait_for_url(
                    lambda url: is_saved_page(str(url), saved_url),
                    wait_until="domcontentloaded",
                    timeout=LOGIN_REDIRECT_TIMEOUT_MS,
                )
            except PlaywrightTimeoutError as timeout_exc:
                raise RuntimeError(
                    "Reddit's saved-page redirect did not finish within 10 seconds"
                ) from timeout_exc
            raise_if_rate_limited(page)
            return
        raise_if_rate_limited(page, response.status if response else None)
    page.wait_for_load_state("domcontentloaded")
    raise_if_rate_limited(page)


def wait_for_login_redirect(page: Any, saved_url: str) -> bool:
    """Wait briefly for Reddit to finish its post-login saved-page redirect."""
    from playwright.sync_api import TimeoutError as PlaywrightTimeoutError

    try:
        page.wait_for_url(
            lambda url: is_saved_page(str(url), saved_url),
            wait_until="domcontentloaded",
            timeout=LOGIN_REDIRECT_TIMEOUT_MS,
        )
    except PlaywrightTimeoutError:
        return False
    raise_if_rate_limited(page)
    return True


def require_login(page: Any, username: str, saved_url: str) -> None:
    """Pause for an interactive login and verify the intended account."""
    open_saved_page(page, saved_url)
    logged_in_username = get_logged_in_username(page)
    if logged_in_username is None:
        print("\nLog in to Reddit in the Brave window that just opened.")
        input("After login succeeds, return here and press Enter...")
        if not wait_for_login_redirect(page, saved_url):
            open_saved_page(page, saved_url)
        logged_in_username = get_logged_in_username(page)

    if logged_in_username is None:
        raise RuntimeError("Reddit login was not detected")
    if logged_in_username.casefold() != username.casefold():
        raise RuntimeError(
            f"Brave is logged in as u/{logged_in_username}, not u/{username}"
        )
    print(f"Authenticated in the browser as u/{logged_in_username}.")


def get_saved_items(page: Any) -> list[SavedItem]:
    """Collect visible items that currently have an unsave control."""
    items: list[SavedItem] = []
    things = page.locator(".thing[data-fullname]")
    for index in range(things.count()):
        thing = things.nth(index)
        save_button = thing.locator(".save-button a")
        if save_button.count() == 0:
            continue
        if save_button.first.inner_text().strip().casefold() != "unsave":
            continue

        fullname = thing.get_attribute("data-fullname") or ""
        if not fullname:
            continue
        title_link = thing.locator("a.title")
        title = (
            title_link.first.inner_text().strip()
            if title_link.count()
            else thing.inner_text().strip().replace("\n", " ")[:500]
        )
        permalink_link = thing.locator("a.bylink")
        permalink = (
            permalink_link.first.get_attribute("href") or ""
            if permalink_link.count()
            else ""
        )
        items.append(SavedItem(fullname, title, permalink))
    return items


def write_backup(items: list[SavedItem], backup_path: Path) -> None:
    """Atomically write metadata collected before clicking unsave."""
    temporary_path = backup_path.with_suffix(backup_path.suffix + ".tmp")
    temporary_path.write_text(
        json.dumps([asdict(item) for item in items], ensure_ascii=False, indent=2)
        + "\n",
        encoding="utf-8",
    )
    temporary_path.replace(backup_path)


def preview_items(items: list[SavedItem], preview_limit: int) -> None:
    """Print a compact preview of the first visible batch."""
    print(f"Found {len(items)} saved items in the first visible batch.")
    for index, item in enumerate(items[:preview_limit], start=1):
        clean_title = item.title.replace("\r", " ").replace("\n", " ")
        print(f"{index:>4}. {item.fullname}: {clean_title[:110]}")
    if len(items) > preview_limit:
        print(f"...and {len(items) - preview_limit} more in this batch.")


def click_unsave(page: Any, fullname: str, delay_seconds: float) -> bool:
    """Click one unsave control and confirm that it changed to save."""
    from playwright.sync_api import TimeoutError as PlaywrightTimeoutError

    thing = page.locator(f'.thing[data-fullname="{fullname}"]')
    if thing.count() == 0:
        return False
    button = thing.first.locator(".save-button a").first
    if button.count() == 0 or button.inner_text().strip().casefold() != "unsave":
        return False

    response_status: int | None = None
    try:
        with page.expect_response(
            lambda response: urlsplit(response.url).path in REDDIT_API_PATHS,
            timeout=10_000,
        ) as response_info:
            button.click()
        response_status = response_info.value.status
    except PlaywrightTimeoutError:
        # Keep the DOM-state check as a fallback if Reddit changes its endpoint.
        LOGGER.debug("No save API response was observed for %s", fullname)

    page.wait_for_timeout(int(delay_seconds * 1000))
    raise_if_rate_limited(page, response_status)
    return button.inner_text().strip().casefold() == "save"


def unsave_visible_batches(
    page: Any,
    saved_url: str,
    backup_dir: Path,
    delay_seconds: float,
    max_batches: int,
) -> int:
    """Repeatedly clear the first saved page until no visible saves remain."""
    timestamp = datetime.now(tz=timezone.utc).strftime("%Y%m%d_%H%M%S_UTC")
    backup_dir.mkdir(parents=True, exist_ok=True)
    backup_path = backup_dir / f"reddit_browser_unsave_backup_{timestamp}.json"
    backed_up_items: dict[str, SavedItem] = {}
    total_unsaved = 0

    for batch_number in range(1, max_batches + 1):
        if batch_number > 1:
            # Reload only between batches so older saved items can surface.
            open_saved_page(page, saved_url, force_navigation=True)
        items = get_saved_items(page)
        if not items:
            print(f"\nNo saved items remain visible. Unsaved {total_unsaved} items.")
            print(f"Backup written to: {backup_path.resolve()}")
            return 0

        for item in items:
            backed_up_items[item.fullname] = item
        write_backup(list(backed_up_items.values()), backup_path)
        LOGGER.info("Batch %d: attempting %d items", batch_number, len(items))
        batch_successes = 0

        try:
            for item in items:
                if click_unsave(page, item.fullname, delay_seconds):
                    batch_successes += 1
                    total_unsaved += 1
                    LOGGER.info("Unsaved %s", item.fullname)
                else:
                    LOGGER.warning(
                        "The unsave control did not change for %s", item.fullname
                    )
        except RedditRateLimitError as exc:
            LOGGER.error("%s", exc)
            print(f"Stopped safely after unsaving {total_unsaved} items.")
            print(f"Backup written to: {backup_path.resolve()}")
            return 1

        if batch_successes == 0:
            print("\nNo item in the current batch could be unsaved; stopping safely.")
            print(f"Backup written to: {backup_path.resolve()}")
            return 1

    print(f"\nStopped after the --max-batches limit ({max_batches}).")
    print(f"Unsaved {total_unsaved} items. Rerun the script to continue.")
    print(f"Backup written to: {backup_path.resolve()}")
    return 1


def run_browser_workflow(args: argparse.Namespace) -> int:
    """Launch temporary Brave, verify the account, and run the workflow."""
    if not USERNAME_PATTERN.fullmatch(args.username):
        raise ValueError("--username is not a valid Reddit username")
    if args.preview_limit < 0:
        raise ValueError("--preview-limit cannot be negative")
    if args.delay < 0:
        raise ValueError("--delay cannot be negative")
    if args.max_batches <= 0:
        raise ValueError("--max-batches must be greater than zero")
    if args.execute and args.confirm != args.username:
        raise ValueError("--confirm must exactly match --username")

    brave_path = find_brave_executable(args.brave_path)
    sync_playwright = import_playwright()
    saved_url = f"https://old.reddit.com/user/{args.username}/saved/?limit=100"

    with (
        tempfile.TemporaryDirectory(prefix="reddit_unsave_browser_") as profile_dir,
        sync_playwright() as playwright,
    ):
        context = playwright.chromium.launch_persistent_context(
            user_data_dir=profile_dir,
            executable_path=str(brave_path),
            headless=False,
            viewport={"width": 1280, "height": 900},
        )
        try:
            page = context.pages[0] if context.pages else context.new_page()
            require_login(page, args.username, saved_url)
            items = get_saved_items(page)
            preview_items(items, args.preview_limit)
            if not args.execute:
                print("\nDry run only: nothing was unsaved.")
                print(f"To continue, rerun with: --execute --confirm {args.username}")
                return 0
            return unsave_visible_batches(
                page,
                saved_url,
                args.backup_dir,
                args.delay,
                args.max_batches,
            )
        finally:
            context.close()


def parse_args() -> argparse.Namespace:
    """Parse command-line arguments."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--username", required=True, help="Reddit account name.")
    parser.add_argument(
        "--execute",
        action="store_true",
        help="Actually click unsave. Without this flag, run a dry run.",
    )
    parser.add_argument(
        "--confirm",
        metavar="USERNAME",
        help="Exact account name required with --execute.",
    )
    parser.add_argument(
        "--preview-limit",
        type=int,
        default=20,
        help="Maximum items to display during the preview.",
    )
    parser.add_argument(
        "--delay",
        type=float,
        default=DEFAULT_DELAY_SECONDS,
        help="Delay after each click in seconds.",
    )
    parser.add_argument(
        "--max-batches",
        type=int,
        default=100,
        help="Safety limit for 100-item browser batches.",
    )
    parser.add_argument(
        "--backup-dir",
        type=Path,
        default=Path("."),
        help="Directory for the pre-removal JSON backup.",
    )
    parser.add_argument(
        "--brave-path",
        type=Path,
        help="Path to brave.exe if automatic detection fails.",
    )
    return parser.parse_args()


def main() -> int:
    """Run the browser workflow and return its process exit code."""
    logging.basicConfig(level=logging.INFO, format="%(levelname)s: %(message)s")
    try:
        return run_browser_workflow(parse_args())
    except (OSError, RuntimeError, ValueError) as exc:
        LOGGER.error("%s", exc)
        return 1


if __name__ == "__main__":
    sys.exit(main())
