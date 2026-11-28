"""Download media and preserve metadata from a Reddit saved-posts export."""

from __future__ import annotations

import argparse
import csv
import html
import json
import logging
import mimetypes
import re
import subprocess
import time
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urldefrag, urlparse

import requests

LOGGER = logging.getLogger(__name__)
USER_AGENT = "saved-post-archive/1.0 (personal data export archiver)"
RECORD_START = re.compile(r'^"([A-Za-z0-9]+)",', re.MULTILINE)
SAFE_NAME = re.compile(r"[^A-Za-z0-9._-]+")
DIRECT_MEDIA_HOSTS = {
    "files.catbox.moe",
    "i.imgur.com",
    "i.postimg.cc",
    "i.redd.it",
    "preview.redd.it",
}
VIDEO_HOSTS = {"redgifs.com", "v.redd.it", "v3.redgifs.com", "www.redgifs.com"}


@dataclass(frozen=True)
class SavedRecord:
    """One record from Reddit's saved-posts export."""

    id: str
    body: str
    nsfw: str
    subreddit: str
    url: str
    title: str


def parse_export(export_path: Path) -> list[SavedRecord]:
    """Parse a Reddit CSV export, including unescaped multiline HTML fields."""
    text = export_path.read_text(encoding="utf-8-sig")
    matches = list(RECORD_START.finditer(text))
    records: list[SavedRecord] = []

    for index, match in enumerate(matches):
        if match.group(1) == "id":
            continue

        end = matches[index + 1].start() if index + 1 < len(matches) else len(text)
        chunk = text[match.start() : end].strip()
        chunk = chunk.removesuffix(",")
        if not (chunk.startswith('"') and chunk.endswith('"')):
            raise ValueError(f"Could not parse record starting with {match.group(1)!r}")

        fields = chunk[1:-1].rsplit('","', 5)
        if len(fields) != 6:
            raise ValueError(f"Expected six fields for record {match.group(1)!r}")

        records.append(SavedRecord(*fields))

    if not records:
        raise ValueError(f"No saved records found in {export_path}")
    return records


def make_safe_name(value: str, max_length: int = 70) -> str:
    """Convert text into a short Windows-safe path component."""
    cleaned = SAFE_NAME.sub("_", value).strip(" ._")
    return cleaned[:max_length] or "untitled"


def write_record_files(record: SavedRecord, output_dir: Path) -> None:
    """Write the original metadata and a readable Markdown summary."""
    metadata_path = output_dir / "metadata.json"
    metadata_path.write_text(
        json.dumps(asdict(record), ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )

    lines = [
        f"# {record.title or record.id}",
        "",
        f"- Reddit ID: `{record.id}`",
        f"- Subreddit: `r/{record.subreddit}`"
        if record.subreddit
        else "- Subreddit: unknown",
        f"- NSFW: {record.nsfw or 'not specified'}",
        f"- Original URL: {record.url or 'not available'}",
    ]
    if record.body:
        lines.extend(["", "## Exported body", "", record.body])
    (output_dir / "post.md").write_text("\n".join(lines) + "\n", encoding="utf-8")


def extension_from_response(response: requests.Response, url: str) -> str:
    """Choose a file extension from the URL or HTTP content type."""
    suffix = Path(unquote(urlparse(url).path)).suffix
    if suffix and len(suffix) <= 8:
        return suffix.lower()
    content_type = response.headers.get("Content-Type", "").split(";", 1)[0]
    return mimetypes.guess_extension(content_type) or ".bin"


def download_file(
    session: requests.Session,
    url: str,
    destination_stem: Path,
    timeout_seconds: int,
) -> Path:
    """Download one URL atomically and return its final path."""
    existing = list(destination_stem.parent.glob(f"{destination_stem.name}.*"))
    if existing:
        return existing[0]

    with session.get(url, stream=True, timeout=timeout_seconds) as response:
        response.raise_for_status()
        destination = destination_stem.with_suffix(
            extension_from_response(response, url)
        )
        temporary_path = destination.with_suffix(destination.suffix + ".part")
        with temporary_path.open("wb") as output_file:
            for chunk in response.iter_content(chunk_size=1024 * 1024):
                if chunk:
                    output_file.write(chunk)
        temporary_path.replace(destination)
    return destination


def fetch_reddit_post(
    session: requests.Session,
    post_id: str,
    timeout_seconds: int,
) -> dict[str, Any] | None:
    """Fetch anonymous Reddit JSON for a submission, if the ID is a post ID."""
    api_url = f"https://www.reddit.com/comments/{post_id}.json?raw_json=1"
    response = session.get(api_url, timeout=timeout_seconds)
    if response.status_code in {403, 404}:
        return None
    response.raise_for_status()
    payload = response.json()
    try:
        return payload[0]["data"]["children"][0]["data"]
    except (IndexError, KeyError, TypeError):
        return None


def archive_reddit_post(
    session: requests.Session,
    record: SavedRecord,
    output_dir: Path,
    timeout_seconds: int,
) -> int:
    """Save Reddit JSON, self-text, and gallery/media assets for a post."""
    post = fetch_reddit_post(session, record.id, timeout_seconds)
    if post is None:
        return 0

    (output_dir / "reddit_post.json").write_text(
        json.dumps(post, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    selftext = post.get("selftext")
    if selftext:
        (output_dir / "selftext.md").write_text(str(selftext) + "\n", encoding="utf-8")

    media_urls: list[str] = []
    gallery_items = post.get("gallery_data", {}).get("items", [])
    media_metadata = post.get("media_metadata", {})
    for item in gallery_items:
        media_id = item.get("media_id")
        source_url = media_metadata.get(media_id, {}).get("s", {}).get("u")
        if source_url:
            media_urls.append(html.unescape(source_url))

    post_url = str(post.get("url_overridden_by_dest") or post.get("url") or "")
    if urlparse(post_url).netloc.lower() in DIRECT_MEDIA_HOSTS:
        media_urls.append(post_url)

    downloaded = 0
    for media_index, media_url in enumerate(dict.fromkeys(media_urls), start=1):
        download_file(
            session,
            media_url,
            output_dir / f"media_{media_index:02d}",
            timeout_seconds,
        )
        downloaded += 1
    return downloaded


def download_video(url: str, output_dir: Path) -> int:
    """Use yt-dlp for a Redgifs or Reddit-hosted video URL."""
    if any(output_dir.glob("video_*.*")):
        return 1

    command = [
        "yt-dlp",
        "--no-playlist",
        "--no-progress",
        "--restrict-filenames",
        "--output",
        str(output_dir / "video_%(id)s.%(ext)s"),
        urldefrag(url).url,
    ]
    completed = subprocess.run(command, capture_output=True, text=True, check=False)
    if completed.returncode != 0:
        error = completed.stderr.strip().splitlines()
        raise RuntimeError(error[-1] if error else "yt-dlp failed")
    downloaded_files = len(list(output_dir.glob("video_*.*")))
    if downloaded_files == 0:
        raise RuntimeError("yt-dlp completed without creating a media file")
    return downloaded_files


def write_manifest(rows: list[dict[str, str]], output_path: Path) -> None:
    """Write a restart-friendly summary of the latest run."""
    with output_path.open("w", encoding="utf-8-sig", newline="") as output_file:
        writer = csv.DictWriter(
            output_file,
            fieldnames=["index", "id", "subreddit", "status", "media_files", "error"],
        )
        writer.writeheader()
        writer.writerows(rows)


def download_saved_posts(
    export_path: Path,
    archive_dir: Path,
    timeout_seconds: int,
) -> None:
    """Archive every valid record from a Reddit saved-posts export."""
    records = parse_export(export_path)
    archive_dir.mkdir(parents=True, exist_ok=True)
    session = requests.Session()
    session.headers.update({"User-Agent": USER_AGENT})
    manifest_rows: list[dict[str, str]] = []

    LOGGER.info("Found %d saved records", len(records))
    for index, record in enumerate(records, start=1):
        folder_name = "_".join(
            [
                f"{index:03d}",
                make_safe_name(record.id, 15),
                make_safe_name(record.subreddit, 30),
                make_safe_name(record.title),
            ]
        )
        output_dir = archive_dir / folder_name
        output_dir.mkdir(exist_ok=True)
        write_record_files(record, output_dir)
        status = "metadata_only"
        media_files = 0
        error = ""

        try:
            host = urlparse(record.url).netloc.lower()
            if host in DIRECT_MEDIA_HOSTS:
                download_file(
                    session,
                    record.url,
                    output_dir / "media_01",
                    timeout_seconds,
                )
                media_files = 1
                status = "downloaded"
            elif host in VIDEO_HOSTS:
                media_files = download_video(record.url, output_dir)
                status = "downloaded"
            elif host in {"reddit.com", "www.reddit.com"}:
                media_files = archive_reddit_post(
                    session, record, output_dir, timeout_seconds
                )
                status = "downloaded" if media_files else "metadata_saved"
            elif record.url:
                status = "external_link_saved"
        except (OSError, requests.RequestException, RuntimeError, ValueError) as exc:
            status = "failed"
            error = str(exc)
            LOGGER.warning("%d/%d %s failed: %s", index, len(records), record.id, exc)

        manifest_rows.append(
            {
                "index": str(index),
                "id": record.id,
                "subreddit": record.subreddit,
                "status": status,
                "media_files": str(media_files),
                "error": error,
            }
        )
        write_manifest(manifest_rows, archive_dir / "manifest.csv")
        LOGGER.info(
            "%d/%d %s: %s (%d media files)",
            index,
            len(records),
            record.id,
            status,
            media_files,
        )
        time.sleep(0.15)


def parse_args() -> argparse.Namespace:
    """Parse command-line arguments."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--export",
        type=Path,
        default=Path("reddit-saved-posts.csv"),
        help="Path to Reddit's saved-posts CSV export.",
    )
    parser.add_argument(
        "--output",
        type=Path,
        default=Path("saved_posts"),
        help="Directory in which to create the archive.",
    )
    parser.add_argument(
        "--timeout", type=int, default=45, help="HTTP timeout in seconds."
    )
    return parser.parse_args()


def main() -> None:
    """Run the saved-post archiver."""
    args = parse_args()
    logging.basicConfig(level=logging.INFO, format="%(levelname)s: %(message)s")
    if not args.export.is_file():
        raise FileNotFoundError(f"Export file not found: {args.export}")
    download_saved_posts(args.export, args.output, args.timeout)


if __name__ == "__main__":
    main()
