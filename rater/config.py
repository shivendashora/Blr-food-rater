"""Paths, settings and small IO helpers shared by every stage."""
from __future__ import annotations

import json
import os
from pathlib import Path

import yaml

try:
    from dotenv import load_dotenv

    load_dotenv()
except ImportError:  # dotenv is optional
    pass

ROOT = Path(__file__).resolve().parent.parent
DATA = Path(os.getenv("RATER_DATA_DIR", ROOT / "data"))
RAW = DATA / "raw"
PROCESSED = DATA / "processed"
CACHE = DATA / "cache"
MANUAL = DATA / "manual"
EVAL = DATA / "eval"

# --- Target area -------------------------------------------------------------
# Restaurants are discovered automatically from OpenStreetMap around this area
# (python -m rater.cli collect-places). Leave TARGET_AREA empty to use the
# hand-written city-wide list in config/restaurants.yaml instead.
TARGET_AREA = os.getenv("TARGET_AREA", "HSR Layout").strip()
AREA_CITY = os.getenv("AREA_CITY", "Bengaluru").strip()
AREA_RADIUS_M = int(os.getenv("AREA_RADIUS_M", "2000"))
# Words people use for the area on Reddit; every Reddit search includes one of them.
AREA_TERMS = [t.strip() for t in os.getenv("AREA_TERMS", "hsr").split(",") if t.strip()]
INCLUDE_CHAINS = os.getenv("INCLUDE_CHAINS", "false").lower() == "true"


def area_slug() -> str:
    return "".join(c if c.isalnum() else "_" for c in TARGET_AREA.lower()).strip("_")


AREA_RESTAURANTS_FILE = ROOT / "config" / "areas" / f"{area_slug()}.yaml" if TARGET_AREA else None
CITY_RESTAURANTS_FILE = ROOT / "config" / "restaurants.yaml"
RESTAURANTS_FILE = Path(os.getenv("RESTAURANTS_FILE") or (
    AREA_RESTAURANTS_FILE if AREA_RESTAURANTS_FILE else CITY_RESTAURANTS_FILE))

# --- Reddit ------------------------------------------------------------------
# pullpush (api.pullpush.io) or arcticshift (arctic-shift.photon-reddit.com). Both free, keyless.
REDDIT_BACKEND = os.getenv("REDDIT_BACKEND", "pullpush").lower()
# Food words combined with each area term ("hsr biryani"); the API has no OR operator.
# "eat", "brunch" and "places" were dropped: they brought 30% of search results but
# only 6% of restaurant mentions (measured 10 Dec 2026). Docs they already found are
# kept, because each run merges into the saved data.
REDDIT_FOOD_WORDS = [w.strip() for w in os.getenv(
    "REDDIT_FOOD_WORDS",
    "food,restaurant,restaurants,biryani,cafe,dinner,lunch,breakfast,dosa").split(",")
    if w.strip()]

# Subreddits searched for every restaurant.
SUBREDDITS = [s.strip() for s in os.getenv(
    "SUBREDDITS", "bangalore,BangaloreFood,bengaluru").split(",") if s.strip()]

# Only keep mentions newer than this (ISO date). Old reviews describe an old kitchen.
SINCE = os.getenv("SINCE", "2023-01-01")

DIMENSIONS = ["taste", "value", "quality", "service", "ambience"]

# Bayesian prior strength: how many "average" mentions each restaurant starts with.
PRIOR_K = float(os.getenv("PRIOR_K", "5"))
MIN_MENTIONS_PER_DIMENSION = int(os.getenv("MIN_MENTIONS", "3"))
RECENCY_HALF_LIFE_DAYS = float(os.getenv("HALF_LIFE_DAYS", "540"))


def load_restaurants() -> list[dict]:
    if not RESTAURANTS_FILE.exists():
        raise SystemExit(f"No restaurant list at {RESTAURANTS_FILE}. "
                         "Run `python -m rater.cli collect-places` first.")
    with open(RESTAURANTS_FILE, encoding="utf-8") as f:
        items = yaml.safe_load(f) or []
    for r in items:
        r.setdefault("aliases", [])
        r.setdefault("ambiguous", [])
        r.setdefault("instagram", "")
        r.setdefault("google_query", r["name"] + " Bangalore")
    return items


def read_json(path: Path, default=None):
    if not path.exists():
        return default
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def write_json(path: Path, obj) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False, indent=1, default=str)
    tmp.replace(path)
