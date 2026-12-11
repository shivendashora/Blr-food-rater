# Commands: how to run everything

Run all commands in **PowerShell** from the project folder:

```powershell
cd C:\Users\shive\blr-food-rater
```

Follow the steps in order the first time. After that, steps 3 and 4 are all you need.

**Only want to see the results?** Do step 1 (keys not needed) and step 4: the app opens on the
included snapshot (`snapshot/rater_snapshot.db`) when there is no local database yet.

---

## 1. One-time setup

```powershell
python -m venv .venv
.\.venv\Scripts\python -m pip install -r requirements.txt
Copy-Item .env.example .env
notepad .env        # paste the two free keys: GEMINI_API_KEY and YOUTUBE_API_KEY
```

| Key | Where to get it (both free, no card) |
|---|---|
| `GEMINI_API_KEY` | aistudio.google.com → *Get API key* |
| `YOUTUBE_API_KEY` | console.cloud.google.com → enable *YouTube Data API v3* → *Credentials* → *Create API key* |

Reddit needs no key.

## 2. Check the install (offline, about 5 seconds)

```powershell
$env:RATER_DATA_DIR="demo_data"; .\.venv\Scripts\python -m rater.cli demo; Remove-Item Env:\RATER_DATA_DIR
```

Runs the whole scoring chain on a few invented sample texts (not real data). It should end with
`[score] 23 restaurants scored`.

## 3. Run the full pipeline

```powershell
powershell -ExecutionPolicy Bypass -File .\run_full_pipeline.ps1
```

One window, seven steps, live output, log in `logs\full_<date>_<time>.log`:

| Step | What it does | Time limit |
|---|---|---|
| 1 | HSR Layout restaurant list from OpenStreetMap | about 1 min |
| 2 | Reddit history 2023 → about Oct 2026 (PullPush, falls back to Arctic Shift) | 3 h |
| 3 | Reddit from 9 Oct 2026 to today (Arctic Shift) | 1 h |
| 4 | First scoring pass (finds restaurants short on evidence) | minutes |
| 5 | YouTube comments for those restaurants and HSR food videos | 45 min |
| 6 | Checks the YouTube comments are still online | seconds |
| 7 | Final scoring → database → summary table | minutes |

- **The first run takes 1.5–3 hours**, mostly waiting on the free Reddit archives' rate limits.
  Every reply is cached, so **re-running continues where it stopped** and only fetches what is missing.
- A step that hits its time limit saves what it has, prints `INCOMPLETE`, and the pipeline moves on.
  It always reaches the final summary.
- Keep the window open and the PC awake while it runs.

## 4. Open the app

```powershell
powershell -ExecutionPolicy Bypass -File .\run_app.ps1
```

Then open **http://localhost:8501**. The app reads the database only. If it is open while the pipeline
runs, it refreshes itself within 30 seconds of each scoring run.

---

## Day-to-day

| Task | Command |
|---|---|
| Fetch only new posts since the last complete run, then rescore (minutes) | `powershell -ExecutionPolicy Bypass -File .\run_overnight.ps1` |
| YouTube part only (collect → score → check → score) | `powershell -ExecutionPolicy Bypass -File .\run_youtube.ps1` |
| Rescore everything from the saved data (no fetching) | `.\.venv\Scripts\python -m rater.cli ingest` |
| What is in the database (counts, runs, top restaurants) | `.\.venv\Scripts\python -m rater.cli db -n 30` |
| Refresh the shareable snapshot before committing | `.\.venv\Scripts\python -m rater.cli snapshot` |

Schedule the nightly refresh (runs at 02:00, wakes the PC; skips itself while a full run is going):

```powershell
$a = New-ScheduledTaskAction -Execute "powershell.exe" -Argument "-NoProfile -ExecutionPolicy Bypass -File C:\Users\shive\blr-food-rater\run_overnight.ps1" -WorkingDirectory "C:\Users\shive\blr-food-rater"
$t = New-ScheduledTaskTrigger -Daily -At 2am
$s = New-ScheduledTaskSettingsSet -WakeToRun -StartWhenAvailable -ExecutionTimeLimit (New-TimeSpan -Hours 4)
Register-ScheduledTask -TaskName "BLR Food Rater - nightly refresh" -Action $a -Trigger $t -Settings $s -Force
```

## Removing something that was deleted on Reddit

The free archives keep a copy of what was posted, so a comment deleted on Reddit later stays in
their copy. If you find one, add its link to `data\manual\removed_on_reddit.txt` (one per line):

```
https://www.reddit.com/r/bangalore/comments/1h3ch48/comment/lzvxl83/ | author_deleted
```

Tags: `author_deleted`, `mod_removed` (both excluded) or `post_removed` (comment still visible: kept,
marked). Then run `.\.venv\Scripts\python -m rater.cli ingest`. The item is excluded, its text is never
saved again, and the app shows only the reason.

## Individual steps (for debugging)

```powershell
.\.venv\Scripts\python -m rater.cli collect-places                    # restaurant list (OpenStreetMap)
.\.venv\Scripts\python -m rater.cli collect-reddit --quick            # small Reddit test: 1 subreddit, 3 searches
.\.venv\Scripts\python -m rater.cli collect-reddit --budget-min 60    # Reddit, stop after 60 min
.\.venv\Scripts\python -m rater.cli collect-reddit --after 2026-10-09 # only posts after a date
.\.venv\Scripts\python -m rater.cli collect-reddit --new-only         # only posts since the last complete run
.\.venv\Scripts\python -m rater.cli collect-youtube --budget-min 45   # YouTube comments
.\.venv\Scripts\python -m rater.cli verify                            # are YouTube comments still online?
.\.venv\Scripts\python -m rater.cli ingest                            # match -> clean -> judge -> score -> database
```

## Inspecting the data

```powershell
.\.venv\Scripts\python -m rater.cli show --source places -n 40    # restaurant list
.\.venv\Scripts\python -m rater.cli show --source reddit -n 15    # top Reddit posts/comments collected
.\.venv\Scripts\python -m rater.cli show --source matches -n 25   # which restaurants the texts name
.\.venv\Scripts\python -m rater.cli show --source audit           # every match + every drop with its reason
.\.venv\Scripts\python -m rater.cli llm-sample                    # 20 mentions: Gemini verdict vs keyword scorer
```

## If something goes wrong

| Symptom | What it means / what to do |
|---|---|
| Lines like `... waiting for pullpush to reply (40s)` | Normal: the free archive is slow. A line prints at least every 20 s. |
| `HTTP 429` / `503`, `switching to arcticshift`, `Waiting 16 min` | Rate limit. It handles this by itself (retry → switch archive → wait). |
| `INCOMPLETE: N calls failed` | Some requests failed after all retries. Re-run the same script later: only the missing parts are fetched. |
| Window silent for more than a minute | Something is stuck: close the window and run the script again (nothing collected is lost). |
| App says "No data yet" | Run step 3 (or at least `rater.cli ingest`) first. |
| App shows old numbers | Refresh the browser tab. |
