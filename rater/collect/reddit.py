"""Reddit posts and comments through a free, keyless public archive API.

Backends (REDDIT_BACKEND in .env), both free and keyless, no scraping:
  * pullpush     api.pullpush.io: Pushshift-compatible archive. Slow (10-60 s per
                 call) but dependable. Default.
  * arcticshift  arctic-shift.photon-reddit.com: near-live, but volunteer-run and
                 rate-limits hard ("Timeout. Maybe slow down a bit").
  Failover (REDDIT_FAILOVER=true, default): after 3 failed calls in a row the
  collector switches to the other archive and retries the same item there
  (at most REDDIT_MAX_SWITCHES times), then saves and stops if both are blocked.
Why not the official API: new OAuth keys need manual Responsible Builder review
(since Nov 2025), and unauthenticated reddit.com/*.json returns 403 since mid-2026.

What gets searched:
  * Area mode (TARGET_AREA set, default): "<area term> <food word>" in every
    subreddit ("hsr biryani", "hsr cafe"...), for posts and comments; then the
    full comment threads of the matching posts, because replies to "best biryani
    in HSR?" name restaurants without repeating "HSR". Restaurants are matched
    later in match.py.
  * City mode (TARGET_AREA empty): the first aliases of each restaurant.

Run:  python -m rater.cli collect-reddit            (full)
      python -m rater.cli collect-reddit --quick    (small check: 1 subreddit, 3 queries)
"""
from __future__ import annotations

import json
import os
import statistics
import time
from datetime import datetime, timezone

from rater.collect import http
from rater.collect.http import get_json
from rater.config import (AREA_TERMS, CACHE, RAW, REDDIT_BACKEND, REDDIT_FOOD_WORDS, SINCE, SUBREDDITS,
                          TARGET_AREA, load_restaurants, read_json, write_json)
from rater.match import FOOD_CUES as MATCH_FOOD_CUES
from rater.match import Matcher, normalise

MAX_PAGES = int(os.getenv("REDDIT_MAX_PAGES", "3"))          # 100 rows per page
MAX_THREADS = int(os.getenv("REDDIT_MAX_THREADS", "40"))      # comment threads to pull
SINCE_TS = int(datetime.fromisoformat(SINCE).replace(tzinfo=timezone.utc).timestamp())
# Searches ask for posts after this time. A normal run uses SINCE; a --new-only run
# uses the last completed run minus a day of overlap, so only new posts are fetched.
_after_ts = SINCE_TS
STATE_FILE = CACHE / "reddit_state.json"

PP = "https://api.pullpush.io/reddit/search"
AS = "https://arctic-shift.photon-reddit.com/api"
AS_POST_FIELDS = "id,title,selftext,author,created_utc,score,num_comments,subreddit"
AS_COMMENT_FIELDS = "id,body,author,created_utc,score,link_id,parent_id,subreddit"

# A thread is worth pulling only if it is about food: one of these words, or a
# restaurant name, must appear in the post's title.
FOOD_CUES = set(REDDIT_FOOD_WORDS) | MATCH_FOOD_CUES | {"ramen", "sushi", "eatery"}


def _is_food_thread(p: dict, matcher: Matcher) -> bool:
    # Title only: every post already contains the search words ("hsr food") somewhere
    # in its body, so the body can't tell a food thread from a lost-dog thread.
    text = p.get("title", "")
    if FOOD_CUES & set(normalise(text).split()):
        return True
    # One-word names ("shift", "namaste") alone don't make a thread about food.
    return any(h["match_type"] != "ambiguous" for h in matcher.match(text).values())


def log(msg: str) -> None:
    """Every progress line carries the time, so rate-limit gaps can be read off the log."""
    print(f"{time.strftime('%H:%M:%S')} {msg}", flush=True)


def _iso(ts) -> str:
    return datetime.fromtimestamp(int(float(ts)), tz=timezone.utc).isoformat()


FAILED_CALLS = 0          # calls that returned nothing because of an error (not cached)
_streak = 0               # consecutive failed calls: a long streak means we're rate-limited
MAX_FAIL_STREAK = int(os.getenv("REDDIT_MAX_FAIL_STREAK", "3"))


# --- Learned cooldown ---------------------------------------------------------
# Each time a backend blocks us we note when; when it works again the gap is saved
# here. When BOTH backends block, the collector waits the typical gap (median of the
# recorded ones) and carries on, instead of quitting.
RATE_FILE = CACHE / "rate_limits.json"
DEFAULT_COOLDOWN_MIN = float(os.getenv("REDDIT_COOLDOWN_MIN", "22"))
MAX_WAITS = int(os.getenv("REDDIT_MAX_WAITS", "12"))   # 12 x ~20 min: rides out long blocks
_blocked_since: dict[str, float] = {}


def _rate_history() -> dict:
    try:
        return json.loads(RATE_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _record_block_end(backend: str) -> None:
    started = _blocked_since.pop(backend, None)
    if started is None:
        return
    minutes = round((time.time() - started) / 60, 1)
    hist = _rate_history()
    hist.setdefault(backend, []).append({"blocked_at": time.strftime("%Y-%m-%d %H:%M", time.localtime(started)),
                                         "minutes": minutes})
    RATE_FILE.parent.mkdir(parents=True, exist_ok=True)
    RATE_FILE.write_text(json.dumps(hist, indent=1), encoding="utf-8")
    log(f"[reddit] {backend} is answering again after {minutes} min block (recorded)")


def learned_cooldown_min() -> float:
    """Median length of recorded blocks across backends; DEFAULT_COOLDOWN_MIN if none yet."""
    gaps = [g["minutes"] for v in _rate_history().values() for g in v if g.get("minutes", 0) >= 3]
    return round(statistics.median(gaps), 1) if gaps else DEFAULT_COOLDOWN_MIN


# Guards so a run can never hang: a request with no data for REQUEST_TIMEOUT s is
# abandoned (counts as a failure), and a whole collect run stops after its time budget,
# saving what it has (the pipeline then moves on; a re-run continues from the cache).
REQUEST_TIMEOUT = float(os.getenv("REDDIT_REQUEST_TIMEOUT", "120"))
TIME_BUDGET_MIN = float(os.getenv("REDDIT_TIME_BUDGET_MIN", "180"))
_deadline: float | None = None


def _minutes_left() -> float:
    return float("inf") if _deadline is None else (_deadline - time.time()) / 60


class RateLimited(Exception):
    """Too many failures in a row: switch backend, or save what we have and re-run later."""


class TimeBudgetExceeded(RateLimited):
    """The run's time budget is used up: save, report INCOMPLETE, let the pipeline move on."""


# Failover: when the current archive blocks us, continue on the other one.
BACKENDS = ["pullpush", "arcticshift"]
_backend = REDDIT_BACKEND if REDDIT_BACKEND in BACKENDS else "pullpush"
_switches = 0
_waits = 0
_on_wait = None           # callback that saves collected data before a long wait
MAX_SWITCHES = int(os.getenv("REDDIT_MAX_SWITCHES", "3"))
FAILOVER = os.getenv("REDDIT_FAILOVER", "true").lower() == "true"


def _with_failover(fn, *args):
    """Run fn; if the current backend rate-limits us, switch to the other and retry the same item."""
    global _backend, _switches, _streak, _waits
    while True:
        if _minutes_left() <= 0:
            raise TimeBudgetExceeded(f"time budget of {TIME_BUDGET_MIN:.0f} min used up")
        try:
            return fn(*args)
        except TimeBudgetExceeded:
            raise
        except RateLimited as e:
            if not FAILOVER or _switches >= MAX_SWITCHES:
                if _waits >= MAX_WAITS:
                    raise
                # Both archives are blocking us: wait the typical block length, then retry,
                # but never past the time budget.
                wait = min(learned_cooldown_min(), _minutes_left() - 1)
                if wait <= 1:
                    raise TimeBudgetExceeded(f"blocked and only {_minutes_left():.0f} min of the "
                                             f"{TIME_BUDGET_MIN:.0f}-min budget left")
                wait = round(wait, 1)
                _waits += 1
                if _on_wait:
                    _on_wait()                      # save progress before sleeping
                log(f"[reddit] ### both archives are blocking us. Waiting {wait} min "
                    f"(learned from past blocks), wait {_waits}/{MAX_WAITS}; resume at "
                    f"{time.strftime('%H:%M', time.localtime(time.time() + wait * 60))}")
                end = time.time() + wait * 60
                while time.time() < end:
                    time.sleep(min(60, max(0, end - time.time())))
                    left = max(0, end - time.time()) / 60
                    if left > 0.1:
                        log(f"[reddit]     still waiting for the rate limit to clear... {left:.0f} min "
                            f"left (resumes {time.strftime('%H:%M', time.localtime(end))})")
                _switches, _streak = 0, 0
                continue
            old = _backend
            _backend = next(b for b in BACKENDS if b != old)
            _switches += 1
            _streak = 0
            log(f"[reddit] >>> {old} is blocking us ({e}); switching to {_backend} "
                  f"(switch {_switches}/{MAX_SWITCHES})")


def _reset_seconds(default: float = 30, cap: float = 90) -> float:
    """Seconds until Arctic Shift's rate-limit window resets, from its response headers."""
    h = http.last_headers or {}
    try:
        return min(cap, float(h["x-ratelimit-reset"]) + 2)
    except (KeyError, ValueError):
        pass
    try:
        return min(cap, max(2.0, float(h["x-ratelimit-reset-at"]) / 1000 - time.time() + 2))
    except (KeyError, ValueError):
        return default


def _call(url: str, params: dict, label: str = "") -> list[dict]:
    """One API call; a failure is logged and returns [] so one bad query never stops a run.

    get_json already retries 429/5xx five times with growing pauses, so a call that
    still fails is not retried again here. After MAX_FAIL_STREAK failures in a row the
    server is clearly limiting us: RateLimited is raised so the run saves and stops.
    Successful responses are cached, so the next run only fetches what failed.
    """
    global FAILED_CALLS, _streak
    interval = 1.0 if _backend == "pullpush" else 3.0
    for attempt in range(3):
        t0 = time.time()
        if label:
            print(f"{time.strftime('%H:%M:%S')}    -> {_backend} {label}", flush=True)
        try:
            resp = get_json(url, params=params, min_interval=interval,
                            use_cache=(attempt == 0), timeout=REQUEST_TIMEOUT)
        except Exception as e:                       # 429/5xx after 5 retries, network error
            log(f"   ! {type(e).__name__}: {str(e)[:120]}")
            break
        if isinstance(resp, dict) and resp.get("data") is not None:
            _streak = 0
            _record_block_end(_backend)
            took = time.time() - t0
            if label:
                print(f"{time.strftime('%H:%M:%S')}      ok {len(resp['data'])} rows "
                      + ("(saved earlier)" if took < 0.3 else f"in {took:.0f}s"), flush=True)
            return resp["data"]
        err = resp.get("error", "unknown error") if isinstance(resp, dict) else "bad response"
        if "timeout" not in str(err).lower():
            log(f"   ! {_backend}: {err}")
            break
        # Arctic Shift's "Timeout. Maybe slow down a bit" = our query budget for the
        # current ~1-minute window is used up. Retrying after a few seconds only keeps
        # it used up, so wait until the window resets (x-ratelimit-reset seconds).
        reset = _reset_seconds()
        log(f"   ! {_backend}: {err} -> waiting {reset:.0f}s for its rate-limit window to reset")
        time.sleep(reset)
    FAILED_CALLS += 1
    _streak += 1
    _blocked_since.setdefault(_backend, time.time())
    if _streak >= MAX_FAIL_STREAK:
        raise RateLimited(f"{_streak} failed calls in a row")
    return []


def _search(kind: str, subreddit: str, q: str) -> list[dict]:
    """kind: 'posts' | 'comments'. Pages backwards in time until SINCE or MAX_PAGES."""
    out, before = [], None
    for page in range(1, MAX_PAGES + 1):
        if _backend == "arcticshift":
            params = {"subreddit": subreddit, ("query" if kind == "posts" else "body"): q,
                      "after": datetime.fromtimestamp(_after_ts, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%S"),
                      "limit": 100, "sort": "desc",
                      "fields": AS_POST_FIELDS if kind == "posts" else AS_COMMENT_FIELDS}
            if before:
                params["before"] = before
            rows = _call(f"{AS}/{kind}/search", params, f"{kind} r/{subreddit} '{q}' page {page}")
        else:
            params = {"subreddit": subreddit, "q": q, "size": 100, "after": _after_ts,
                      "sort": "desc", "sort_type": "created_utc"}
            if before:
                params["before"] = before
            rows = _call(f"{PP}/{'submission' if kind == 'posts' else 'comment'}/", params,
                         f"{kind} r/{subreddit} '{q}' page {page}")
        out += rows
        if len(rows) < 100:
            break
        before = min(int(float(r["created_utc"])) for r in rows)
    return out


def _thread(post_id: str) -> list[dict]:
    if _backend == "arcticshift":           # Arctic Shift wants the "t3_" prefix
        return _call(f"{AS}/comments/search", {"link_id": f"t3_{post_id}", "limit": 100,
                                               "fields": AS_COMMENT_FIELDS}, f"thread {post_id}")
    return _call(f"{PP}/comment/", {"link_id": post_id, "size": 100}, f"thread {post_id}")


def _queries(restaurants: list[dict], quick: bool) -> list[str]:
    if TARGET_AREA:
        words = REDDIT_FOOD_WORDS[:3] if quick else REDDIT_FOOD_WORDS
        return [f"{a} {w}" for a in AREA_TERMS for w in words]
    terms = []
    for r in restaurants:
        terms += r["aliases"][:3] + r["ambiguous"][:1]
    return terms[:3] if quick else terms


# What the archive already knows was deleted / removed when it saved the item.
# Items deleted AFTER being archived can't be seen here (see ingest: removed_on_reddit.txt).
GONE_TEXT = {"[removed]", "[deleted]", "[ removed by reddit ]", "[removed by reddit]"}
GONE_AUTHORS = {"[deleted]"}
SKIPPED = {"deleted author": 0, "removed text": 0, "reported removed on Reddit": 0,
           "removed post (title only left)": 0}


def _gone(text: str | None, author: str | None) -> str | None:
    if (author or "") in GONE_AUTHORS:
        return "deleted author"
    if (text or "").strip().lower() in GONE_TEXT:
        return "removed text"
    return None


def permalink(subreddit: str | None, post_id: str, comment_id: str | None = None) -> str:
    """Reddit's standard link form: /r/<sub>/comments/<post>/comment/<comment>/."""
    base = f"https://www.reddit.com/r/{subreddit}/comments/{post_id}/" if subreddit         else f"https://www.reddit.com/comments/{post_id}/"
    return base + (f"comment/{comment_id}/" if comment_id else "")


def _reported_gone() -> set[str]:
    """doc_ids known to be deleted/removed on Reddit (data/manual/removed_on_reddit.txt):
    these are never saved, so their text can't reach the data, database or app."""
    from rater.verify import EXCLUDED, manual_statuses
    return {d for d, v in manual_statuses().items() if v["status"] in EXCLUDED}


def _build_docs(posts: dict, comments: dict, thread_ctx: dict) -> list[dict]:
    titles = {pid: p.get("title", "") for pid, p in posts.items()}
    docs = []
    gone_ids = _reported_gone()
    for k in SKIPPED:
        SKIPPED[k] = 0
    for p in posts.values():
        body = p.get("selftext") or ""
        if (why := _gone(p.get("title"), p.get("author"))):
            SKIPPED[why] += 1
            continue
        if f"reddit:t3_{p['id']}" in gone_ids:
            SKIPPED["reported removed on Reddit"] += 1
            continue
        if _gone(body, None) or p.get("removed_by_category"):
            # removed by moderators / deleted by author when archived: only the title is left
            # and the Reddit link shows "removed". Not saved; its comments stay and get the
            # "post removed" marker (rater/verify.py archive_statuses).
            SKIPPED["removed post (title only left)"] += 1
            continue
        text = f"{p.get('title', '')}\n\n{body}".strip()
        docs.append({
            "doc_id": f"reddit:t3_{p['id']}", "source": "reddit", "kind": "post",
            "author": p.get("author", ""), "text": text, "context": f"r/{p.get('subreddit', '')}",
            "subreddit": p.get("subreddit", ""), "url": permalink(p.get("subreddit"), p["id"]),
            "created_at": _iso(p["created_utc"]), "score": int(p.get("score") or 0),
            "owner_restaurant_id": None, "context_restaurant_id": None,
        })
    for c in comments.values():
        if not c.get("body"):
            continue
        if (why := _gone(c.get("body"), c.get("author"))):
            SKIPPED[why] += 1
            continue
        if f"reddit:t1_{c['id']}" in gone_ids:
            SKIPPED["reported removed on Reddit"] += 1
            continue
        if int(float(c["created_utc"])) < SINCE_TS:
            continue
        post_id = (c.get("link_id") or "").removeprefix("t3_")
        docs.append({
            "doc_id": f"reddit:t1_{c['id']}", "source": "reddit", "kind": "comment",
            "author": c.get("author", ""), "text": c["body"],
            "context": titles.get(post_id, ""), "subreddit": c.get("subreddit", ""),
            "url": permalink(c.get("subreddit"), post_id, c["id"]),
            "created_at": _iso(c["created_utc"]), "score": int(c.get("score") or 0),
            "owner_restaurant_id": None, "context_restaurant_id": thread_ctx.get(post_id),
        })
    return docs


FRESH = False   # set by `collect(fresh=True)`: replace saved data instead of merging


def _save(posts: dict, comments: dict, thread_ctx: dict) -> list[dict]:
    """Merge this run's docs into data/raw/reddit.json (new version of a doc wins).

    Merging means nothing collected earlier is lost when searches change, and a run
    that only fetches new posts adds to the data instead of replacing it.
    """
    new = _build_docs(posts, comments, thread_ctx)
    old = [] if FRESH else (read_json(RAW / "reddit.json", []) or [])
    gone_ids = _reported_gone()
    merged = {d["doc_id"]: d for d in old
              if not _gone(d.get("text"), d.get("author")) and d["doc_id"] not in gone_ids}
    added = sum(1 for d in new if d["doc_id"] not in merged)
    merged.update({d["doc_id"]: d for d in new})
    docs = list(merged.values())
    write_json(RAW / "reddit.json", docs)
    n_posts = sum(d["kind"] == "post" for d in docs)
    log(f"[reddit] saved {len(docs)} docs ({n_posts} posts, {len(docs) - n_posts} comments); "
        f"{added} new this run; skipped as already deleted in the archive: {SKIPPED} "
        f"-> {RAW / 'reddit.json'}")
    return docs


def _last_complete() -> float | None:
    try:
        return float(json.loads(STATE_FILE.read_text(encoding="utf-8"))["last_complete_ts"])
    except (OSError, ValueError, KeyError):
        return None


def collect(only: str | None = None, quick: bool = False, fresh: bool = False,
            new_only: bool = False, after: str | None = None,
            budget_min: float | None = None) -> list[dict]:
    global MAX_PAGES, _on_wait, FRESH, _after_ts, _deadline
    FRESH = fresh
    run_started = time.time()
    budget = budget_min or TIME_BUDGET_MIN
    _deadline = run_started + budget * 60
    log(f"[reddit] time budget {budget:.0f} min: stops by "
        f"{time.strftime('%H:%M', time.localtime(_deadline))} at the latest, saving what it has")
    if after:                                   # explicit window start, e.g. to fill an archive gap
        _after_ts = max(SINCE_TS, int(datetime.fromisoformat(after).replace(tzinfo=timezone.utc).timestamp()))
        log(f"[reddit] fetching posts after {after}")
    if new_only:
        last = _last_complete()
        if last is None:
            log("[reddit] --new-only: no completed run recorded yet, fetching everything since SINCE")
        else:
            _after_ts = max(SINCE_TS, int(last - 86400))      # one day of overlap
            log(f"[reddit] --new-only: fetching posts after "
                f"{datetime.fromtimestamp(_after_ts).strftime('%Y-%m-%d %H:%M')}")
    if quick:
        MAX_PAGES = 1
    restaurants = [r for r in load_restaurants() if not only or r["id"] == only]
    subs = SUBREDDITS[:1] if quick else SUBREDDITS
    queries = _queries(restaurants, quick)
    log(f"[reddit] backend={_backend} (failover {'on' if FAILOVER else 'off'})  area={TARGET_AREA or '(city-wide)'}  "
          f"subreddits={subs}  queries={len(queries)}")
    posts, comments = {}, {}
    thread_ctx: dict[str, str | None] = {}
    _on_wait = lambda: _save(posts, comments, thread_ctx)   # save before any long wait
    stopped = None
    try:
        for sub in subs:
            for q in queries:
                ps = _with_failover(_search, "posts", sub, q)
                cs = _with_failover(_search, "comments", sub, q)
                for p in ps:
                    posts[p["id"]] = p
                for c in cs:
                    comments[c["id"]] = c
                log(f"[reddit] r/{sub} '{q}': {len(ps)} posts, {len(cs)} comments "
                      f"(total {len(posts)} posts / {len(comments)} comments)")
                done_searches = locals().get("done_searches", 0) + 1
                if done_searches % 10 == 0:
                    _save(posts, comments, thread_ctx)        # progress is never lost
    except RateLimited as e:
        stopped = f"searches ({e})"

    # Whole threads of the most-discussed posts: replies often name places without the area.
    matcher = Matcher(load_restaurants())
    thread_cap = 10 if quick else MAX_THREADS
    food_posts = [p for p in posts.values() if _is_food_thread(p, matcher)]
    log(f"[reddit] {len(food_posts)} of {len(posts)} posts are about food; "
          f"pulling the top {min(thread_cap, len(food_posts))} threads")
    top = sorted(food_posts, key=lambda p: -(int(p.get("num_comments") or 0) +
                                             int(p.get("score") or 0)))[:thread_cap]
    for i, p in enumerate(top if not stopped else [], 1):
        hits = matcher.match(p.get("title", ""))
        thread_ctx[p["id"]] = next(iter(hits)) if len(hits) == 1 else None
        try:
            got = _with_failover(_thread, p["id"])
        except RateLimited as e:
            stopped = f"thread {i}/{len(top)} ({e})"
            break
        for c in got:
            comments.setdefault(c["id"], c)
        log(f"[reddit] thread {i}/{len(top)} '{p.get('title', '')[:60]}': {len(got)} comments")
        if i % 10 == 0:
            _save(posts, comments, thread_ctx)
    for p in top:                                   # context for threads fetched in earlier runs
        if p["id"] not in thread_ctx:
            hits = matcher.match(p.get("title", ""))
            thread_ctx[p["id"]] = next(iter(hits)) if len(hits) == 1 else None

    docs = _save(posts, comments, thread_ctx)
    if stopped or FAILED_CALLS:
        log(f"[reddit] INCOMPLETE: {FAILED_CALLS} calls failed"
              + (f"; stopped early at {stopped}" if stopped else "")
              + ". The API is rate-limiting us. Re-run the same command later: everything "
                "fetched so far is cached, so only the missing parts are requested.")
    else:
        log("[reddit] COMPLETE: every search and thread was fetched.")
        if not quick and not only:      # next --new-only run starts from here
            STATE_FILE.parent.mkdir(parents=True, exist_ok=True)
            STATE_FILE.write_text(json.dumps({
                "last_complete_ts": run_started,
                "last_complete": datetime.fromtimestamp(run_started).isoformat(timespec="seconds")}),
                encoding="utf-8")
    return docs
