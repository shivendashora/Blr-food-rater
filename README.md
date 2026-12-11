# HSR Layout Restaurant Rater

Rates restaurants in **HSR Layout, Bengaluru** from what people actually say about them on
**Reddit** and **YouTube**. Each restaurant gets a score for **taste, value, quality, service,
ambience and overall**, with an uncertainty range, a confidence level, and the real quotes behind
every number. Everything runs on free sources and free API tiers (₹0).

> How to run it: see **[COMMANDS.md](COMMANDS.md)**.
>
> **Just want to look at the results?** `snapshot/rater_snapshot.db` is a small copy of the latest run.
> After cloning, set up the environment and start the app (COMMANDS.md steps 1 and 4): it opens on the
> snapshot with no API keys and no collection run.

---

## What it produces

A web app (Streamlit) on top of a SQLite database:

- **Restaurant list**: score bars per aspect, `±` uncertainty, confidence (●●● high, ●●○ medium, ●○○ low)
  and how many mentions were used out of those found. Sort by score, or "conservative" (score − ±) so
  thinly reviewed places don't float to the top.
- **Restaurant page**: an aspect chart against the HSR average, a plain-English explanation of each
  score, every quote used (with a link to the original, its date and votes, and the model's one-line
  reason), and every mention that was **excluded, with the reason**.
- **Live updates**: the page checks the database every 30 s and reloads when new data has been scored.

Latest run (11 Dec 2026):

| | |
|---|---|
| Restaurants in the area (OpenStreetMap, 2 km) | 246 (66 chains dropped, 8 duplicate listings merged) |
| Texts collected | 3,240 (2,099 Reddit posts/comments, 1,141 YouTube comments), Jan 2023 – Dec 2026 |
| Restaurant mentions found → used | 1,008 → 441 (Reddit 164, YouTube 277) |
| Excluded | 268 no opinion · 212 not about this restaurant · 78 duplicates · 5 ads · 4 removed by moderators |
| Restaurants with a score (≥ 3 usable mentions) | 35 (taste for 19, ambience 5, value 4, quality 4) |

---

## How it works

```
 OpenStreetMap ──► restaurant list (config/areas/hsr_layout.yaml)
                          │
 Reddit (PullPush / Arctic Shift archives) ─┐
 YouTube Data API (comments) ───────────────┤──► data/raw/*.json  (every API reply cached on disk)
                                            ▼
   MATCH     which restaurant does each text name?  (aliases, typos, other-area and common-word guards)
   CLEAN     ads, duplicates, Kannada/Hindi code-mix tag, Reddit/YouTube deletion status
   JUDGE     Gemini reads each mention: about it? first-hand? ad? sarcastic? −2…+2 per aspect + quote
   SCORE     weights → author cap → shrinkage towards the HSR average → ± and confidence
                                            ▼
                       data/rater.db (SQLite) ──► app.py (Streamlit)
```

### 1. Restaurant list: OpenStreetMap (`rater/collect/places.py`)
- Nominatim turns "HSR Layout, Bengaluru" into coordinates; Overpass returns every named restaurant,
  café, fast-food place, bar, pub and ice-cream shop within 2 km (320 places).
- **Chains are dropped** (Domino's, KFC, MTR, Meghana Foods…): reviews of a chain rarely say which branch.
- **Duplicate listings are merged** ("Babai Tiffins" + "Babai Tiffins HSR High Street").
- **Aliases are generated from the name.** A name that is a single word ("Beanlore") or only dish words
  ("Donne Biryani", "Litti Chokha corner") is marked *ambiguous*, so the model has to confirm the match.

### 2. Collection
**Reddit** (`rater/collect/reddit.py`): r/bangalore, r/bengaluru, r/BangaloreFood.
- Searches "hsr + food word" (`hsr biryani`, `hsr cafe`, …: 9 words × 3 subreddits), then downloads the
  40 most-discussed **food** threads, because replies to "best biryani in HSR?" name places without
  repeating "HSR".
- Two free, keyless public archives: **PullPush** (history, about 2 months behind) and **Arctic Shift**
  (near-live).
- Built to survive free-tier limits: a heartbeat line every 20 s, retries with back-off, automatic
  switch to the other archive after 3 failures, a learned wait when both block (block lengths are
  recorded in `data/cache/rate_limits.json`), a time budget per run, and a save every 10 searches.
  Every reply is cached, so re-runs only fetch what is missing; `--new-only` fetches only posts since
  the last complete run.

**YouTube** (`rater/collect/youtube.py`): comments under review videos.
- Restaurants with the least evidence are searched first, plus area-wide searches ("best dosa HSR Layout").
- A video is kept only if its title or description names that restaurant, and not another area's branch.
- A comment under a video about one restaurant counts for it even if it doesn't repeat the name; the
  model confirms it.
- Guarded by the free quota (90 searches/day) and a time budget.

### 3. Matching (`rater/match.py`)
- Exact matches on aliases, plus typo-tolerant matching ("aasha tifins" → Asha Tiffins) that only
  counts when a **distinctive** word matches ("good pizza" ≠ Go Pizza).
- **Other-area guard**: "Atlantis in Koramangala", "Olive Street Food Cafe | BTM" are not credited to
  the HSR outlet.
- **Common-word guard**: one-word names that are everyday English ("Shift", "Hustle", "Namaste") only
  count with a food word nearby or when written as a name ("dinner at Broadway"); "I'll shift to HSR"
  is ignored. Word frequencies come from the free `wordfreq` list.

### 4. Cleaning and deletion handling (`rater/clean.py`, `rater/verify.py`)
- **Ads** (`#ad`, "use code", "invited by"…), **duplicates** (crossposts, copy-pasted reviews) and
  **code-mixed** text (Kannada/Hindi) are flagged, never silently deleted. The app shows why.
- **Deleted content is not used.** Items whose author account is `[deleted]`, whose text is
  `[removed]`, or whose post was removed by moderators are never saved. YouTube comments are re-checked
  with the free YouTube API and dropped if gone. Reddit items deleted *after* the archive copied them
  can be listed in `data/manual/removed_on_reddit.txt`.
- Each quote in the app carries a status marker: 🟢 checked still online · 🟡 post removed, comment
  still visible · ⚪ not yet checked (archived copy).

### 5. Judging (`rater/llm.py`)
Gemini (free tier, `gemini-flash-lite-latest`) reads mentions in batches of 12 and returns, per mention:
- `about_restaurant` (rejects homonyms, other branches and passing references)
- `is_firsthand`, `is_promotional`, `is_sarcastic`
- `taste`, `value`, `quality`, `service`, `ambience`, `overall` from −2 to +2, or **null if not mentioned**
- a verbatim **evidence quote**, checked to actually appear in the text
- a one-line reason

The prompt covers code-mixed English/Kannada/Hindi ("sakkath", "paisa vasool"), sarcasm,
recommendation lists and dish-name look-alikes. Answers are cached by prompt version, so re-runs cost
nothing; if a batch's answer can't be read, it is split and retried. A rule-based keyword scorer is the
offline fallback and the baseline.

### 6. Scoring (`rater/score.py`)
1. **Excluded** (weight 0): not about the restaurant · ad · duplicate · no opinion · deleted/removed.
2. **Weight** = source (Reddit 1.0, YouTube 0.8) × first-hand (1.0 / 0.5) × votes (up to ×2) ×
   recency (half-life 18 months). A comment listing 5+ restaurants counts as one review shared between them.
3. **Author cap**: one person's total weight per restaurant is capped, so a single fan can't carry a place.
4. **Shrinkage**: per aspect, `(Σw·x + 5·HSR average) / (Σw + 5)`. With few mentions a score stays near
   the area average; with many, the mentions dominate. Mapped to 0–10.
5. **Uncertainty**: `± = 1.96 × max(spread, 0.6) / √(effective n)`.
   - Fewer than **3** mentions about an aspect → no number shown.
   - ●●● high needs about 10 effective mentions and ± ≤ 1.2.
   - ●●○ medium needs about 5 and ± ≤ 2.0.

   **Overall** is the model's verdict on each whole comment, not the average of the aspects.

---

## Data sources and why

| Source | Access | Used for |
|---|---|---|
| Reddit via **PullPush** and **Arctic Shift** | free public archives, no key | main evidence |
| **YouTube Data API v3** | free key, 10,000 units/day | comments under review videos; deletion check |
| **OpenStreetMap** (Nominatim + Overpass) | free, no key | restaurant list and locations |
| **Gemini API** | free key | judging each mention |

Not used, and why:
- **Reddit's official API**: new keys need manual approval, and the project must stay key-free for Reddit.
- **reddit.com JSON pages**: they block programs (HTTP 403 / bot check); getting around that isn't appropriate.
- **Instagram**: no official API returns comment text for other people's posts, and scraping breaks the terms.
- **Zomato / Swiggy / Google reviews**: no free public API; scraping breaks their terms; Google Places needs a billing card.

---

## Project layout

```
app.py                     Streamlit app (list + restaurant page, live refresh)
rater/
  cli.py                   python -m rater.cli <command>   (see COMMANDS.md)
  config.py                settings from .env, paths
  collect/places.py        OpenStreetMap restaurant list
  collect/reddit.py        Reddit collector (archives, failover, budgets, caching)
  collect/youtube.py       YouTube collector
  collect/http.py          shared HTTP: rate limiting, retries, heartbeat, disk cache
  match.py                 restaurant matching with area / typo / common-word guards
  clean.py                 ads, duplicates, code-mix
  verify.py                deleted/removed status (archive records, YouTube API, manual list)
  llm.py                   Gemini judging (prompt, batching, repair, cache)
  lexicon.py               offline keyword scorer (fallback / baseline)
  score.py                 weights, shrinkage, uncertainty, confidence, explanations
  ingest.py                raw data → database (re-runnable)
  db.py, ui_data.py        SQLite schema and read access for the app
  show.py, llm_sample.py   inspection tools
  snapshot.py              builds snapshot/rater_snapshot.db (shareable, anonymised)
config/areas/hsr_layout.yaml   generated restaurant list
data/manual/removed_on_reddit.txt   links known to be deleted on Reddit
snapshot/rater_snapshot.db          anonymised results of the latest run (used when no local database)
run_full_pipeline.ps1  run_youtube.ps1  run_overnight.ps1  run_app.ps1
PLAN.md                    original design notes
```

Collected data, the database, caches, logs and `.env` are git-ignored; the pipeline rebuilds them.

**`snapshot/rater_snapshot.db`** (about 1.7 MB) is the only data in the repository. It is built by
`python -m rater.cli snapshot` and holds the restaurants, scores and, for each mention, a short quote
(at most 300 characters), link, date, votes, source, status and the model's verdict. It contains **no
author names, no full comment texts, no raw API replies, and nothing that was deleted or removed**. The
app reads it only when there is no local `data/rater.db`, and shows a banner saying so.

---

## Known limitations

- **Reddit deletions after archiving** can't be detected for free. They are excluded only once reported
  in `removed_on_reddit.txt`. YouTube deletions are detected automatically.
- **Edited comments** appear as first written (archive copy).
- **Coverage**: only texts that say "HSR" (plus the threads and videos pulled) are found. Places missing
  from OpenStreetMap aren't rated, and chains are excluded by design.
- **Service and quality** are rarely discussed, so most restaurants have no score for them. The app
  shows no number rather than a guess.
- **The model's accuracy hasn't been measured yet.** It was spot-checked on samples (19/20 correct on
  "is this about the restaurant?"). A labelled evaluation set is planned: `rater.cli make-labels` / `eval`.
- **The first collection is slow** (1.5–3 h) because of the free archives' rate limits. Re-runs and
  refreshes take minutes.

## With more time
- Hand-label 100 mentions and report precision/recall and Cohen's κ vs the keyword baseline.
- Per-branch scores for local chains; complaint clustering ("long wait", "oily"); score trends over time.
- More sources with free access as they become available; a second model to settle disagreements.

## AI tools used
- **Gemini** (`gemini-flash-lite-latest`, free tier) judges each mention, as described above.
- Development assistance: *(state any coding assistant you used here, if your submission asks for it)*
