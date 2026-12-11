"""Find which restaurant(s) each document talks about.

Stage 1 (here, cheap, high recall):
    * normalise text and aliases the same way ("Meghana's" -> "meghanas")
    * exact word-boundary match on aliases
    * fuzzy match (rapidfuzz) on sliding token windows for typos
      ("vidhyarti bhavan", "rameswaram cafe")
    * aliases that also mean something else ("mtr", "nandini", "empire") are
      matched but tagged "ambiguous"
Stage 2 (llm.py, precise): the model confirms `about_restaurant` for every
candidate, which removes "Nandini milk", "actor Nagarjuna", "MTR rava idli mix".
"""
from __future__ import annotations

import os
import re
import unicodedata

from rapidfuzz import fuzz

try:
    from wordfreq import zipf_frequency
except ImportError:                      # optional: without it the common-word rule is off
    def zipf_frequency(word: str, lang: str) -> float:
        return 0.0

FUZZY_THRESHOLD = 88
MIN_FUZZY_ALIAS_LEN = 7   # short aliases ("toit", "byg") fuzz-match far too much
LOCATION_WINDOW = 5       # tokens after a name that are checked for another locality

# Words that appear in many restaurant names and in ordinary food talk. A name made
# only of these ("donne biryani", "tea house") can't identify one place, and a typo
# match is only trusted when a word OUTSIDE this list matches ("aasha tifins" ->
# Asha Tiffins yes; "good pizza" -> Go Pizza no; "2 times coffee" -> Tribes Coffee no).
COMMON_NAME_WORDS = {
    "the", "and", "of", "n", "s", "new", "sri", "shri", "shree", "hsr", "layout", "bangalore",
    "bengaluru", "restaurant", "restaurants", "bar", "pub", "cafe", "café", "kitchen", "hotel",
    "family", "veg", "nonveg", "non", "pure", "food", "foods", "lounge", "bistro", "eatery",
    "dhaba", "mess", "point", "corner", "house", "center", "centre", "bakery", "bakes", "sweets",
    "street", "express", "xpress", "grand", "fast", "hot", "spice", "spices", "garden",
    "pizza", "pizzeria", "coffee", "tea", "chai", "juice", "shakes", "biryani", "biriyani",
    "briyani", "dum", "donne", "tiffin", "tiffins", "dosa", "idli", "udupi", "darshini",
    "sagar", "bhavan", "bhavana", "military", "chinese", "momos", "momo", "burger", "burgers",
    "rolls", "kebab", "kebabs", "grill", "bbq", "tandoor", "chicken", "ice", "cream", "brew",
    "brewery", "brewing", "co", "company", "plus", "andhra", "kerala", "punjabi", "south",
    "north", "indian", "chaat", "chat", "thali", "meals", "takeaway", "stall", "canteen",
    # dish / food names: "Litti Chokha corner", "Coffee Bean", "Misal Point" are named
    # after a dish, so the name alone can't tell the restaurant from the dish
    "litti", "chokha", "misal", "pav", "vada", "vadapav", "chole", "kulche", "kulcha",
    "bhature", "shawarma", "bean", "beans", "paratha", "parotta", "samosa", "pani", "puri",
    "poori", "ghee", "roast", "appam", "falooda", "lassi", "waffle", "waffles", "pancake",
    "pancakes", "shake", "cane", "sugarcane", "filter", "sandwich", "sandwiches", "pasta",
    "noodles", "fries", "wings", "mutton", "fish", "prawns", "naan", "roti", "tandoori",
    "mandi", "haleem", "pulao", "boba", "mojito", "gelato", "dessert", "desserts", "cake",
    "cakes", "poha", "upma", "bisibele", "bath", "khichdi", "falafel", "dimsum", "kebabs",
    "biryanis", "dosas", "idlis", "chats", "chaats", "juices", "teas", "coffees", "kitchens"}

# A one-word restaurant name that is also an everyday English word ("Shift", "Hustle",
# "Magnolia", "Namaste") only counts when a food word is within FOOD_CONTEXT_WINDOW
# tokens, or when it is written Capitalised mid-sentence like a name ("dinner at
# Broadway in HSR", "Plan B and Hangover"): "tried Hustle, great beer" yes;
# "the hustle and bustle of the city", "I'll shift to HSR" no.
# "Common" = Zipf frequency >= COMMON_WORD_ZIPF in the wordfreq English list
# (shift 4.6, hustle 3.7, namaste 2.7; beanlore 0, imperio 1.9).
COMMON_WORD_ZIPF = float(os.getenv("COMMON_WORD_ZIPF", "2.5"))
FOOD_CONTEXT_WINDOW = 6
FOOD_CUES = {
    "food", "foods", "foodie", "restaurant", "restaurants", "eatery", "eateries", "cafe",
    "cafes", "café", "bar", "bars", "pub", "pubs", "brewery", "bistro", "dine", "dined",
    "dining", "dinner", "lunch", "breakfast", "brunch", "meal", "meals", "menu", "eat",
    "eating", "ate", "tried", "try", "visited", "order", "ordered", "ordering", "delivery",
    "swiggy", "zomato", "dish", "dishes", "taste", "tasty", "delicious", "yummy", "biryani",
    "biriyani", "dosa", "idli", "vada", "thali", "tiffin", "tiffins", "pizza", "burger",
    "burgers", "momos", "coffee", "chai", "tea", "dessert", "desserts", "cake", "bakery",
    "beer", "beers", "cocktail", "cocktails", "drinks", "buffet", "kitchen", "cuisine",
    "chicken", "mutton", "fish", "paneer", "noodles", "ramen", "sushi", "steak", "pasta",
    "waiter", "waitress", "service", "ambience", "ambiance", "veg", "nonveg", "spicy",
    "overpriced", "pricey", "affordable", "portion", "portions", "serve", "serves", "served",
    "chutney", "chutneys", "sambar", "dosas", "idlis", "bakery", "bakes", "desserts", "sushi",
    "martini", "gourmet", "cafe", "coffee", "brew", "beer"}
# Other places a mention can be about. If one of these follows a restaurant name
# ("Atlantis in Koramangala", "Olive Street Food Cafe | BTM") the mention is about
# another branch, not the one in TARGET_AREA. Override with OTHER_AREAS in .env.
DEFAULT_OTHER_AREAS = [
    "koramangala", "indiranagar", "indira nagar", "jayanagar", "jp nagar", "j p nagar", "btm",
    "whitefield", "marathahalli", "marathalli", "hosakote", "hoskote", "malleshwaram",
    "malleswaram", "basavanagudi", "hebbal", "yelahanka", "electronic city", "sarjapur",
    "sarjapura", "mg road", "church street", "residency road", "brigade road", "kalyan nagar",
    "banashankari", "rajajinagar", "vv puram", "majestic", "frazer town", "ub city",
    "cunningham road", "lavelle road", "richmond town", "sadashivanagar", "rr nagar",
    "kammanahalli", "hennur", "bellandur", "domlur", "ulsoor", "halasuru", "shivajinagar",
    "shivaji nagar", "yeshwanthpur", "vijayanagar", "kr puram", "varthur", "jalahalli",
    "lalbagh", "lalbag", "mumbai", "delhi", "chennai", "hyderabad", "pune",
    "kolkata", "mysore", "mysuru"]


def normalise(text: str) -> str:
    text = unicodedata.normalize("NFKC", text or "").lower()
    text = text.replace("’", "'").replace("'", "")       # meghana's -> meghanas
    text = re.sub(r"https?://\S+", " ", text)
    text = re.sub(r"[#@]", " ", text)                          # #toit -> toit
    text = re.sub(r"[^\w\s]", " ", text)
    return re.sub(r"\s+", " ", text).strip()


class Matcher:
    """Finds restaurant names in text.

    exact alias match       -> "exact" (or "ambiguous" for ambiguous aliases)
    typo-tolerant match     -> "fuzzy", only when a distinctive word matches
    name followed by another locality every time it appears
                            -> dropped, recorded in self.last_dropped
    """

    def __init__(self, restaurants: list[dict], other_areas: list[str] | None = None):
        self.entries = []   # (restaurant_id, normalised alias, is_ambiguous)
        for r in restaurants:
            for a in r["aliases"]:
                self.entries.append((r["id"], normalise(a), False))
            for a in r["ambiguous"]:
                self.entries.append((r["id"], normalise(a), True))
        self.patterns = [(rid, alias, amb, re.compile(rf"\b{re.escape(alias)}\b"))
                         for rid, alias, amb in self.entries if alias]
        env = os.getenv("OTHER_AREAS")
        areas = other_areas or ([a for a in env.split(",")] if env else DEFAULT_OTHER_AREAS)
        self.other_areas = [normalise(a) for a in areas if a.strip()]
        self.target_terms = [normalise(t) for t in os.getenv("AREA_TERMS", "hsr").split(",")
                             if t.strip()]
        self.last_dropped: dict[str, dict] = {}
        # one-word ambiguous names that are everyday English words
        self.common_word_names = {alias for _, alias, amb in self.entries
                                  if amb and " " not in alias
                                  and zipf_frequency(alias, "en") >= COMMON_WORD_ZIPF}

    @staticmethod
    def _written_as_name(text: str, alias: str) -> bool:
        """True if the word appears Capitalised mid-sentence ("to Broadway in HSR"), not
        at a sentence start and not in ALL CAPS ("US SHIFT")."""
        sentence_breaks = ".!?:\n-*|(\"'"
        for m in re.finditer(r"\b" + re.escape(alias.capitalize()) + r"\b", text or ""):
            before = text[:m.start()].rstrip()
            if before and before[-1] not in sentence_breaks and not before.endswith("&gt;"):
                return True
        return False

    def _food_nearby(self, tokens: list[str], pos: int, n: int = 1) -> bool:
        lo, hi = max(0, pos - FOOD_CONTEXT_WINDOW), pos + n + FOOD_CONTEXT_WINDOW
        return any(t in FOOD_CUES for t in tokens[lo:pos] + tokens[pos + n:hi])

    # -- location check ------------------------------------------------------
    def _other_area_after(self, tokens: list[str], end: int) -> str | None:
        """Another locality named right after a restaurant name, unless the target area comes first."""
        window = tokens[end:end + LOCATION_WINDOW]
        for i in range(len(window)):
            rest = " ".join(window[i:])
            if any(rest == t or rest.startswith(t + " ") for t in self.target_terms):
                return None                       # "... in HSR layout": it's our branch
            for area in self.other_areas:
                if rest == area or rest.startswith(area + " "):
                    return area
                if " " not in area and len(area) >= 6 and len(window[i]) >= 6 and \
                        fuzz.ratio(window[i], area) >= 85:   # misspelt: "koromanagala"
                    return area
        return None

    @staticmethod
    def _positions(tokens: list[str], alias: str) -> list[int]:
        a = alias.split()
        return [i for i in range(len(tokens) - len(a) + 1) if tokens[i:i + len(a)] == a]

    # -- typo matching -------------------------------------------------------
    @staticmethod
    def _fuzzy_ok(window: str, alias: str) -> bool:
        if window[:1] != alias[:1] or fuzz.ratio(window, alias) < FUZZY_THRESHOLD:
            return False
        pairs = [(w, a) for w, a in zip(window.split(), alias.split())
                 if a not in COMMON_NAME_WORDS and len(a) >= 4]
        if not pairs:                  # only generic words matched: "good pizza" vs "go pizza"
            return False
        scores = [fuzz.ratio(w, a) for w, a in pairs]
        return max(scores) >= 85 and min(scores) >= 70

    def match(self, text: str) -> dict[str, dict]:
        """Return {restaurant_id: {"match_type", "alias"[, "seen_as"]}} for one document."""
        norm = normalise(text)
        tokens = norm.split()
        found: dict[str, dict] = {}
        for rid, alias, amb, pat in self.patterns:
            if pat.search(norm):
                kind = "ambiguous" if amb else "exact"
                prev = found.get(rid)
                if prev is None or (prev["match_type"] == "ambiguous" and kind == "exact"):
                    found[rid] = {"match_type": kind, "alias": alias,
                                  "_pos": self._positions(tokens, alias)}
        for rid, alias, amb, _ in self.patterns:
            if rid in found or amb or len(alias) < MIN_FUZZY_ALIAS_LEN:
                continue
            n = len(alias.split())
            for i in range(0, max(len(tokens) - n + 1, 0)):
                window = " ".join(tokens[i:i + n])
                if self._fuzzy_ok(window, alias):
                    found[rid] = {"match_type": "fuzzy", "alias": alias, "seen_as": window,
                                  "_pos": [i]}
                    break
        # Drop names that, every time they appear, are tied to another locality.
        self.last_dropped = {}
        for rid in list(found):
            hit = found[rid]
            n = len((hit.get("seen_as") or hit["alias"]).split())
            pos = hit.pop("_pos") or []
            # "HSR - Imperio Koramangala - Kebapci": the area named right BEFORE the
            # name wins, so this occurrence counts for the target area.
            elsewhere = [None if any(t in tokens[max(0, p - 2):p] for t in self.target_terms)
                         else self._other_area_after(tokens, p + n) for p in pos]
            if pos and all(elsewhere):
                self.last_dropped[rid] = {**hit, "other_area": elsewhere[0],
                                          "reason": f"names another locality ({elsewhere[0]})"}
                del found[rid]
                continue
            if hit["match_type"] == "ambiguous" and hit["alias"] in self.common_word_names                     and not any(self._food_nearby(tokens, p, n) for p in pos)                     and not self._written_as_name(text, hit["alias"]):
                self.last_dropped[rid] = {**hit, "reason": "everyday word, no food word nearby"}
                del found[rid]
        return found


def snippet(text: str, alias: str, width: int = 280) -> str:
    """A readable window of the ORIGINAL text around the first alias hit."""
    low = (text or "").lower().replace("’", "'")
    first = alias.split()[0] if alias else ""
    pos = low.find(first) if first else -1
    if pos < 0:
        return (text or "")[: width * 2]
    start, end = max(0, pos - width), min(len(text), pos + width)
    return ("…" if start else "") + text[start:end].strip() + ("…" if end < len(text) else "")


def build_mentions(docs: list[dict], restaurants: list[dict]) -> list[dict]:
    matcher = Matcher(restaurants)
    mentions = []
    for d in docs:
        hits = matcher.match(d["text"])
        # Context attribution (PLAN 4.4): a reply in a thread / under a video about ONE
        # restaurant usually doesn't repeat the name ("the ghee roast was too oily").
        # If the text names no restaurant itself, attribute it to the context one; the
        # LLM's about_restaurant check confirms it.
        ctx = d.get("context_restaurant_id")
        if ctx and not hits:
            hits[ctx] = {"match_type": "context", "alias": ""}
        owner = d.get("owner_restaurant_id")
        if owner and owner not in hits:
            hits[owner] = {"match_type": "owner", "alias": ""}
        for rid, hit in hits.items():
            mentions.append({
                "mention_id": f"{d['doc_id']}|{rid}",
                "restaurant_id": rid,
                "match_type": "owner" if owner == rid else hit["match_type"],
                "matched_alias": hit.get("seen_as") or hit["alias"],
                "other_restaurants": sorted(set(hits) - {rid}),
                "snippet": snippet(d["text"], hit.get("seen_as") or hit["alias"]),
                **{k: d.get(k) for k in ("doc_id", "source", "kind", "author", "text",
                                         "context", "url", "created_at", "score")},
                "owner_post": owner == rid,
            })
    return mentions
