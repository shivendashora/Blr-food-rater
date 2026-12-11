"""Instagram via the official Graph API only. No scraping, no manual copying.

Business Discovery (official Graph API, free, no App Review in development mode)
   Reads the latest public posts (caption, likes, comment count, permalink) of any
   Instagram *professional* account by username. We point it at:
     a) Bangalore food bloggers / creators listed in config/instagram_accounts.yaml
        -> their captions are real (if often sponsored) opinions about restaurants
     b) restaurants' own accounts (the `instagram:` field in restaurants.yaml)
        -> tagged owner_restaurant_id, always treated as promotional, never scored
   Setup (about 20 minutes, all free):
     * Switch an Instagram account you own to a Creator/Business account.
     * Link it to a Facebook Page.
     * developers.facebook.com -> create an app (Business type) -> add the Instagram
       product (Instagram API with Facebook Login). Leave it in Development mode;
       as an app admin you can use instagram_basic + pages_read_engagement
       without App Review.
     * Graph API Explorer -> generate a user token with those permissions,
       exchange it for a long-lived token, and read your IG user id from
       /me/accounts?fields=instagram_business_account
     * Put IG_USER_ID and IG_ACCESS_TOKEN in .env
   Limits: comment *text* is not available this way (only counts), and Hashtag
   Search needs App Review, so it is not used. YouTube comments (youtube.py)
   replace Instagram comments as the commenter signal.

Run:  python -m rater.cli collect-instagram
"""
from __future__ import annotations

import os

import yaml

from rater.collect.http import get_json
from rater.config import RAW, ROOT, load_restaurants, write_json

GRAPH_VERSION = os.getenv("GRAPH_VERSION", "v27.0")
MEDIA_PER_ACCOUNT = int(os.getenv("IG_MEDIA_PER_ACCOUNT", "50"))


def _accounts() -> list[tuple[str, str | None]]:
    """(username, owner_restaurant_id or None)."""
    out = []
    cfg = ROOT / "config" / "instagram_accounts.yaml"
    if cfg.exists():
        for u in (yaml.safe_load(cfg.read_text(encoding="utf-8")) or {}).get("creators", []) or []:
            out.append((str(u).lstrip("@"), None))
    for r in load_restaurants():
        if r.get("instagram"):
            out.append((r["instagram"].lstrip("@"), r["id"]))
    return out


def collect_business_discovery() -> list[dict]:
    user_id, token = os.getenv("IG_USER_ID"), os.getenv("IG_ACCESS_TOKEN")
    if not (user_id and token):
        print("[instagram] IG_USER_ID / IG_ACCESS_TOKEN not set: skipping Business Discovery")
        return []
    docs = []
    for username, owner in _accounts():
        fields = (f"business_discovery.username({username})"
                  f"{{username,media.limit({MEDIA_PER_ACCOUNT})"
                  "{id,caption,like_count,comments_count,timestamp,permalink}}")
        try:
            data = get_json(f"https://graph.facebook.com/{GRAPH_VERSION}/{user_id}",
                            params={"fields": fields, "access_token": token}, min_interval=1.5)
        except Exception as e:  # private / personal / age-gated accounts fail here
            print(f"[instagram] @{username}: {e}")
            continue
        media = ((data.get("business_discovery") or {}).get("media") or {}).get("data", [])
        print(f"[instagram] @{username}: {len(media)} posts")
        for m in media:
            if not m.get("caption"):
                continue
            docs.append({
                "doc_id": f"instagram:{m['id']}", "source": "instagram", "kind": "caption",
                "author": username, "text": m["caption"], "context": "",
                "url": m.get("permalink", ""), "created_at": m.get("timestamp", ""),
                "score": int(m.get("like_count") or 0), "owner_restaurant_id": owner,
            })
    return docs


def collect() -> list[dict]:
    docs = collect_business_discovery()
    write_json(RAW / "instagram.json", docs)
    print(f"[instagram] saved {len(docs)} docs")
    return docs
