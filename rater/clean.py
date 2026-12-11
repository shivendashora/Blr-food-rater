"""Noise handling that does not need a model: promotion, duplicates, language mix.

Every rule only *flags*; nothing is deleted. The UI shows excluded mentions with the
reason, so a reviewer can disagree with a rule.
"""
from __future__ import annotations

import hashlib
import re
from collections import defaultdict

from rapidfuzz import fuzz

from rater.match import normalise

PROMO_PATTERNS = {
    "ad hashtag": r"(?:^|\s)#(?:ad|ads|sponsored|paidpartnership|collab|collaboration|gifted|pr|invite|invited)\b",
    "invited / hosted": r"\b(?:invited by|thanks? (?:to )?.{0,30}for (?:having|hosting|inviting) us|hosted by|on invite)\b",
    "paid partnership": r"\b(?:paid partnership|in collaboration with|sponsored by|brand partner)\b",
    "call to action": r"\b(?:use (?:my )?code|link in bio|dm (?:us|for)|book (?:your table )?now|order now|swipe up|giveaway|contest alert|tag \d+ friends)\b",
    "offer / discount": r"\b(?:flat \d+% off|\d+% off|buy 1 get 1|bogo|limited period offer)\b",
}
_PROMO = {name: re.compile(p, re.I) for name, p in PROMO_PATTERNS.items()}

# Common romanised Hindi / Kannada words seen in Bangalore food talk.
CODE_MIX_WORDS = {
    # Kannada
    "sakkath", "sakath", "chennagide", "chennagittu", "chennagilla", "oota", "thindi",
    "maga", "guru", "swalpa", "tumba", "bombat", "bejaar", "kharab", "jasti", "ruchi",
    "hogi", "beda", "beku", "illa", "ide", "saar", "macha", "machaa", "akki",
    # Hindi
    "bahut", "accha", "acha", "bekar", "bekaar", "bakwas", "bakwaas", "ekdum", "mast",
    "paisa", "vasool", "wasool", "khana", "bhai", "yaar", "kya", "nahi", "hai", "tha",
    "bilkul", "zabardast", "jhakaas", "faltu", "ghatiya", "mehenga", "sasta",
}
NON_LATIN = re.compile(r"[ऀ-ॿಀ-೿]")   # Devanagari, Kannada scripts


def promo_reasons(text: str) -> list[str]:
    return [name for name, pat in _PROMO.items() if pat.search(text or "")]


def language_mix(text: str) -> str:
    if NON_LATIN.search(text or ""):
        return "code-mixed"
    words = set(normalise(text).split())
    hits = len(words & CODE_MIX_WORDS)
    return "code-mixed" if hits >= 2 or (hits == 1 and len(words) < 12) else "en"


def mark_duplicates(mentions: list[dict], threshold: int = 92) -> None:
    """Same restaurant + same (or near-same) text => keep the earliest, flag the rest.

    Catches crossposts, copy-pasted reviews, and Instagram captions reposted by
    several pages. Short texts (< 40 chars, e.g. "Meghana!") are only exact-deduped
    because many different people legitimately write the same two words.
    """
    by_rest = defaultdict(list)
    for m in mentions:
        m["duplicate_of"] = None
        by_rest[m["restaurant_id"]].append(m)
    for group in by_rest.values():
        group.sort(key=lambda m: (m.get("created_at") or "", m["mention_id"]))
        kept: list[tuple[str, str, dict]] = []
        seen_hash: dict[str, str] = {}
        for m in group:
            norm = normalise(m["text"])
            h = hashlib.md5(norm.encode()).hexdigest()
            if h in seen_hash:
                m["duplicate_of"] = seen_hash[h]
                continue
            seen_hash[h] = m["mention_id"]
            if len(norm) >= 40:
                for other_norm, other_id, _ in kept:
                    if fuzz.token_set_ratio(norm, other_norm) >= threshold and \
                            min(len(norm), len(other_norm)) / max(len(norm), len(other_norm)) > 0.6:
                        m["duplicate_of"] = other_id
                        break
                if m["duplicate_of"] is None:
                    kept.append((norm, m["mention_id"], m))


def clean(mentions: list[dict]) -> list[dict]:
    for m in mentions:
        m["promo_rules"] = promo_reasons(m["text"])
        if m.get("owner_post"):
            m["promo_rules"].append("restaurant's own account")
        m["language"] = language_mix(m["text"])
    mark_duplicates(mentions)
    return mentions
