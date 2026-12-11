"""Restaurant list for TARGET_AREA from OpenStreetMap (free, no key, no scraping).

1. Nominatim geocodes "<TARGET_AREA>, <AREA_CITY>" to a centre point.
2. Overpass returns every named restaurant / cafe / fast-food / bar / pub /
   ice-cream place within AREA_RADIUS_M of that point.
3. Chains are dropped unless INCLUDE_CHAINS=true: anything OSM tags with a brand,
   or a name that appears more than once in the area (Domino's, Chai Point...).
   Reviews of a chain rarely say which outlet, so they can't be pinned to the area.
4. Aliases are generated from the name: the full name, plus the name without
   generic words only if that is still several words ("Annapurna Andhra Veg" ->
   "annapurna andhra"; "Garden House Cafe" -> NOT "garden"). Names that are a
   single word ("napoli", "beanlore") go under `ambiguous`, so the LLM must
   confirm that a match really means the restaurant.

Output: config/areas/<area>.yaml (same format as config/restaurants.yaml).
Run:  python -m rater.cli collect-places
Usage policies: Nominatim max 1 request/second with an identifying User-Agent;
Overpass is a shared public server, so results are cached on disk (http.py).
"""
from __future__ import annotations

import re
from collections import Counter

import yaml

from rater.collect.http import get_json
from rater.config import (AREA_CITY, AREA_RADIUS_M, AREA_RESTAURANTS_FILE, INCLUDE_CHAINS,
                          TARGET_AREA)
from rater.match import COMMON_NAME_WORDS, normalise

from rapidfuzz import fuzz

NOMINATIM = "https://nominatim.openstreetmap.org/search"
OVERPASS = "https://overpass-api.de/api/interpreter"
AMENITIES = "restaurant|cafe|fast_food|bar|pub|ice_cream"
GENERIC = {"restaurant", "restaurants", "bar", "and", "the", "cafe", "café", "kitchen", "hotel",
           "family", "veg", "pure", "food", "foods", "lounge", "pub", "bistro", "eatery", "dhaba",
           "mess", "point", "corner", "house", "center", "centre", "bakery", "sweets", "hsr",
           "layout", "bangalore", "bengaluru", "new", "sri", "shri", "s"}
# National / big regional chains: reviews rarely say which outlet. Matched as a
# prefix of the normalised name ("blue tokai" also drops "Blue Tokai Coffee Roasters").
KNOWN_CHAINS = {"dominos", "kfc", "mcdonalds", "subway", "pizza hut", "burger king",
                "starbucks", "cafe coffee day", "chai point", "baskin robbins", "papa johns",
                "krispy kreme", "taco bell", "wow momo", "behrouz biryani", "faasos",
                "third wave coffee", "blue tokai", "theobroma", "polar bear", "kailash parbat",
                "cream stone", "cream and stone", "chaayos", "california burrito", "haldirams",
                "bikanervala", "mainland china", "biryani blues", "burger singh", "la pinoz",
                "keventers", "natural ice cream", "naturals ice cream", "a2b",
                "adyar ananda bhavan", "sangeetha", "barbeque nation", "absolute barbecues",
                "truffles", "meghana foods", "empire", "chai kings", "irani chai",
                "goli vada pav", "wow china", "lassi shop", "hatti kaapi", "brewklyn",
                "belgian waffle", "the belgian waffle", "go native", "smoor", "corner house",
                "rameshwaram cafe", "the rameshwaram cafe", "idc kitchen", "tea villa", "mtr"}


def geocode() -> tuple[float, float, str]:
    data = get_json(NOMINATIM, params={"q": f"{TARGET_AREA}, {AREA_CITY}", "format": "json",
                                       "limit": 1}, min_interval=1.1, timeout=60)
    if not data:
        raise SystemExit(f"Nominatim could not find '{TARGET_AREA}, {AREA_CITY}'.")
    hit = data[0]
    return float(hit["lat"]), float(hit["lon"]), hit["display_name"]


def _slug(name: str) -> str:
    return re.sub(r"_+", "_", re.sub(r"[^a-z0-9]", "_", normalise(name))).strip("_")


def _aliases(name: str) -> tuple[list[str], list[str]]:
    full = normalise(name.replace("&", " and "))
    core = " ".join(w for w in full.split() if w not in GENERIC)
    aliases, ambiguous = [], []
    if len(full.split()) > 1 and all(w in COMMON_NAME_WORDS for w in full.split()):
        # Only dish / generic words ("Donne Biryani", "Tea House"): many places and
        # ordinary sentences share it, so the LLM must confirm.
        ambiguous.append(full)
    elif len(full.split()) > 1:
        aliases.append(full)
        # A shortened alias only if it is still several words: stripping "House Cafe"
        # from "Garden House Cafe" leaves "garden", which matches ordinary sentences.
        if core != full and len(core.split()) > 1 and len(core) >= 4 and                 not all(w in COMMON_NAME_WORDS for w in core.split()):
            aliases.append(core)
    else:
        # The whole name is one word ("Beanlore", "Napoli", "Shift"): keep it, but as
        # ambiguous so the LLM must confirm the text means the restaurant.
        ambiguous.append(full)
    return aliases, ambiguous


def _brand_key(name: str) -> str:
    """Name without generic / area words and with one biryani spelling, for merging."""
    words = normalise(name.replace("&", " and ")).replace("biriyani", "biryani").split()
    key = [w for w in words if w not in GENERIC and w not in COMMON_NAME_WORDS]
    return " ".join(key) or " ".join(words)


# Words that only describe an outlet, so "Babai Tiffins HSR High Street" is still Babai Tiffins.
OUTLET_WORDS = {"high", "street", "main", "road", "sector", "branch", "outlet", "takeaway",
                "express", "rest", "o", "bar", "and", "restaurant", "1", "2", "3", "4", "5", "6", "7"}


def _same_place(a: str, b: str) -> bool:
    """Two OSM entries for one restaurant: "Mani's Dum Biryani" / "Mani's Dum Biriyani",
    "Babai Tiffins" / "Babai Tiffins HSR High Street", "Arogya Aahara" / "Arogya Ahaara Takeaway".
    Not: "Juicy Fresh" / "HSR Juicy Cafe", "Raghavendra Tiffins" / "Raghavendra Home Made Snacks"."""
    if not a or not b or min(len(a), len(b)) < 5:
        return False          # "star" (North Star / Star Biryani) is too short to prove anything
    if a == b:
        return True
    short, long_ = sorted((a, b), key=len)
    if long_.startswith(short + " ") and             all(w in OUTLET_WORDS for w in long_[len(short):].split()):
        return True
    # Spelling variants only for longer names: "aroma" vs "aromas" are different places.
    return len(a.split()) == len(b.split()) and len(short) >= 8 and fuzz.ratio(a, b) >= 90


LEADING_FILLER = {"the", "sri", "shri", "shree", "new", "hsr", "hotel", "cafe"}


def _same_first_word(a: str, b: str) -> bool:
    """Duplicates start with the same real word: "Arogya Aahara" / "Arogya Ahaara Takeaway",
    "Sri Muthanahalli" / "Shree Muthahalli". Not "Lassi Treat" / "Ice Treat Cafe"."""
    def first(n):
        words = [w for w in normalise(n).split() if w not in LEADING_FILLER]
        return words[0] if words else ""
    fa, fb = first(a), first(b)
    return bool(fa) and fuzz.ratio(fa, fb) >= 80


def _is_chain(tags: dict, key: str, count: int) -> bool:
    if tags.get("brand") or tags.get("brand:wikidata") or count > 1:
        return True
    return any(key == c or key.startswith(c + " ") for c in KNOWN_CHAINS)


def collect() -> list[dict]:
    if not TARGET_AREA:
        raise SystemExit("TARGET_AREA is empty: nothing to discover (city-wide list is used).")
    lat, lon, label = geocode()
    print(f"[places] {TARGET_AREA} -> {lat:.5f}, {lon:.5f}  ({label[:80]})")
    query = (f'[out:json][timeout:180];nwr(around:{AREA_RADIUS_M},{lat},{lon})'
             f'["amenity"~"^({AMENITIES})$"]["name"];out center tags;')
    data = get_json(OVERPASS, params={"data": query}, min_interval=2, timeout=300)
    elements = data.get("elements") or []
    print(f"[places] OpenStreetMap: {len(elements)} named food places within {AREA_RADIUS_M} m")

    name_count = Counter(normalise(e["tags"]["name"]) for e in elements)
    restaurants, dropped = [], Counter()
    for e in sorted(elements, key=lambda e: len(e["tags"]["name"])):   # shortest name wins a merge
        t = e["tags"]
        name, key = t["name"].strip(), normalise(t["name"])
        if _is_chain(t, key, name_count[key]) and not INCLUDE_CHAINS:
            dropped["chain"] += 1
            continue
        brand = _brand_key(name)
        twin = next((r for r in restaurants if _same_place(r["_brand"], brand)
                     and _same_first_word(r["name"], name)), None)
        aliases, ambiguous = _aliases(name)
        if twin is not None:            # second OSM entry / outlet of the same place: merge
            dropped["merged duplicate"] += 1
            twin["aliases"] = list(dict.fromkeys(twin["aliases"] + aliases))
            twin["ambiguous"] = [a for a in dict.fromkeys(twin["ambiguous"] + ambiguous)
                                 if a not in twin["aliases"]]
            twin["also_listed_as"].append(name)
            continue
        c = e.get("center") or e
        rid = _slug(name) or f"osm_{e['id']}"
        if any(r["id"] == rid for r in restaurants):
            rid = f"{rid}_{e['id']}"
        restaurants.append({
            "id": rid, "name": name, "aliases": aliases, "ambiguous": ambiguous,
            "amenity": t.get("amenity"), "cuisine": t.get("cuisine", ""),
            "lat": c.get("lat"), "lon": c.get("lon"),
            "osm": f"https://www.openstreetmap.org/{e['type']}/{e['id']}",
            "google_query": f"{name} {TARGET_AREA} {AREA_CITY}",
            "also_listed_as": [], "_brand": brand,
        })
    for r in restaurants:
        r.pop("_brand")
        if not r["also_listed_as"]:
            r.pop("also_listed_as")
    restaurants.sort(key=lambda r: r["name"].lower())
    AREA_RESTAURANTS_FILE.parent.mkdir(parents=True, exist_ok=True)
    header = (f"# Generated by `python -m rater.cli collect-places` from OpenStreetMap\n"
              f"# Area: {TARGET_AREA}, {AREA_CITY} ({lat:.5f}, {lon:.5f}), radius {AREA_RADIUS_M} m\n"
              f"# {len(restaurants)} places kept; dropped: {dict(dropped)}.\n"
              f"# Safe to hand-edit aliases; re-running overwrites this file.\n")
    AREA_RESTAURANTS_FILE.write_text(
        header + yaml.safe_dump(restaurants, allow_unicode=True, sort_keys=False, width=120),
        encoding="utf-8")
    print(f"[places] kept {len(restaurants)}, dropped {dict(dropped)} -> {AREA_RESTAURANTS_FILE}")
    return restaurants
