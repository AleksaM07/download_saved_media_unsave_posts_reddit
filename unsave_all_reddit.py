"""Safely unsave every item from the authenticated Reddit account.

The script is a dry run unless both ``--execute`` and ``--confirm USERNAME``
are provided. Authentication uses an OAuth refresh token; Reddit passwords and
browser cookies are never read or stored by this script.
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import secrets
import sys
import time
import webbrowser
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

LOGGER = logging.getLogger(__name__)
REQUIRED_SCOPES = {"history", "identity", "save"}
DEFAULT_REDIRECT_URI = "http://localhost:8080"


def require_environment_variable(name: str) -> str:
    """Return a required environment variable or raise a clear error."""
    value = os.getenv(name, "").strip()
    if not value:
        raise ValueError(f"Required environment variable is not set: {name}")
    return value


def import_praw() -> Any:
    """Import PRAW with an actionable dependency error."""
    try:
        import praw
    except ImportError as exc:
        raise RuntimeError(
            "PRAW is not installed. Run: python -m pip install -r requirements.txt"
        ) from exc
    return praw


def create_reddit(
    *, refresh_token: str | None = None, redirect_uri: str | None = None
) -> Any:
    """Create a configured PRAW Reddit client."""
    praw = import_praw()
    config: dict[str, str | None] = {
        "client_id": require_environment_variable("REDDIT_CLIENT_ID"),
        "client_secret": os.getenv("REDDIT_CLIENT_SECRET") or None,
        "user_agent": require_environment_variable("REDDIT_USER_AGENT"),
    }
    if refresh_token is not None:
        config["refresh_token"] = refresh_token
    if redirect_uri is not None:
        config["redirect_uri"] = redirect_uri
    return praw.Reddit(**config)


class OAuthCallbackHandler(BaseHTTPRequestHandler):
    """Capture one Reddit OAuth redirect on localhost."""

    expected_state = ""
    authorization_code: str | None = None
    authorization_error: str | None = None

    def do_GET(self) -> None:
        """Validate and store the OAuth callback query parameters."""
        query = parse_qs(urlparse(self.path).query)
        returned_state = query.get("state", [""])[0]
        error = query.get("error", [""])[0]
        code = query.get("code", [""])[0]

        if returned_state != self.expected_state:
            type(self).authorization_error = "OAuth state did not match"
            status = 400
            message = "Authorization failed: invalid state."
        elif error:
            type(self).authorization_error = error
            status = 400
            message = f"Reddit denied authorization: {error}."
        elif not code:
            type(self).authorization_error = "Reddit returned no authorization code"
            status = 400
            message = "Authorization failed: no code was returned."
        else:
            type(self).authorization_code = code
            status = 200
            message = "Authorization received. You can close this tab."

        body = f"<html><body><h1>{message}</h1></body></html>".encode()
        self.send_response(status)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, format_string: str, *args: object) -> None:
        """Suppress the local callback server's default console logging."""


def authorize(timeout_seconds: int, open_browser: bool) -> None:
    """Run a localhost OAuth flow and print a permanent refresh token."""
    redirect_uri = os.getenv("REDDIT_REDIRECT_URI", DEFAULT_REDIRECT_URI)
    parsed_redirect = urlparse(redirect_uri)
    if parsed_redirect.scheme != "http" or parsed_redirect.hostname not in {
        "127.0.0.1",
        "localhost",
    }:
        raise ValueError("REDDIT_REDIRECT_URI must be an HTTP localhost URL")

    port = parsed_redirect.port or 80
    reddit = create_reddit(redirect_uri=redirect_uri)
    state = secrets.token_urlsafe(24)
    OAuthCallbackHandler.expected_state = state
    OAuthCallbackHandler.authorization_code = None
    OAuthCallbackHandler.authorization_error = None
    authorization_url = reddit.auth.url(
        scopes=sorted(REQUIRED_SCOPES),
        state=state,
        duration="permanent",
    )

    server = HTTPServer((parsed_redirect.hostname, port), OAuthCallbackHandler)
    server.timeout = timeout_seconds
    print("Open this URL and approve access to your Reddit account:\n")
    print(authorization_url)
    print(f"\nWaiting up to {timeout_seconds} seconds for Reddit's callback...")
    if open_browser:
        webbrowser.open(authorization_url)
    server.handle_request()
    server.server_close()

    if OAuthCallbackHandler.authorization_error:
        raise RuntimeError(OAuthCallbackHandler.authorization_error)
    if not OAuthCallbackHandler.authorization_code:
        raise TimeoutError("No OAuth callback was received before the timeout")

    refresh_token = reddit.auth.authorize(OAuthCallbackHandler.authorization_code)
    print("\nAuthorization succeeded.")
    print("Set this secret only in your current terminal; do not commit it:")
    print(f'$env:REDDIT_REFRESH_TOKEN="{refresh_token}"')


def describe_item(item: Any) -> dict[str, str]:
    """Return the useful, JSON-serializable fields for a saved item."""
    title = str(getattr(item, "title", "") or "")
    body = str(getattr(item, "body", "") or "")
    text = title or body.replace("\n", " ")
    subreddit = getattr(item, "subreddit", None)
    return {
        "fullname": str(item.name),
        "kind": item.__class__.__name__,
        "subreddit": str(subreddit) if subreddit else "",
        "text": text[:500],
        "permalink": str(getattr(item, "permalink", "") or ""),
        "url": str(getattr(item, "url", "") or ""),
    }


def write_backup(items: list[dict[str, str]], backup_path: Path) -> None:
    """Atomically write the pre-removal item snapshot."""
    temporary_path = backup_path.with_suffix(backup_path.suffix + ".tmp")
    temporary_path.write_text(
        json.dumps(items, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    temporary_path.replace(backup_path)


def print_preview(items: list[Any], preview_limit: int) -> None:
    """Print a compact preview without changing Reddit state."""
    print(f"Found {len(items)} currently visible saved items.")
    for index, item in enumerate(items[:preview_limit], start=1):
        details = describe_item(item)
        text = details["text"].replace("\r", " ").replace("\n", " ")
        print(
            f"{index:>4}. {details['fullname']} r/{details['subreddit']}: {text[:100]}"
        )
    remaining = len(items) - preview_limit
    if remaining > 0:
        print(f"...and {remaining} more in this batch.")


def validate_scopes(reddit: Any) -> None:
    """Ensure the refresh token has every scope needed by this workflow."""
    granted_scopes = set(reddit.auth.scopes())
    missing_scopes = REQUIRED_SCOPES - granted_scopes
    if missing_scopes:
        raise PermissionError(
            "Refresh token is missing OAuth scopes: "
            + ", ".join(sorted(missing_scopes))
            + ". Run the authorize command again."
        )


def unsave_all(
    *,
    execute: bool,
    confirmation: str | None,
    preview_limit: int,
    delay_seconds: float,
    backup_dir: Path,
) -> int:
    """Preview or unsave all available saved items in complete batches."""
    praw = import_praw()
    import prawcore

    refresh_token = require_environment_variable("REDDIT_REFRESH_TOKEN")
    reddit = create_reddit(refresh_token=refresh_token)
    validate_scopes(reddit)

    authenticated_user = reddit.user.me()
    if authenticated_user is None:
        raise RuntimeError("Reddit did not return an authenticated user")
    username = str(authenticated_user.name)
    first_batch = list(authenticated_user.saved(limit=None))
    print(f"Authenticated as u/{username}.")
    print_preview(first_batch, preview_limit)

    if not execute:
        print("\nDry run only: nothing was unsaved.")
        print(f"To continue, rerun with: --execute --confirm {username}")
        return 0
    if confirmation != username:
        raise ValueError(
            f"Confirmation must exactly match the authenticated username: {username}"
        )

    timestamp = datetime.now(tz=timezone.utc).strftime("%Y%m%d_%H%M%S_UTC")
    backup_dir.mkdir(parents=True, exist_ok=True)
    backup_path = backup_dir / f"reddit_unsave_backup_{timestamp}.json"
    backup_items: list[dict[str, str]] = []
    successful = 0
    failed: dict[str, str] = {}
    batch = first_batch

    while batch:
        new_items = [
            describe_item(item)
            for item in batch
            if item.name not in {entry["fullname"] for entry in backup_items}
        ]
        backup_items.extend(new_items)
        write_backup(backup_items, backup_path)
        batch_successes = 0

        for item in batch:
            fullname = str(item.name)
            try:
                item.unsave()
            except (
                praw.exceptions.PRAWException,
                prawcore.exceptions.PrawcoreException,
            ) as exc:
                failed[fullname] = str(exc)
                LOGGER.error("Could not unsave %s: %s", fullname, exc)
            else:
                successful += 1
                batch_successes += 1
                failed.pop(fullname, None)
                LOGGER.info("Unsaved %s", fullname)
            time.sleep(delay_seconds)

        if batch_successes == 0:
            LOGGER.error("No items in the last batch could be unsaved; stopping")
            break
        batch = list(authenticated_user.saved(limit=None))

    print(f"\nUnsaved {successful} items.")
    print(f"Backup written to: {backup_path.resolve()}")
    if failed:
        print(f"{len(failed)} items failed and remain saved:")
        for fullname, error in failed.items():
            print(f"- {fullname}: {error}")
        return 1
    return 0


def parse_args() -> argparse.Namespace:
    """Parse command-line arguments."""
    parser = argparse.ArgumentParser(description=__doc__)
    subparsers = parser.add_subparsers(dest="command", required=True)

    authorize_parser = subparsers.add_parser(
        "authorize", help="Obtain a refresh token through Reddit OAuth."
    )
    authorize_parser.add_argument(
        "--timeout",
        type=int,
        default=300,
        help="Seconds to wait for the localhost OAuth callback.",
    )
    authorize_parser.add_argument(
        "--no-open",
        action="store_true",
        help="Print the authorization URL without opening a browser.",
    )

    unsave_parser = subparsers.add_parser(
        "unsave", help="Preview or remove every saved Reddit item."
    )
    unsave_parser.add_argument(
        "--execute",
        action="store_true",
        help="Actually unsave items. Without this flag, run a dry run.",
    )
    unsave_parser.add_argument(
        "--confirm",
        metavar="USERNAME",
        help="Authenticated Reddit username required with --execute.",
    )
    unsave_parser.add_argument(
        "--preview-limit",
        type=int,
        default=20,
        help="Maximum items to show in the console preview.",
    )
    unsave_parser.add_argument(
        "--delay",
        type=float,
        default=0.1,
        help="Delay between unsave calls in seconds.",
    )
    unsave_parser.add_argument(
        "--backup-dir",
        type=Path,
        default=Path("."),
        help="Directory for the pre-removal JSON backup.",
    )
    return parser.parse_args()


def main() -> int:
    """Run the requested command and return its process exit code."""
    args = parse_args()
    logging.basicConfig(level=logging.INFO, format="%(levelname)s: %(message)s")
    try:
        if args.command == "authorize":
            if args.timeout <= 0:
                raise ValueError("--timeout must be greater than zero")
            authorize(args.timeout, not args.no_open)
            return 0
        if args.preview_limit < 0:
            raise ValueError("--preview-limit cannot be negative")
        if args.delay < 0:
            raise ValueError("--delay cannot be negative")
        return unsave_all(
            execute=args.execute,
            confirmation=args.confirm,
            preview_limit=args.preview_limit,
            delay_seconds=args.delay,
            backup_dir=args.backup_dir,
        )
    except (OSError, RuntimeError, ValueError, PermissionError, TimeoutError) as exc:
        LOGGER.error("%s", exc)
        return 1


if __name__ == "__main__":
    sys.exit(main())
