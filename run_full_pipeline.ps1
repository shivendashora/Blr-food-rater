# Full pipeline from zero for BLR Food Rater (HSR Layout). Safe to re-run: every API reply
# is cached, so a re-run continues where it stopped. Log: logs\full_<time>.log
Set-Location C:\Users\shive\blr-food-rater
$env:PYTHONIOENCODING = "utf-8"; $env:PYTHONUNBUFFERED = "1"
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8   # show ₹, Kannada etc. correctly
chcp 65001 | Out-Null
$host.UI.RawUI.WindowTitle = "BLR Food Rater - FULL PIPELINE from zero (keep open)"
New-Item -ItemType Directory -Force logs, data | Out-Null
$log = "logs\full_$(Get-Date -Format yyyy-MM-dd_HHmm).log"
$lock = "data\.pipeline.lock"
Set-Content $lock "full pipeline started $(Get-Date -Format s)"
# Append to the log in shared mode with retries, so someone reading the log can't break a run.
function Log($text) {
  for ($i = 0; $i -lt 5; $i++) {
    try {
      $fs = [System.IO.File]::Open((Join-Path (Get-Location) $log), 'Append', 'Write', 'ReadWrite')
      $w = New-Object System.IO.StreamWriter($fs, [System.Text.UTF8Encoding]::new($false))
      $w.WriteLine($text); $w.Close(); return
    } catch { Start-Sleep -Milliseconds 200 }
  }
}
function Step($t) { $line = "`n==== $(Get-Date -Format HH:mm:ss) $t ===="; Write-Host $line -ForegroundColor Cyan; Log $line }
function Run($cmd) { cmd /c "$cmd 2>&1" | ForEach-Object { Write-Host $_; Log "$_" } }
try {
  Step "1/7 HSR Layout restaurant list (OpenStreetMap)"
  Run ".venv\Scripts\python -u -m rater.cli collect-places"
  Step "2/7 Reddit history 2023 -> ~Oct 2026 (PullPush, fails over to Arctic Shift; max 3 h)"
  $env:REDDIT_BACKEND = "pullpush"
  Run ".venv\Scripts\python -u -m rater.cli collect-reddit --fresh --budget-min 180"
  Step "3/7 Reddit 9 Oct 2026 -> today (Arctic Shift, near-live; max 1 h)"
  $env:REDDIT_BACKEND = "arcticshift"
  Run ".venv\Scripts\python -u -m rater.cli collect-reddit --after 2026-10-09 --budget-min 60"
  Remove-Item Env:\REDDIT_BACKEND
  Step "4/7 First ingest (finds which restaurants lack taste evidence)"
  Run ".venv\Scripts\python -u -m rater.cli ingest"
  Step "5/7 YouTube comments for restaurants short on taste evidence (max 45 min)"
  Run ".venv\Scripts\python -u -m rater.cli collect-youtube --budget-min 45"
  Step "6/7 Still online? (YouTube: checked automatically; Reddit: reported links only)"
  Run ".venv\Scripts\python -u -m rater.cli ingest"
  Run ".venv\Scripts\python -u -m rater.cli verify"
  Step "7/7 Final ingest: match -> clean -> Gemini -> scores -> database"
  Run ".venv\Scripts\python -u -m rater.cli ingest"
  Step "DONE. Database summary:"
  Run ".venv\Scripts\python -u -m rater.cli db -n 30"
} finally {
  Remove-Item $lock -ErrorAction SilentlyContinue
  Write-Host "`nFinished $(Get-Date -Format HH:mm:ss). Log: $log" -ForegroundColor Green
}
