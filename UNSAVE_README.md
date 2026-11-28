# Unsave all Reddit items

> If Reddit says **Max clients have been reached**, use
> `UNSAVE_BROWSER_README.md` and `unsave_all_browser.py` instead. That route
> does not require an OAuth client or refresh token.

`unsave_all_reddit.py` uses Reddit OAuth and PRAW. It does not use your Reddit
password or browser cookies. A dry run is the default; removing saved items
requires both `--execute` and your exact Reddit username.

## 1. Install the dependency

```powershell
python -m pip install -r requirements.txt
```

## 2. Create a Reddit OAuth application

Open <https://www.reddit.com/prefs/apps>, create an **installed app**, and use
this exact redirect URI:

```text
http://localhost:8080
```

Set the app ID and a descriptive user agent in the same PowerShell window:

```powershell
$env:REDDIT_CLIENT_ID="YOUR_APP_ID"
$env:REDDIT_USER_AGENT="windows:reddit-saved-cleaner:v1.0 (by /u/YOUR_USERNAME)"
```

An installed app normally has no client secret. If your Reddit app does have
one, set it with `$env:REDDIT_CLIENT_SECRET`.

## 3. Authorize the required scopes

```powershell
python unsave_all_reddit.py authorize
```

Approve the `identity`, `history`, and `save` scopes in the browser. The script
prints a PowerShell command that sets `REDDIT_REFRESH_TOKEN` for the current
terminal. Run that printed command. Treat the token like a password.

## 4. Preview first

```powershell
python unsave_all_reddit.py unsave
```

This is a dry run and does not modify your account.

## 5. Unsave everything

Replace `YOUR_USERNAME` with the authenticated account name shown by the dry
run:

```powershell
python unsave_all_reddit.py unsave --execute --confirm YOUR_USERNAME
```

Before the first removal, the script writes a timestamped
`reddit_unsave_backup_*.json` file. It collects each listing batch before
changing it, retries via later batches, respects PRAW's rate limiting, and can
be safely rerun if interrupted.
