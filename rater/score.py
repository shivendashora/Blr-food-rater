"""Turn annotated mentions into scores that say how sure they are.

Per mention:
    weight = source x first-hand x engagement x recency, then
    0 if excluded (not about the restaurant, promotional, duplicate)
    and capped per author so one enthusiastic regular cannot carry a restaurant.
Per restaurant and dimension:
    * Bayesian shrinkage towards the city-wide mean of that dimension:
          shrunk = (sum w*v + K*global) / (sum w + K)
      Few mentions -> pulled towards average; many -> data dominates.
    * 0-10 scale: (shrunk + 2) / 4 * 10
    * uncertainty: weighted std / sqrt(effective n) -> +/- interval
    * fewer than MIN_MENTIONS usable mentions -> "insufficient", no number shown
    * confidence label from effective n and interval width
Ranking uses the overall score; the UI can also sort by the lower bound
(score - interval), which is the conservative "I'm fairly sure it's at least this good".
"""
from __future__ import annotations

import math
from collections import defaultdict
from datetime import datetime, timezone

from rater.config import (DIMENSIONS, MIN_MENTIONS_PER_DIMENSION, PRIOR_K,
                          RECENCY_HALF_LIFE_DAYS)

SOURCE_WEIGHT = {"reddit": 1.0, "youtube": 0.8, "instagram": 0.7}   # IG skews promotional even when unflagged
AUTHOR_CAP = 1.5
# A comment that names many restaurants ("my go-to places: A, B, C, ... 13 places") is a
# directory, not a review. From LIST_MIN names up, each mention's weight is divided by the
# number of restaurants named, so the whole list adds up to about one review.
LIST_MIN = 5
ALL_DIMS = DIMENSIONS + ["overall"]


def _days_old(iso: str | None, now: datetime) -> float:
    if not iso:
        return 365.0
    try:
        dt = datetime.fromisoformat(str(iso).replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return max(0.0, (now - dt).total_seconds() / 86400)
    except ValueError:
        return 365.0


def exclusion_reason(m: dict) -> str | None:
    a = m.get("annotation") or {}
    from rater.verify import EXCLUDED
    if m.get("reddit_status") in EXCLUDED:
        return EXCLUDED[m["reddit_status"]]
    if not a.get("about_restaurant", True):
        return "not about this restaurant"
    if m.get("owner_post"):
        return "restaurant's own post"
    if a.get("is_promotional") or m.get("promo_rules"):
        rules = ", ".join(m.get("promo_rules") or []) or "model flagged it"
        return f"promotional ({rules})"
    if m.get("duplicate_of"):
        return "duplicate"
    if all(a.get(d) is None for d in ALL_DIMS):
        return "no opinion expressed"
    return None


def mention_weight(m: dict, now: datetime) -> float:
    a = m.get("annotation") or {}
    w = SOURCE_WEIGHT.get(m["source"], 0.5)
    w *= 1.0 if a.get("is_firsthand", True) else 0.5
    votes = m.get("score") or 0
    w *= 0.6 if votes < 0 else min(2.0, 1 + math.log1p(votes) / 4)
    w *= 0.5 ** (_days_old(m.get("created_at"), now) / RECENCY_HALF_LIFE_DAYS)
    named = 1 + len(m.get("other_restaurants") or [])
    m["list_size"] = named if named >= LIST_MIN else 0
    if named >= LIST_MIN:
        w /= named
    return w


def _weighted_stats(pairs: list[tuple[float, float]]):
    sw = sum(w for _, w in pairs)
    mean = sum(v * w for v, w in pairs) / sw
    var = sum(w * (v - mean) ** 2 for v, w in pairs) / sw
    n_eff = sw ** 2 / sum(w * w for _, w in pairs)
    return sw, mean, math.sqrt(var), n_eff


def to10(x: float) -> float:
    return round((x + 2) / 4 * 10, 1)


def confidence(n: int, n_eff: float, half_width_10: float) -> str:
    if n < MIN_MENTIONS_PER_DIMENSION:
        return "insufficient"
    if n_eff >= 10 and half_width_10 <= 1.2:
        return "high"
    if n_eff >= 5 and half_width_10 <= 2.0:
        return "medium"
    return "low"


def score_all(mentions: list[dict], restaurants: list[dict], now: datetime | None = None) -> dict:
    now = now or datetime.now(timezone.utc)
    usable = defaultdict(list)            # restaurant -> mentions
    for m in mentions:
        m["excluded_reason"] = exclusion_reason(m)
        m["weight"] = 0.0 if m["excluded_reason"] else mention_weight(m, now)
        if not m["excluded_reason"]:
            usable[m["restaurant_id"]].append(m)

    # Per-author cap within a restaurant.
    for rid, ms in usable.items():
        by_author = defaultdict(list)
        for m in ms:
            by_author[m.get("author") or m["mention_id"]].append(m)
        for group in by_author.values():
            total = sum(m["weight"] for m in group)
            if total > AUTHOR_CAP:
                for m in group:
                    m["weight"] *= AUTHOR_CAP / total
                    m["author_capped"] = True

    # City-wide prior per dimension.
    prior = {}
    for d in ALL_DIMS:
        pairs = [(m["annotation"][d], m["weight"]) for ms in usable.values() for m in ms
                 if m["annotation"].get(d) is not None]
        prior[d] = _weighted_stats(pairs)[1] if pairs else 0.0

    results = {}
    for r in restaurants:
        rid, ms = r["id"], usable.get(r["id"], [])
        all_for_r = [m for m in mentions if m["restaurant_id"] == rid]
        dims = {}
        for d in ALL_DIMS:
            pairs = [(m["annotation"][d], m["weight"], m) for m in ms
                     if m["annotation"].get(d) is not None]
            n = len(pairs)
            if not n:
                dims[d] = {"score": None, "n": 0, "confidence": "insufficient",
                           "explanation": "No usable mention talks about this."}
                continue
            sw, mean, std, n_eff = _weighted_stats([(v, w) for v, w, _ in pairs])
            shrunk = (sw * mean + PRIOR_K * prior[d]) / (sw + PRIOR_K)
            # Floor the spread so 3 identical raves don't claim zero uncertainty.
            half = 1.96 * max(std, 0.6) / math.sqrt(max(n_eff, 1)) * 10 / 4
            conf = confidence(n, n_eff, half)
            pos = sum(1 for v, _, _ in pairs if v > 0)
            neg = sum(1 for v, _, _ in pairs if v < 0)
            agree = max(pos, neg) / n
            top = sorted(pairs, key=lambda p: -p[1])
            dims[d] = {
                "score": to10(shrunk) if conf != "insufficient" else None,
                "provisional": to10(shrunk),
                "raw_mean_10": to10(mean),
                "prior_10": to10(prior[d]),
                "interval": round(half, 1),
                "n": n, "n_eff": round(n_eff, 1), "positive": pos, "negative": neg,
                "neutral": n - pos - neg, "agreement": round(agree, 2),
                "confidence": conf,
                "evidence_ids": [m["mention_id"] for _, _, m in top],
                "explanation": _explain(d, n, n_eff, pos, neg, mean, shrunk, prior[d], conf),
            }
        overall = [m["annotation"]["overall"] for m in ms if m["annotation"].get("overall") is not None]
        consistency = None
        if len(overall) >= 5:
            mu = sum(overall) / len(overall)
            sd = math.sqrt(sum((v - mu) ** 2 for v in overall) / len(overall))
            consistency = round(max(0.0, 10 * (1 - sd / 2)), 1)
        recent = [m["annotation"]["overall"] for m in ms
                  if m["annotation"].get("overall") is not None and _days_old(m.get("created_at"), now) <= 180]
        o = dims["overall"]
        results[rid] = {
            "id": rid, "name": r["name"],
            "dimensions": dims,
            "overall": o.get("score"), "overall_provisional": o.get("provisional"),
            "overall_lower": round(o["provisional"] - o["interval"], 1) if o.get("provisional") is not None else None,
            "confidence": o["confidence"],
            "consistency": consistency,
            "recent_overall_10": to10(sum(recent) / len(recent)) if len(recent) >= 3 else None,
            "mentions_total": len(all_for_r),
            "mentions_used": len(ms),
            "excluded": _count_reasons(all_for_r),
            "sources": dict(_count(m["source"] for m in ms)),
            "code_mixed_share": round(sum(m.get("language") == "code-mixed" for m in ms) / len(ms), 2) if ms else 0,
            "sarcasm_flagged": sum(bool(m["annotation"].get("is_sarcastic")) for m in ms),
        }
    return {"generated_at": now.isoformat(), "prior": {d: to10(v) for d, v in prior.items()},
            "settings": {"prior_k": PRIOR_K, "min_mentions": MIN_MENTIONS_PER_DIMENSION,
                         "half_life_days": RECENCY_HALF_LIFE_DAYS,
                         "source_weight": SOURCE_WEIGHT, "author_cap": AUTHOR_CAP,
                         "list_min": LIST_MIN},
            "restaurants": results}


def _count(it):
    c = defaultdict(int)
    for x in it:
        c[x] += 1
    return c


def _count_reasons(ms):
    return dict(_count((m["excluded_reason"] or "").split(" (")[0] for m in ms if m["excluded_reason"]))


def _explain(d, n, n_eff, pos, neg, mean, shrunk, prior, conf) -> str:
    label = "overall sentiment" if d == "overall" else d
    s = (f"{n} usable mention{'s' if n != 1 else ''} discuss {label}: {pos} positive, {neg} negative, "
         f"{n - pos - neg} neutral. Their weighted average is {to10(mean)}/10. ")
    if conf == "insufficient":
        return s + (f"That is below the {MIN_MENTIONS_PER_DIMENSION}-mention minimum, so no score "
                    f"is shown (it would be {to10(shrunk)} after shrinkage).")
    s += (f"Pulling it towards the city average ({to10(prior)}) with a prior of {PRIOR_K:g} "
          f"mentions gives {to10(shrunk)}. ")
    if abs(to10(mean) - to10(shrunk)) >= 0.5:
        s += "The pull is noticeable because there are few mentions. "
    return s + f"Effective sample size {n_eff:.1f}; confidence: {conf}."
