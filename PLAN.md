# Bangalore Restaurant Rater: Pipeline and UI Plan

Working plan for the take-home assignment: collect Reddit and Instagram mentions of
Bangalore restaurants, score each restaurant on several dimensions with evidence, and
show the results in a simple interface. Budget: ₹0. Effort: 6–8 hours.
Principle from the brief: **a narrow version that works end to end beats a broad, half-finished one.**

Status as of 10 Dec 2026: the skeleton in this repo runs end to end offline
(`python -m rater.cli demo`). Section 9 lists what is left.

---

## 1. Decisions and why

### Data sources (all free, all through official or public APIs, no scraping)

| Source | Access | What we take | Role |
|---|---|---|---|
| **Reddit** via **Arctic Shift API** (`arctic-shift.photon-reddit.com/api`) | Keyless JSON API, near-live (measured about 30 s behind Reddit in Aug 2026) | Posts and comments from r/bangalore, r/BangaloreFood, r/bengaluru | Main evidence source |
| **Instagram** via **Graph API Business Discovery** | Free; Meta app in Development mode, own Creator account linked to a Facebook Page; no App Review | Captions, like count and comment count of the last ~50 posts of ~15 food-creator accounts plus restaurants' own accounts | Creator opinions; promotion signal |
| **YouTube Data API v3** | Free API key; 10,000 units/day; `commentThreads.list` = 1 unit; `search.list` has its own bucket of 100/day | Comments on Bangalore food-review videos | Comment-style public opinion, heavily code-mixed |
| **Google Places API (New)**, optional | Text Search with fields `rating,userRatingCount`; ~25 calls/month, within the free allowance; needs a billing account with a card | Google star rating | **Validation only**, never used in scoring |

### Routes rejected (say so in the README: shows awareness)

- **Official Reddit Data API**: since Nov 2025 new OAuth keys need manual approval under the Responsible Builder Policy; it will not arrive in time. The code has a `collect_praw()` stub for anyone who has approved keys.
- **`reddit.com/...json`**: unauthenticated access returns 403 since late May 2026.
- **Instagram comment text**: no official API returns comment text on media you don't own (the comments edge only works on the app user's own media; Business Discovery returns only `comments_count`). Hashtag Search needs App Review and still gives no comments. Scrapers (instaloader, Apify actors) break Instagram's terms, so they are not used. **YouTube comments replace Instagram comments as the commenter signal.**
- **Zomato / Swiggy**: no public API; scraping breaks their terms.
- **Manual copying**: avoided by request. The only hand-typed inputs are the restaurant list/aliases and about 15 Instagram creator usernames in config.

### LLM (free)

- Default: **Gemini API free tier** (key from aistudio.google.com, no card). Copy the exact free model ID from AI Studio into `GEMINI_MODEL`; model names change often.
- Fallbacks: **Groq** free tier or **Ollama** locally, via an OpenAI-compatible endpoint (`LLM_PROVIDER=openai`).
- Offline: a **rule-based lexicon scorer** (`LLM_PROVIDER=lexicon`). It is also the baseline the LLM must beat in evaluation.

### Stack

Python 3.11+, `requests`, `rapidfuzz`, `pyyaml`, `pandas`, `scipy`, `scikit-learn`, `streamlit`.
Storage: JSON files under `data/` (small data; easy to inspect and diff). Hosting for the demo: Streamlit Community Cloud or Hugging Face Spaces (free).

---

## 2. Architecture

```
config/restaurants.yaml ──┐   (23 restaurants, aliases, ambiguous names, IG handle, Google query)
config/instagram_accounts.yaml ┐
                               │
  ┌─────────── COLLECT ────────┴──────────────────────────────────┐
  │ reddit.py (Arctic Shift)   instagram.py (Business Discovery)   │
  │ youtube.py (Data API v3)   google_places.py (validation only)  │
  └──────────────┬─────────────────────────────────────────────────┘
                 ▼  data/raw/{reddit,instagram,youtube}.json  (normalised "documents")
            MATCH  (match.py)    alias + fuzzy → candidate mentions (doc × restaurant)
                 ▼
            CLEAN  (clean.py)    promo rules, duplicates, language tag (flag, never delete)
                 ▼
            ANNOTATE (llm.py)    batched LLM → about? firsthand? promo? sarcasm? 6 scores, quote
                 ▼  data/processed/mentions.json
            SCORE  (score.py)    weights → exclusions → author cap → Bayesian shrinkage → confidence
                 ▼  data/processed/scores.json
            UI     (app.py)      Streamlit list + detail with evidence
            EVAL   (evaluate.py) hand labels → P/R, accuracy, kappa; Spearman vs Google
```

Every HTTP response and every LLM response is **cached on disk** (`data/cache/`), keyed by the request.
Re-runs cost no quota and give the same results.

### Repo layout

```
rater/
  config.py            paths, settings, env, JSON helpers
  cli.py               python -m rater.cli <command>
  collect/
    http.py            polite GET/POST: min interval, backoff on 429/5xx, disk cache
    reddit.py          Arctic Shift collector  ✅
    instagram.py       Business Discovery collector  ✅ (remove manual-CSV path, see §9)
    youtube.py         YouTube collector  ⬜ TODO
    google_places.py   Google rating for validation  ✅
  match.py             Matcher, snippet, build_mentions  ✅
  clean.py             promo rules, dedup, language mix  ✅
  lexicon.py           offline baseline annotator  ✅
  llm.py               prompt, providers, batching, cache, validation  ✅ (untested against live API)
  score.py             aggregation and confidence  ✅
  pipeline.py          extract() and run_scoring()  ✅
  evaluate.py          make-labels, eval  ✅ (needs labels)
app.py                 Streamlit UI  ⬜ TODO
config/  data/  tests/fixtures/demo_docs.json (INVENTED sample texts for offline demo/tests)
```

---

## 3. Data contracts

### 3.1 Document (output of every collector)

```json
{
  "doc_id": "reddit:t1_abc123 | instagram:<media_id> | youtube:<comment_id>",
  "source": "reddit | instagram | youtube",
  "kind": "post | comment | caption",
  "author": "username (used only for per-author capping)",
  "text": "text to analyse",
  "context": "parent post title / video title / caption — helps with sarcasm and replies",
  "url": "permalink shown in the UI as evidence",
  "created_at": "ISO-8601 UTC",
  "score": 42,
  "owner_restaurant_id": "set only when the restaurant itself posted it",
  "context_restaurant_id": "optional: restaurant the parent thread/video is about (§4.4)"
}
```

### 3.2 Mention (one document × one restaurant)

Document fields plus:
`mention_id` (`<doc_id>|<restaurant_id>`), `restaurant_id`,
`match_type` (`exact | fuzzy | ambiguous | context | owner`), `matched_alias`,
`other_restaurants`, `snippet`, `owner_post`,
`promo_rules` (list of rule names), `language` (`en | code-mixed`), `duplicate_of`,
`annotation` (§3.3), and after scoring `excluded_reason`, `weight`, `author_capped`.

### 3.3 Annotation (LLM or lexicon)

```json
{
  "about_restaurant": true, "is_firsthand": true,
  "is_promotional": false, "is_sarcastic": false,
  "taste": 2, "value": null, "quality": null, "service": -1, "ambience": null, "overall": 1,
  "evidence": "exact quote ≤ 25 words, verified to appear in the text",
  "evidence_verified": true,
  "reasoning": "one sentence",
  "annotator": "gemini/<model> | lexicon"
}
```

Scores are integers from −2 to +2, or `null` when the text says nothing about that aspect.
**`null` is better than a guess**, and the prompt says so.

### 3.4 Scores (`scores.json`)

Per restaurant: `overall`, `overall_provisional`, `overall_lower`, `confidence`, `consistency`,
`recent_overall_10`, `mentions_total`, `mentions_used`, `excluded` (counts by reason), `sources`,
`code_mixed_share`, `sarcasm_flagged`, and `dimensions[d]` for taste, value, quality, service,
ambience and overall with:
`score` (0–10 or null), `provisional`, `raw_mean_10`, `prior_10`, `interval` (±), `n`, `n_eff`,
`positive/negative/neutral`, `agreement`, `confidence`, `evidence_ids` (sorted by weight),
`explanation` (plain-English sentence generated from the numbers).

---

## 4. Pipeline stages in detail

### 4.1 Restaurant list (`config/restaurants.yaml`): done

23 well-known Bangalore places (Vidyarthi Bhavan, MTR, CTR, Rameshwaram Cafe, Meghana Foods,
Nagarjuna, Nandhini, Empire, Truffles, Toit, Koshy's, Karavalli, …), each with:
- `aliases`: spellings and nicknames (`meghana's`, `meghanas`, `meghna`, `shri sagar` for CTR)
- `ambiguous`: aliases that also mean something else: `nandini` (KMF milk), `mtr` (packaged foods),
  `empire`, `vb`, `smh`, `airlines`, `arbor`. Matches only through these must be confirmed by the LLM.
- `instagram`: the restaurant's own handle (fill in after checking it); `google_query`.

### 4.2 Collectors

**Reddit (Arctic Shift), done.**
- `GET /api/posts/search?subreddit=<sub>&query=<term>&after=2023-01-01&limit=auto&sort=desc&fields=...`
- `GET /api/comments/search?subreddit=<sub>&body=<term>&...` (text search must be scoped to a subreddit)
- `GET /api/posts/ids?ids=<≤500 ids>&fields=id,title` to get each comment's parent post title as context
- At least 2 s between calls (maintainer's guidance). Errors come back as `{"data": null, "error": "..."}`:
  retry "Timeout" errors with a longer pause, skip others, never cache errors.
- Terms per restaurant: first 3 aliases + first ambiguous alias. Roughly 23 × 4 × 3 subs × 2 kinds ≈ 550 calls ≈ 20 min, run once, then cached.
- Stretch: for posts whose title names exactly one restaurant, pull the whole thread
  (`/api/comments/tree?link_id=...`) so replies that don't repeat the name still count (§4.4).

**Instagram (Business Discovery), done; remove the manual CSV path.**
- `GET /{IG_USER_ID}?fields=business_discovery.username(<u>){username,media.limit(50){id,caption,like_count,comments_count,timestamp,permalink}}`
- Accounts: `config/instagram_accounts.yaml` (≈15 public food-creator professional accounts) and
  every restaurant's own handle (tagged `owner_restaurant_id` and always excluded from scoring).
- Private, personal or age-gated accounts fail: log and skip.
- Setup: Creator account → link Facebook Page → developers.facebook.com app (Business) → add Instagram
  (Facebook Login) → Development mode → Graph API Explorer token with `instagram_basic`,
  `pages_show_list`, `pages_read_engagement` → long-lived token → IG user id from
  `/me/accounts?fields=instagram_business_account`. Env: `IG_USER_ID`, `IG_ACCESS_TOKEN`, `GRAPH_VERSION` (default v27.0).

**YouTube, TODO (≈45 min).** New file `rater/collect/youtube.py`:
1. For each restaurant: `search.list` with `part=snippet&type=video&q="<name> bangalore review"&regionCode=IN&maxResults=5&publishedAfter=<SINCE>`.
   One call per restaurant; 23 calls fit the 100/day search allowance.
2. Keep videos whose title or description matches the restaurant (run `Matcher` on them); drop the rest.
3. For each kept video (≤ 3 per restaurant): `commentThreads.list` with
   `part=snippet&videoId=...&maxResults=100&order=relevance&textFormat=plainText`, following `nextPageToken`
   up to 3 pages. Cost: 1 unit per page.
4. Documents: `source=youtube`, `kind=comment`, `context=<video title>`, `url=https://www.youtube.com/watch?v=<id>&lc=<commentId>`,
   `score=likeCount`, `context_restaurant_id=<restaurant the video is about>`.
5. Env: `YOUTUBE_API_KEY`. Add `youtube` to `pipeline.load_docs()` and to `cli.py` (`collect-youtube`).

**Google Places, done (optional).** One Text Search per restaurant with field mask
`places.id,places.displayName,places.formattedAddress,places.rating,places.userRatingCount,places.googleMapsUri`.
Output is git-ignored (Google's caching terms). Used only in `evaluate.py`.

### 4.3 Matching (`match.py`), done

1. `normalise()`: NFKC, lower case, drop apostrophes (`meghana's` → `meghanas`), strip URLs, `#`/`@`, punctuation.
2. Exact word-boundary regex on every alias → `exact`, or `ambiguous` for ambiguous aliases.
3. Fuzzy pass (rapidfuzz `ratio ≥ 88`) on sliding token windows, only for aliases ≥ 7 characters,
   same first letter → `fuzzy` (catches `vidhyarthi bhavan`, `rameswaram cafe`).
4. One mention per (document, restaurant). `other_restaurants` is kept so the LLM knows it's a comparison.

### 4.4 Context attribution, TODO (≈20 min)

A YouTube comment under "Meghana Foods review" usually doesn't say "Meghana". If a document has
`context_restaurant_id` and **no** restaurant matched in its own text, create a mention with
`match_type=context`. The LLM's `about_restaurant` check confirms it. The same mechanism serves Reddit
whole-thread collection if it's added.

### 4.5 Cleaning (`clean.py`), done

All rules **flag**; nothing is deleted. The UI shows excluded mentions with their reason.
- **Promotion rules**: `#ad/#sponsored/#collab/#gifted/#invite`, "invited by", "thanks for hosting us",
  "paid partnership", "use code", "link in bio", "book now", "giveaway", "% off", plus the restaurant's own account.
  The LLM's `is_promotional` is OR-ed with these rules.
- **Duplicates**: per restaurant, exact hash of normalised text; for texts ≥ 40 chars also
  `token_set_ratio ≥ 92` with similar length. The earliest one is kept; the rest get `duplicate_of`.
  Catches crossposts, copy-pasted reviews and reposted captions.
- **Language tag**: Devanagari/Kannada script, or ≥ 2 romanised Hindi/Kannada words
  (`sakkath, chennagide, bekar, paisa vasool, ekdum, mast, …`) → `code-mixed`. Used for evaluation subsets and the UI badge.

### 4.6 Annotation (`llm.py`), done; verify against the live API

- Batch of 12 mentions per call, `temperature=0`, JSON output (Gemini `responseMimeType=application/json`).
- At least 6 s between calls (free tiers allow roughly 10 requests a minute). If a batch fails (quota or bad JSON),
  that batch falls back to the lexicon scorer and the run continues.
- Prompt essentials (see `SYSTEM` in `llm.py`):
  - read informal English mixed with romanised Kannada/Hindi as a local would, with examples
  - judge only the target restaurant, even in comparisons
  - `about_restaurant=false` for homonyms (Nandini milk, MTR mixes, actor Nagarjuna) and for passing references
  - undo sarcasm before scoring ("great, only waited 90 minutes for a dosa" → service −2)
  - `null` for aspects that aren't mentioned; never guess
  - evidence must be a verbatim quote
- Validation: clamp scores to −2..2, coerce booleans, and **drop evidence that isn't found in the text** (`evidence_verified`).
- Cache key: (prompt version, model, mention id, text, context). Bump `PROMPT_VERSION` whenever the prompt changes.
- Parent context is passed in (post title, video title, caption), which matters for sarcasm and short replies like "100% agree".

### 4.7 Scoring (`score.py`), done

**Exclusion** (weight = 0, but kept and shown): not about the restaurant · restaurant's own post ·
promotional · duplicate · no opinion expressed (all scores null, e.g. questions).

**Mention weight** = source (Reddit 1.0, YouTube 0.8 *(add)*, Instagram 0.7)
× first-hand (1.0, or 0.5 for hearsay)
× engagement (`min(2, 1 + ln(1+votes)/4)`, 0.6 if downvoted)
× recency (half-life 540 days).

**Author cap**: one author's total weight for one restaurant is capped at 1.5. One enthusiastic regular can't carry a place.

**Per dimension** (taste, value, quality, service, ambience, overall):
- weighted mean `m`, weighted std `s`, effective sample size `n_eff = (Σw)² / Σw²`
- **Bayesian shrinkage** toward the city-wide mean `g` of that dimension, with prior strength K = 5:
  `shrunk = (Σw·m + K·g) / (Σw + K)`. Few mentions → close to average; many → the data dominates.
- 0–10 scale: `(shrunk + 2) / 4 × 10`
- ± interval: `1.96 × max(s, 0.6) / √n_eff`, scaled to 0–10. The 0.6 floor stops three identical raves from claiming certainty.
- **Confidence**: `insufficient` if n < 3 (no number shown, only "provisional" in a tooltip);
  `high` if n_eff ≥ 10 and ± ≤ 1.2; `medium` if n_eff ≥ 5 and ± ≤ 2.0; otherwise `low`.
- `agreement` = share of mentions on the majority side; `explanation` = generated sentence
  ("14 usable mentions discuss taste: 10 positive, 3 negative, 1 neutral … pulled towards the city average … confidence: medium").

**Extra dimensions**: `consistency` = 10 × (1 − std(overall)/2) when there are ≥ 5 mentions;
`recent_overall_10` = mean over the last 180 days when there are ≥ 3 mentions (shows a trend arrow).

**Ranking**: default by `overall`; the UI can also sort by `overall_lower` (score − interval), which is
the conservative "fairly sure it's at least this good" order, so thinly evidenced places don't float to the top.

### 4.8 Evaluation (`evaluate.py`), done; needs labels

1. `python -m rater.cli make-labels -n 100` samples 100 mentions, half from the hard cases
   (ambiguous or fuzzy matches, code-mixed, Instagram/YouTube), into `data/eval/to_label.csv`.
   **Model outputs aren't in the sheet**, so labelling isn't anchored. Fill in `gold_about`, `gold_promotional`, `gold_sarcastic` (1/0)
   and `gold_<dimension>` (−2..2, blank = not mentioned). Save as `data/eval/labels.csv`.
2. `python -m rater.cli eval` reports, for the LLM **and** the lexicon baseline:
   matching P/R, promo P/R, sarcasm recall, per-dimension polarity accuracy and Cohen's κ,
   each on all / code-mixed / sarcastic subsets. Writes `data/eval/report.json`.
3. Spearman ρ between `overall_provisional` and the Google rating (expect moderate positive, not 1.0).
4. Stability (README, optional): re-annotate with a second free model (Groq) and report how many
   restaurants change confidence band or move more than 1 point.

---

## 5. UI approach (Streamlit, `app.py`): TODO (≈1 hr)

Goal: a reviewer understands any score in under 30 seconds, and can click through to the original posts.

### 5.1 Page 1: Restaurant list

```
┌───────────────────────────────────────────────────────────────────────────────┐
│ 🍽  Bangalore Restaurant Rater            Data: Reddit · Instagram · YouTube  │
│ Updated 10 Dec 2026 · 23 restaurants · 1,240 mentions (870 used)             │
├───────────────────────────────────────────────────────────────────────────────┤
│ Sort: [Overall ▾] [Conservative (lower bound)]   Min confidence: [Low ▾]      │
│ Dimension focus: (•) Overall ( ) Taste ( ) Value ( ) Quality ( ) Service ...  │
├──────────────────────┬────────┬──────┬──────┬───────┬───────┬──────┬────────┤
│ Restaurant           │Overall │Taste │Value │Quality│Service│Amb.  │Evidence│
├──────────────────────┼────────┼──────┼──────┼───────┼───────┼──────┼────────┤
│ Vidyarthi Bhavan     │ 8.1 ±.6│ 8.6  │ 8.0  │ 7.9   │ 6.2   │  —   │ ●●● 64 │
│ CTR                  │ 7.9 ±.9│ 8.8  │ 7.5  │  —    │ 6.8   │  —   │ ●●○ 31 │
│ Meghana Foods        │ 6.4 ±.7│ 7.1  │ 7.4  │ 5.2   │ 4.9   │ 5.0  │ ●●● 88 │
│ Toit                 │  —     │  —   │  —   │  —    │  —    │ 7.0* │ ○○○  2 │
└──────────────────────┴────────┴──────┴──────┴───────┴───────┴──────┴────────┘
  ●●● high  ●●○ medium  ●○○ low  ○○○ not enough evidence   — = no score   * provisional
```

- `st.dataframe` with `column_config.ProgressColumn` (0–10) for the score columns. Hide a number when confidence is `insufficient`.
- Confidence dots and the count of used mentions in an "Evidence" column. The ± interval sits next to Overall.
- Filters in the sidebar: min confidence, source toggles, "include code-mixed only" (for the demo).
- Row selection (`on_select="rerun"`) or a selectbox opens the detail view. Store the choice in `st.session_state` / query params so the URL is shareable.
- A banner if any doc_id starts with `demo:` ("Showing invented demo data").

### 5.2 Page 2: Restaurant detail

```
┌─ Meghana Foods ─────────────────────────────── confidence ●●● high ─────────┐
│ Overall 6.4 ± 0.7   Consistency 6.1   Last 6 months: 5.8 ↓                   │
│ 88 mentions found → 61 used · excluded: 12 duplicate · 9 promotional ·       │
│   4 not about it · 2 no opinion      Sources: Reddit 52 · YouTube 30 · IG 6  │
├───────────────────────────────────────────────────────────────────────────────┤
│ [bar chart: 6 dimensions, score with ± error bar, grey bar = city average]   │
├───────────────────────────────────────────────────────────────────────────────┤
│ ▸ Taste 7.1 ± 0.8  (●●● 34 mentions: 26 + / 6 − / 2 neutral, 76% agree)      │
│     "34 usable mentions discuss taste … pulled towards city avg 6.0 …"       │
│     ┌ + "boneless biryani sakkath taste maga"  r/bangalore · ▲120 · Oct 2026 ↗│
│     │   🏷 code-mixed   model: positive taste, Kannada slang "sakkath"=great  │
│     ├ − "biryani was bland last two times"     r/bangalore · ▲64 · Nov 2026 ↗│
│     └ … show all 34                                                          │
│ ▸ Value 7.4 ± 0.9 …                                                          │
│ ▸ Service 4.9 ± 1.1 …  includes 🙃 sarcasm: "Oh great, only waited 70 min…"   │
├───────────────────────────────────────────────────────────────────────────────┤
│ ▸ Excluded mentions (27)   [tab: promotional | duplicate | not about | none] │
│     "Use code FOOD10 … #ad"   → promotional (ad hashtag, call to action)      │
└───────────────────────────────────────────────────────────────────────────────┘
```

- Header metrics with `st.metric`; mention funnel (found → used, and why the rest were excluded). This is where the noise handling is visible.
- Dimension chart: horizontal bars with error bars and a city-average marker (Altair, built into Streamlit).
- One `st.expander` per dimension: the generated `explanation`, then evidence cards sorted by weight,
  showing a quote (verified evidence, else the snippet), sentiment sign, source, votes, date and a link to the original, plus badges:
  `code-mixed`, `sarcasm`, `fuzzy/ambiguous match`, `author capped`, and the model's one-line reasoning.
- "Excluded mentions" expander with tabs by reason, so reviewers can check the filters.
- Footer: "How scores work" expander with the shrinkage formula and confidence rules in plain words.

### 5.3 Page 3 (optional): Evaluation

If `data/eval/report.json` exists: LLM vs lexicon table, κ by subset, Spearman vs Google with a scatter plot.
This is useful in the walkthrough recording.

### 5.4 Implementation notes

- Load with `@st.cache_data` from `data/processed/scores.json` and `mentions.json`. The UI never calls APIs.
- Keep `app.py` under ~250 lines; put formatting helpers in `rater/ui_helpers.py` if it grows.
- Test with `streamlit.testing.v1.AppTest` (headless) against the demo data.

---

## 6. Setup

```bash
python -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env        # fill in keys you have; everything is optional except one LLM option
python -m rater.cli demo    # offline sanity check on invented data
streamlit run app.py
```

`.env` keys: `LLM_PROVIDER` (gemini | openai | lexicon), `GEMINI_API_KEY`, `GEMINI_MODEL`,
`OPENAI_BASE_URL`, `OPENAI_API_KEY`, `OPENAI_MODEL`, `IG_USER_ID`, `IG_ACCESS_TOKEN`, `GRAPH_VERSION`,
`YOUTUBE_API_KEY`, `GOOGLE_MAPS_API_KEY` (optional), `SUBREDDITS`, `SINCE`, `PRIOR_K`, `MIN_MENTIONS`,
`HALF_LIFE_DAYS`, `RATER_DATA_DIR`.

Real run: `python -m rater.cli collect && python -m rater.cli extract && python -m rater.cli score`.

---

## 7. Tests (`tests/`)

- `test_match.py`: aliases, apostrophes, fuzzy typos, ambiguous tagging, short aliases not fuzzy-matched, multiple restaurants in one text.
- `test_clean.py`: each promo rule; exact and near duplicates; short texts only exact-deduped; language tagging.
- `test_lexicon.py`: negation ("not worth"), negator belonging to another phrase ("no seating and waited").
- `test_score.py`: shrinkage pulls small samples toward the prior; < 3 mentions → insufficient; author cap; exclusions get weight 0.
- `test_llm.py`: `_parse` handles fenced or wrapped JSON; `_validate` clamps, coerces and drops unverified evidence; provider failure falls back to the lexicon (mock `requests.post`).
- `test_app.py`: AppTest renders list and detail on demo data without exceptions.

---

## 8. Risks and fallbacks

| Risk | Fallback |
|---|---|
| Arctic Shift slow or down (volunteer-run, no SLA) | Responses are cached; run collection early; reduce `SUBREDDITS`/terms; Arctic Shift also publishes monthly dumps |
| Gemini free quota hit mid-run | Cache resumes where it stopped; switch to Groq/Ollama via `LLM_PROVIDER=openai`; lexicon fallback per batch |
| Instagram token or permission issues | Instagram is a minor source; pipeline runs without it. Document it in the README |
| Few mentions for some restaurants | That's what shrinkage and the "insufficient" label are for. Say so in the walkthrough |
| LLM mislabels sarcasm or code-mix | Measured in evaluation; show examples in the README |

---

## 9. What's left, in order (≈4.5–5.5 hrs)

1. **Instagram cleanup** (10 min): delete `collect_manual()` and the CSV path from `instagram.py`; update its docstring.
2. **YouTube collector** (45 min): §4.2; add to `load_docs()`, the CLI and `SOURCE_WEIGHT` (0.8).
3. **Context attribution** (20 min): §4.4 in `match.build_mentions`.
4. **Real collection run** (30 min, mostly waiting): Reddit, Instagram, YouTube, Google.
5. **LLM run and prompt check** (45 min): annotate, read 30 random outputs, fix the prompt, bump `PROMPT_VERSION`, re-run.
6. **Streamlit UI** (1 hr): §5.
7. **Tests** (30 min): §7.
8. **Evaluation** (1–1.5 hrs): label 100, run eval, put the numbers in the README.
9. **README, AI-tools note, recording** (1 hr): §10.

## 10. Submission checklist

- **README**: setup; architecture diagram; data sources and *why the others were rejected*; noise handling
  (sarcasm, code-mix, promo, duplicates) with real examples; trust rules (shrinkage, confidence, minimum mentions);
  evaluation results table; limitations; "with more time".
- **With more time**: Meta App Review for hashtag search; whole-thread Reddit collection; per-branch scores
  (Meghana has many outlets); embedding-based clustering of complaints ("long wait", "oily"); time-series trends;
  a second model to adjudicate disagreements; active learning on uncertain mentions; a larger labelled set with two annotators.
- **AI tools note**: which assistant was used for planning/code, which LLM annotates mentions (model ID, free tier),
  and what was checked by hand (prompt outputs, eval labels).
- **5-minute walkthrough**: problem (30 s) → sources and constraints (45 s) → pipeline on one real mention end to end:
  raw → match → flags → LLM JSON → weight (90 s) → UI list and a detail page with sarcasm, code-mix and an excluded promo post (90 s)
  → evaluation numbers and trust rules (45 s) → what's next (15 s).
