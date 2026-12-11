"""YouTube comments on Bangalore food-review videos via the YouTube Data API v3.

Why YouTube: Instagram's official API returns no comment text for media you don't
own, so comments under review videos are our "ordinary commenter" signal. They
are heavily code-mixed (Kannada / Hindi / English), which is exactly what the
annotation step has to handle.

Quota (free API key, 10,000 units/day):
  * search.list        one call per restaurant (separate bucket of ~100/day)
  * commentThreads.list 1 unit per page of up to 100 comments
A full run is ~23 searches + at most 23 x 3 videos x 3 pages = ~230 units.
Every response is cached on disk (http.py), so re-runs cost nothing.

Video selection: a search hit is kept only if its title or description names the
restaurant (the same Matcher used on texts), which drops "top 10 street food"
style results. When the title names exactly one restaurant, every comment gets
context_restaurant_id, so "the ghee roast was too oily" under a "Meghana Foods
review" counts even though it doesn't repeat the name (match.py, match_type
"context"; the LLM still confirms about_restaurant).

Env: YOUTUBE_API_KEY.   Run:  python -m rater.cli collect-youtube
"""
from __future__ import annotations

import html
import json
import os
import time

import requests
from collections import Counter

from rater.collect.http import get_json
from rater.config import PROCESSED, RAW, SINCE, load_restaurants, read_json, write_json
from rater.match import Matcher

BASE = "https://www.googleapis.com/youtube/v3"
VIDEOS_PER_SEARCH = int(os.getenv("YT_SEARCH_RESULTS", "5"))
VIDEOS_PER_RESTAURANT = int(os.getenv("YT_VIDEOS_PER_RESTAURANT", "3"))
PAGES_PER_VIDEO = int(os.getenv("YT_COMMENT_PAGES", "3"))


MAX_SEARCHES = int(os.getenv("YT_MAX_SEARCHES", "90"))      # search.list = 100 units; 10,000/day
AREA_QUERIES = [q.strip() for q in os.getenv(
    "YT_AREA_QUERIES", "HSR Layout food review,HSR Layout best restaurants,HSR Layout cafe review,"
    "best dosa HSR Layout,best biryani HSR Layout,HSR Layout food walk").split(",") if q.strip()]


class QuotaExceeded(Exception):
    pass


class NetworkError(RuntimeError):
    """Still failing after retries (connection reset, timeouts, 5xx)."""


def _get(path: str, params: dict) -> dict:
    """GET with retries on network errors: 5, 15, 45 s. Raises NetworkError after that."""
    for attempt, pause in enumerate((5, 15, 45, None), 1):
        try:
            data = get_json(f"{BASE}/{path}", params=params, min_interval=0.5, timeout=60)
            break
        except (requests.RequestException, RuntimeError) as e:
            msg = f"{type(e).__name__}: {str(e)[:90]}"
            if pause is None:
                raise NetworkError(msg)
            print(f"{time.strftime('%H:%M:%S')}      ... network error ({msg}); retry {attempt}/3 in {pause}s",
                  flush=True)
            time.sleep(pause)
    err = data.get("error") if isinstance(data, dict) else None
    if err:
        reason = json.dumps(err)[:200]
        if "quota" in reason.lower():
            raise QuotaExceeded(reason)
        raise RuntimeError(reason)
    return data


def _search(key: str, q: str) -> list[dict]:
    return _get("search", {"part": "snippet", "type": "video", "regionCode": "IN",
                           "q": q, "maxResults": VIDEOS_PER_SEARCH,
                           "publishedAfter": f"{SINCE}T00:00:00Z", "key": key}).get("items") or []


def _comments(key: str, video_id: str) -> list[dict]:
    out, token = [], None
    for _ in range(PAGES_PER_VIDEO):
        params = {"part": "snippet", "videoId": video_id, "maxResults": 100,
                  "order": "relevance", "textFormat": "plainText", "key": key}
        if token:
            params["pageToken"] = token
        try:
            data = _get("commentThreads", params)
        except RuntimeError as e:                    # comments disabled on this video
            print(f"[youtube]   {video_id}: comments unavailable ({str(e)[:80]})")
            break
        out += data.get("items") or []
        token = data.get("nextPageToken")
        if not token:
            break
    return out


def _targets(restaurants: list[dict]) -> list[dict]:
    """Restaurants Reddit already mentions, those with the least taste evidence first."""
    ms = read_json(PROCESSED / "mentions.json", []) or []
    by_id = {r["id"]: r for r in restaurants}
    mentioned, taste = Counter(), Counter()
    for m in ms:
        if m["restaurant_id"] not in by_id:
            continue
        mentioned[m["restaurant_id"]] += 1
        a = m.get("annotation") or {}
        if not m.get("excluded_reason") and a.get("taste") is not None:
            taste[m["restaurant_id"]] += 1
    order = sorted(mentioned, key=lambda rid: (taste[rid] >= 3, -mentioned[rid]))
    return [by_id[rid] for rid in order]


def collect(budget_min: float | None = None) -> list[dict]:
    budget = budget_min or float(os.getenv("YT_TIME_BUDGET_MIN", "45"))
    deadline = time.time() + budget * 60
    key = os.getenv("YOUTUBE_API_KEY")
    if not key:
        print("[youtube] YOUTUBE_API_KEY not set: skipping")
        return []
    restaurants = load_restaurants()
    matcher = Matcher(restaurants)
    targets = _targets(restaurants)
    print(f"[youtube] {len(targets)} restaurants mentioned on Reddit; searching up to "
          f"{MAX_SEARCHES - len(AREA_QUERIES)} of them (least taste evidence first) "
          f"+ {len(AREA_QUERIES)} area-wide searches")
    old = {d["doc_id"]: d for d in (read_json(RAW / "youtube.json", []) or [])}
    docs, seen_videos, searches = dict(old), set(), 0
    jobs = [(q, None) for q in AREA_QUERIES] + \
           [(f"{r['name']} HSR Layout", r) for r in targets]
    try:
        for q, r in jobs:
            if time.time() > deadline:
                print(f"[youtube] time budget of {budget:.0f} min used up; saving what we have")
                break
            if searches >= MAX_SEARCHES:
                print(f"[youtube] reached {MAX_SEARCHES} searches (daily quota guard); "
                      f"run again tomorrow for the rest")
                break
            print(f"[youtube] search {searches + 1}/{min(MAX_SEARCHES, len(jobs))}: '{q}'", flush=True)
            try:
                hits = _search(key, q)
            except NetworkError as e:
                print(f"[youtube]   skipped search '{q}' after retries ({e})")
                searches += 1
                continue
            searches += 1
            if searches % 10 == 0:
                write_json(RAW / "youtube.json", list(docs.values()))   # progress is never lost
            kept = 0
            for v in hits:
                vid = (v.get("id") or {}).get("videoId")
                sn = v.get("snippet") or {}
                title = html.unescape(sn.get("title", ""))
                if not vid or vid in seen_videos:
                    continue
                in_title = matcher.match(title)
                in_desc = matcher.match(html.unescape(sn.get("description", "")))
                if r is not None and r["id"] not in in_title and r["id"] not in in_desc:
                    continue                       # not about this restaurant (or another branch)
                if r is None and not (in_title or in_desc) and "hsr" not in title.lower():
                    continue                       # area search: must be about HSR
                seen_videos.add(vid)
                # attribute un-named comments only when the title is about ONE restaurant
                ctx_rid = next(iter(in_title)) if len(in_title) == 1 else None
                threads = _comments(key, vid)
                for t in threads:
                    top = (t.get("snippet") or {}).get("topLevelComment") or {}
                    c = top.get("snippet") or {}
                    text = (c.get("textOriginal") or c.get("textDisplay") or "").strip()
                    when = c.get("publishedAt", "")
                    if not text or (when and when[:10] < SINCE):
                        continue
                    docs[f"youtube:{top['id']}"] = {
                        "doc_id": f"youtube:{top['id']}", "source": "youtube", "kind": "comment",
                        "author": c.get("authorDisplayName", ""), "text": text, "context": title,
                        "url": f"https://www.youtube.com/watch?v={vid}&lc={top['id']}",
                        "created_at": when, "score": int(c.get("likeCount") or 0),
                        "owner_restaurant_id": None, "context_restaurant_id": ctx_rid,
                    }
                print(f"[youtube] '{q}': '{title[:60]}' -> {len(threads)} comments")
                kept += 1
                if kept >= VIDEOS_PER_RESTAURANT:
                    break
    except Exception as e:                       # safety net: never lose what was collected
        if not isinstance(e, QuotaExceeded):
            print(f"[youtube] stopped early on an unexpected error ({type(e).__name__}: {str(e)[:120]}); "
                  f"saving what we have")
        else:
            print(f"[youtube] daily quota used up; saving what we have; run again tomorrow")
    out = list(docs.values())
    write_json(RAW / "youtube.json", out)
    print(f"[youtube] {searches} searches; saved {len(out)} comments "
          f"({len(out) - len(old)} new) from {len(seen_videos)} videos")
    return out
