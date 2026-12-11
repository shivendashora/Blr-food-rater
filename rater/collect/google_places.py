"""Google Places API (New): star rating + rating count for each restaurant.

Used ONLY as an independent yardstick to check our scores (rank correlation in
rater/evaluate.py). It is deliberately kept out of the scoring so the check is not
circular. One Text Search call per restaurant (about 25 a month) sits well inside
the monthly free allowance, but Google Cloud needs a billing account with a card
on file. Skip this collector if you do not want that; evaluation then just reports
the hand-label metrics.

Google's terms limit caching Places content, so the output file is git-ignored
and only place_id is meant to be kept long term.

Run:  python -m rater.cli collect-google
"""
from __future__ import annotations

import os

from rater.collect.http import get_json
from rater.config import RAW, load_restaurants, write_json

URL = "https://places.googleapis.com/v1/places:searchText"
FIELD_MASK = ("places.id,places.displayName,places.formattedAddress,"
              "places.rating,places.userRatingCount,places.googleMapsUri")


def collect() -> dict:
    key = os.getenv("GOOGLE_MAPS_API_KEY")
    if not key:
        print("[google] GOOGLE_MAPS_API_KEY not set: skipping (validation will be partial)")
        return {}
    out = {}
    for r in load_restaurants():
        data = get_json(URL, method="POST", body={"textQuery": r["google_query"],
                                                  "maxResultCount": 1},
                        headers={"X-Goog-Api-Key": key, "X-Goog-FieldMask": FIELD_MASK},
                        min_interval=0.2)
        places = data.get("places") or []
        if not places:
            print(f"[google] no match for {r['name']}")
            continue
        p = places[0]
        out[r["id"]] = {"place_id": p.get("id"), "name": (p.get("displayName") or {}).get("text"),
                        "address": p.get("formattedAddress"), "rating": p.get("rating"),
                        "rating_count": p.get("userRatingCount"), "url": p.get("googleMapsUri")}
        print(f"[google] {r['name']} -> {out[r['id']]['name']} ({p.get('rating')})")
    write_json(RAW / "google_places.json", out)
    return out
