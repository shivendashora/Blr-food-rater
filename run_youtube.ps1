# YouTube part of the pipeline only: collect -> ingest -> verify -> ingest -> summary.
# Doesn't touch Reddit. Log: logs\youtube_<time>.log
Set-Location C:\Users\shive\blr-food-rater
$env:PYTHONIOENCODING = "utf-8"; $env:PYTHONUNBUFFERED = "1"
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
chcp 65001 | Out-Null
$host.UI.RawUI.WindowTitle = "BLR Food Rater - YouTube step (keep open)"
New-Item -ItemType Directory -Force logs | Out-Null
$log = "logs\youtube_$(Get-Date -Format yyyy-MM-dd_HHmm).log"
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
Step "1/4 YouTube comments: restaurants short on evidence first + HSR food videos (max 45 min)"
Run ".venv\Scripts\python -u -m rater.cli collect-youtube --budget-min 45"
Step "2/4 Scoring with the new comments (Gemini judges only the new ones)"
Run ".venv\Scripts\python -u -m rater.cli ingest"
Step "3/4 Are the YouTube comments still online? (free, automatic)"
Run ".venv\Scripts\python -u -m rater.cli verify"
Step "4/4 Final scoring + summary"
Run ".venv\Scripts\python -u -m rater.cli ingest"
Run ".venv\Scripts\python -u -m rater.cli db -n 30"
Write-Host "`nFinished $(Get-Date -Format HH:mm:ss). Log: $log  (the open app refreshes itself)" -ForegroundColor Green
