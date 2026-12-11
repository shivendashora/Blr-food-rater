"""Is each Reddit item behind a score still on Reddit? (status per doc)

The archives (PullPush, Arctic Shift) keep a copy from when an item was posted and never
learn about later deletions, so the current state has to come from Reddit itself.

Statuses
  live            checked: still on Reddit                                -> kept
  post_removed    the post was removed by moderators, this comment is
                  still visible under it                                  -> kept, marked
  unchecked       nobody has checked yet (default)                        -> kept, marked
  author_deleted  the author deleted it                                   -> excluded
  mod_removed     removed by moderators / Reddit                          -> excluded
  removed         reported gone, kind unknown                             -> excluded

Sources, later ones win:
  1. data/cache/reddit_status.json   written by `python -m rater.cli verify`:
     YouTube comments are checked automatically (free YouTube Data API);
     Reddit has no free automatic route, so Reddit items stay 'unchecked'
     (the optional Reddit-API code below only runs if someone adds keys; this project doesn't)
  2. data/manual/removed_on_reddit.txt   one Reddit link per line, optional "| status"
"""
from __future__ import annotations

import json
import os
import re
import time
from datetime import datetime, timezone

import requests

from rater.config import CACHE, MANUAL, read_json, write_json

STATUS_FILE = CACHE / "reddit_status.json"
MANUAL_FILE = MANUAL / "removed_on_reddit.txt"
EXCLUDED = {"author_deleted": "deleted by its author on Reddit",
            "mod_removed": "removed by Reddit moderators",
            "removed": "removed on Reddit (reported)"}
KEPT = {"live", "post_removed", "unchecked"}
ALL = set(EXCLUDED) | KEPT
STALE_DAYS = 7


def doc_id_from_link(link: str) -> str | None:
    """Any Reddit link form -> our doc_id (reddit:t1_<comment> or reddit:t3_<post>)."""
    c = re.search(r"/comment/([a-z0-9]+)|/comments/[a-z0-9]+/(?:_|[^/]+)/([a-z0-9]{5,})/?$", link)
    if c:
        return f"reddit:t1_{c.group(1) or c.group(2)}"
    p = re.search(r"/comments/([a-z0-9]+)", link)
    return f"reddit:t3_{p.group(1)}" if p else None


def manual_statuses() -> dict[str, dict]:
    out = {}
    if not MANUAL_FILE.exists():
        return out
    for line in MANUAL_FILE.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        link, _, tag = (x.strip() for x in line.partition("|"))
        status = tag.lower().replace(" ", "_") if tag else "removed"
        if status not in ALL:
            print(f"[verify] unknown status '{tag}' in {MANUAL_FILE.name}; using 'removed'")
            status = "removed"
        did = doc_id_from_link(link)
        if did:
            out[did] = {"status": status, "checked_at": None, "method": "reported"}
    return out


def archive_statuses(docs: list[dict] | None = None) -> dict[str, dict]:
    """What the archive itself recorded when it saved a post: body "[removed]" (removed by
    moderators) or "[deleted]" (deleted by its author). Free and automatic: read from the
    cached API replies, no requests. Comments under such a post are still visible on
    Reddit, so they get "post_removed" (kept, marked)."""
    removed_posts: dict[str, str] = {}
    for f in (CACHE / "http").glob("*.json"):
        try:
            data = json.loads(f.read_text(encoding="utf-8")).get("data")
        except (OSError, ValueError, AttributeError):
            continue
        for x in data if isinstance(data, list) else []:
            if not isinstance(x, dict) or "title" not in x or "id" not in x:
                continue                                   # comments / other replies
            body = (x.get("selftext") or "").strip().lower()
            cat = x.get("removed_by_category")
            if body == "[deleted]" or cat == "deleted":
                removed_posts[x["id"]] = "author_deleted"
            elif body == "[removed]" or cat in ("moderator", "automod_filtered", "reddit",
                                                "anti_evil_ops", "content_takedown"):
                removed_posts[x["id"]] = "mod_removed"
    out = {pid_status_doc: {"status": st, "checked_at": None, "method": "archive"}
           for pid, st in removed_posts.items() for pid_status_doc in [f"reddit:t3_{pid}"]}
    for d in docs or []:
        if d.get("kind") == "comment" and d.get("source") == "reddit":
            m = re.search(r"/comments/([a-z0-9]+)/", d.get("url") or "")
            if m and m.group(1) in removed_posts:
                out[d["doc_id"]] = {"status": "post_removed", "checked_at": None, "method": "archive"}
    return out


def statuses(docs: list[dict] | None = None) -> dict[str, dict]:
    """doc_id -> {"status", "checked_at", "method"}; missing = unchecked.
    Priority (later wins): what the archive recorded < verify results < manual list."""
    return {**archive_statuses(docs), **(read_json(STATUS_FILE, {}) or {}), **manual_statuses()}


# ---------------------------------------------------------------- Reddit official API
def _token() -> str | None:
    cid, secret = os.getenv("REDDIT_CLIENT_ID"), os.getenv("REDDIT_CLIENT_SECRET")
    if not (cid and secret):
        return None
    r = requests.post("https://www.reddit.com/api/v1/access_token",
                      auth=(cid, secret), data={"grant_type": "client_credentials"},
                      headers={"User-Agent": _ua()}, timeout=30)
    r.raise_for_status()
    return r.json()["access_token"]


def _ua() -> str:
    return os.getenv("REDDIT_USER_AGENT", "windows:hsr-food-rater:0.1 (personal research)")


def _info(token: str, fullnames: list[str]) -> dict[str, dict]:
    out = {}
    for i in range(0, len(fullnames), 100):
        r = requests.get("https://oauth.reddit.com/api/info",
                         params={"id": ",".join(fullnames[i:i + 100]), "raw_json": 1},
                         headers={"Authorization": f"bearer {token}", "User-Agent": _ua()},
                         timeout=30)
        r.raise_for_status()
        for child in r.json()["data"]["children"]:
            out[child["data"]["name"]] = child["data"]
        time.sleep(1)
    return out


def _classify(item: dict | None, parent: dict | None) -> str:
    if item is None:
        return "removed"
    body = (item.get("body") if "body" in item else item.get("selftext")) or ""
    if item.get("author") == "[deleted]" and body.strip() == "[deleted]":
        return "author_deleted"
    if body.strip() == "[removed]" or item.get("removed_by_category"):
        return "mod_removed" if item.get("removed_by_category") != "deleted" else "author_deleted"
    if parent is not None and ((parent.get("selftext") or "").strip() == "[removed]"
                               or parent.get("removed_by_category") in ("moderator", "automod_filtered",
                                                                        "reddit", "anti_evil_ops")):
        return "post_removed"
    return "live"


def _verify_youtube(ids: list[str], saved: dict, now: datetime) -> dict:
    """YouTube's free Data API leaves deleted comments out of comments.list: 1 unit / 50 ids."""
    key = os.getenv("YOUTUBE_API_KEY")
    if not key or not ids:
        return {}
    counts = {}
    for i in range(0, len(ids), 50):
        chunk = ids[i:i + 50]
        r = requests.get("https://www.googleapis.com/youtube/v3/comments", timeout=30,
                         # (maxResults is not allowed together with id: that caused HTTP 400)
                         params={"part": "id", "id": ",".join(d.split(":", 1)[1] for d in chunk),
                                 "key": key})
        if not r.ok:
            print(f"[verify] YouTube check failed: HTTP {r.status_code}")
            break
        alive = {f"youtube:{it['id']}" for it in r.json().get("items", [])}
        for d in chunk:
            st = "live" if d in alive else "author_deleted"
            saved[d] = {"status": st, "checked_at": now.isoformat(timespec="seconds"),
                        "method": "youtube_api"}
            counts[st] = counts.get(st, 0) + 1
    return counts


def verify(doc_ids: list[str], force: bool = False) -> dict:
    """Check `doc_ids` (only unchecked / stale ones unless force).

    YouTube comments: checked automatically with the free YouTube Data API.
    Reddit: no free automatic route (Reddit blocks keyless programs), so Reddit items stay
    'unchecked' unless reported in removed_on_reddit.txt.
    """
    saved = read_json(STATUS_FILE, {}) or {}
    now = datetime.now(timezone.utc)
    todo = [d for d in doc_ids if force or d not in saved or
            (now - datetime.fromisoformat(saved[d]["checked_at"])).days >= STALE_DAYS]
    yt = [d for d in todo if d.startswith("youtube:")]
    if yt:
        yc = _verify_youtube(yt, saved, now)
        write_json(STATUS_FILE, saved)
        print(f"[verify] YouTube: checked {len(yt)} comments: {yc}")
    todo = [d for d in todo if d.startswith("reddit:")]
    token = _token()
    if token is None:
        print(f"[verify] Reddit: {len(todo)} evidence items stay 'not yet checked' (no free "
              f"automatic check exists); links in {MANUAL_FILE.name} are honoured.")
        return {"checked": 0, "unchecked": len(todo)}
    names = [d.split(":", 1)[1] for d in todo]
    items = _info(token, names)
    parents = _info(token, sorted({i["link_id"] for i in items.values() if i.get("link_id")}))
    counts = {}
    for d, n in zip(todo, names):
        it = items.get(n)
        st = _classify(it, parents.get(it.get("link_id")) if it else None)
        saved[d] = {"status": st, "checked_at": now.isoformat(timespec="seconds"), "method": "reddit_api"}
        counts[st] = counts.get(st, 0) + 1
    write_json(STATUS_FILE, saved)
    print(f"[verify] checked {len(todo)} items on Reddit: {counts}")
    return {"checked": len(todo), **counts}
