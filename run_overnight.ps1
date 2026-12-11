# Overnight refresh for BLR Food Rater: fetch -> verify -> ingest.
# Fetches only posts since the last completed run (--new-only), merges them into
# data/raw/reddit.json, waits out rate limits by itself. Log: logs\overnight_<date>.log
Set-Location C:\Users\shive\blr-food-rater
# Don't run while the full pipeline is running (it holds data\.pipeline.lock).
if ((Test-Path data\.pipeline.lock) -and ((Get-Item data\.pipeline.lock).LastWriteTime -gt (Get-Date).AddHours(-10))) {
  New-Item -ItemType Directory -Force logs | Out-Null
  Add-Content "logs\overnight_skipped.log" "$(Get-Date -Format s) skipped: full pipeline running"
  exit 0
}
$env:PYTHONIOENCODING = "utf-8"; $env:PYTHONUNBUFFERED = "1"
# Arctic Shift is near-live; PullPush lags ~2 months (newest post 13 Oct 2026 on 10 Dec),
# so new posts can only come from Arctic Shift. Failover to PullPush stays on.
$env:REDDIT_BACKEND = "arcticshift"
$log = "logs\overnight_$(Get-Date -Format yyyy-MM-dd_HHmm).log"
# 1) fetch new posts  2) check evidence still exists on Reddit (needs API keys; else a reminder)
# 3) ingest: match -> Gemini (new mentions only) -> scores -> database; the open app refreshes itself
cmd /c ".venv\Scripts\python -u -m rater.cli collect-reddit --new-only > $log 2>&1"
cmd /c ".venv\Scripts\python -u -m rater.cli verify >> $log 2>&1"
cmd /c ".venv\Scripts\python -u -m rater.cli ingest >> $log 2>&1"
