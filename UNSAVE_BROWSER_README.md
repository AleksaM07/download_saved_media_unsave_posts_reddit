# Unsave everything without a Reddit API client

Use this workflow when Reddit displays **Max clients have been reached**. It
does not need `REDDIT_CLIENT_ID` or `REDDIT_REFRESH_TOKEN`.

The script launches your installed Brave browser with a temporary, isolated
profile. You log in to Reddit manually in that window. The script then uses
old Reddit's normal **unsave** buttons. It never receives your password,
extracts cookies from your usual browser profile, or keeps the temporary login
profile after it exits.

## Install

```powershell
python -m pip install -r requirements-browser.txt
```

You do not need to install a Playwright browser because the script uses Brave
already installed on this computer.

## Preview without changing anything

```powershell
python unsave_all_browser.py --username YOUR_USERNAME
```

Brave opens with a clean profile. Log in to Reddit in that window, return to
PowerShell, and press Enter. The script verifies the account and lists the
first visible batch. It does not unsave anything.

## Unsave everything

```powershell
python unsave_all_browser.py --username YOUR_USERNAME --execute --confirm YOUR_USERNAME
```

The script archives visible item IDs and titles to a timestamped
`reddit_browser_unsave_backup_*.json` before clicking anything. It repeatedly
clears the first saved page so older items can surface, and stops safely if a
whole batch fails or after the configured batch limit.

The default two-second delay between unsave requests is intentionally
conservative. If Reddit returns HTTP 429, stop refreshing and wait at least
10-15 minutes before rerunning the same command. The backup makes interrupted
runs safe to resume.
