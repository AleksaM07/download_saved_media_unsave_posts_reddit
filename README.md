# Reddit saved-post tools

Small Python utilities for working with Reddit saved posts:

- `download_saved_posts.py` archives media and metadata from a Reddit saved-posts
  CSV export.
- `unsave_all_browser.py` removes saved items through an interactive Brave
  browser session without requiring a Reddit API client.
- `unsave_all_reddit.py` removes saved items through Reddit OAuth and PRAW.

The destructive commands default to a dry run and require explicit execution
and username confirmation flags. They also write a metadata backup before
removing saved items.

## Download media from an export

Install the downloader dependency:

```powershell
python -m pip install -r requirements.txt
```

Place the export at `reddit-saved-posts.csv`, or supply another path, then run:

```powershell
python download_saved_posts.py --export reddit-saved-posts.csv --output saved_posts
```

Install `yt-dlp` separately if the export contains supported video links.

## Unsave saved items

For the browser workflow, see [UNSAVE_BROWSER_README.md](UNSAVE_BROWSER_README.md).

For the Reddit OAuth workflow, see [UNSAVE_README.md](UNSAVE_README.md).

## Privacy

Reddit exports, downloaded archives, environment files, generated manifests,
and unsave backups are excluded by `.gitignore`. Do not commit these files.

## Requirements

- Python 3.11+
- Brave Browser for the browser-based unsave workflow
