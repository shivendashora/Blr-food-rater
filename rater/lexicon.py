"""Rule-based baseline annotator (no API, no cost).

Two jobs:
  1. Lets the whole pipeline and UI run offline / when LLM quota runs out.
  2. Is the baseline the LLM must beat in rater/evaluate.py. If the LLM is not
     clearly better on the hand-labelled set, that is worth knowing.
It cannot detect sarcasm, which is exactly what the evaluation should show.
"""
from __future__ import annotations

import re

from rater.config import DIMENSIONS
from rater.match import normalise

# (phrase, dimension, polarity). Dimension "overall" = general sentiment only.
LEXICON = [
    # taste
    ("tasty", "taste", 1), ("delicious", "taste", 1), ("yummy", "taste", 1),
    ("flavourful", "taste", 1), ("flavorful", "taste", 1), ("sakkath", "taste", 2),
    ("sakath", "taste", 2), ("bombat", "taste", 2), ("ruchi", "taste", 1),
    ("chennagide", "taste", 1), ("chennagittu", "taste", 1), ("zabardast", "taste", 2),
    ("best dosa", "taste", 2), ("best biryani", "taste", 2), ("to die for", "taste", 2),
    ("bland", "taste", -1), ("tasteless", "taste", -2), ("chennagilla", "taste", -1),
    ("too salty", "taste", -1), ("too sweet", "taste", -1), ("bakwas", "taste", -2),
    ("bakwaas", "taste", -2), ("meh", "taste", -1), ("overhyped", "taste", -1),
    # value
    ("value for money", "value", 1), ("vfm", "value", 1), ("paisa vasool", "value", 2),
    ("worth it", "value", 1), ("worth the price", "value", 1), ("affordable", "value", 1),
    ("reasonably priced", "value", 1), ("cheap", "value", 1), ("sasta", "value", 1),
    ("overpriced", "value", -2), ("too expensive", "value", -1), ("expensive", "value", -1),
    ("not worth", "value", -2), ("rip off", "value", -2), ("ripoff", "value", -2),
    ("mehenga", "value", -1), ("small portions", "value", -1), ("portion size was small", "value", -1),
    # quality
    ("fresh", "quality", 1), ("hygienic", "quality", 1), ("clean", "quality", 1),
    ("consistent", "quality", 1), ("stale", "quality", -2), ("oily", "quality", -1),
    ("food poisoning", "quality", -2), ("unhygienic", "quality", -2), ("dirty", "quality", -2),
    ("cockroach", "quality", -2), ("hair in", "quality", -2), ("gone downhill", "quality", -2),
    ("quality has dropped", "quality", -2), ("not what it used to be", "quality", -1),
    # service
    ("quick service", "service", 1), ("fast service", "service", 1), ("friendly staff", "service", 1),
    ("polite", "service", 1), ("attentive", "service", 1), ("rude", "service", -2),
    ("slow service", "service", -1), ("long wait", "service", -1), ("waited", "service", -1),
    ("long queue", "service", -1), ("ignored us", "service", -2), ("bad service", "service", -2),
    # ambience
    ("great ambience", "ambience", 2), ("nice ambience", "ambience", 1), ("cozy", "ambience", 1),
    ("cosy", "ambience", 1), ("vibe", "ambience", 1), ("vibes", "ambience", 1),
    ("crowded", "ambience", -1), ("too loud", "ambience", -1), ("cramped", "ambience", -1),
    ("no seating", "ambience", -1), ("standing only", "ambience", -1),
    # overall
    ("must try", "overall", 2), ("must visit", "overall", 2), ("highly recommend", "overall", 2),
    ("love", "overall", 1), ("loved", "overall", 1), ("amazing", "overall", 2),
    ("awesome", "overall", 2), ("great", "overall", 1), ("good", "overall", 1),
    ("super", "overall", 1), ("mast", "overall", 1), ("ekdum", "overall", 1),
    ("accha", "overall", 1), ("tumba chennagide", "overall", 2), ("best", "overall", 1),
    ("worst", "overall", -2), ("terrible", "overall", -2), ("horrible", "overall", -2),
    ("avoid", "overall", -2), ("disappointing", "overall", -1), ("disappointed", "overall", -1),
    ("bad", "overall", -1), ("bekar", "overall", -2), ("bekaar", "overall", -2),
    ("faltu", "overall", -1), ("ghatiya", "overall", -2), ("never again", "overall", -2),
]
NEGATORS = {"not", "no", "never", "isnt", "wasnt", "dont", "didnt", "nahi", "illa", "nothing"}
_COMPILED = sorted(((normalise(p), d, s) for p, d, s in LEXICON), key=lambda x: -len(x[0]))
QUESTION = re.compile(r"\?\s*$|^(?:is|how|any|which|where|has anyone|suggest)\b", re.I | re.M)


def annotate(mention: dict) -> dict:
    text = mention.get("snippet") or mention["text"]
    norm = normalise(text)
    tokens = norm.split()
    sums = {d: [] for d in DIMENSIONS + ["overall"]}
    used = []
    covered = set()
    masked = list(norm)            # text with matched phrases blanked out
    for phrase, dim, pol in _COMPILED:
        for m in re.finditer(rf"\b{re.escape(phrase)}\b", norm):
            span = set(range(m.start(), m.end()))
            if span & covered:
                continue           # "not worth" already consumed "worth"
            covered |= span
            # Look 3 words back, ignoring words that belong to another phrase
            # ("no seating and waited" must not negate "waited").
            before = "".join(masked[: m.start()]).split()[-3:]
            for i in span:
                masked[i] = " "
            if any(t in NEGATORS for t in before) and not phrase.startswith("not "):
                pol = -pol
            sums[dim].append(pol)
            used.append(phrase)
    out = {d: (max(-2, min(2, round(sum(v) / len(v)))) if v else None)
           for d, v in sums.items()}
    dim_vals = [out[d] for d in DIMENSIONS if out[d] is not None]
    if out["overall"] is None and dim_vals:
        out["overall"] = max(-2, min(2, round(sum(dim_vals) / len(dim_vals))))
    is_question = bool(QUESTION.search(text)) and len(tokens) < 40
    return {
        "about_restaurant": True,      # the lexicon cannot tell; trusts the matcher
        "is_firsthand": not is_question,
        "is_promotional": bool(mention.get("promo_rules")),
        "is_sarcastic": False,         # cannot detect sarcasm
        **{d: out[d] for d in DIMENSIONS}, "overall": out["overall"],
        "evidence": ", ".join(dict.fromkeys(used))[:200],
        "reasoning": "lexicon baseline",
        "annotator": "lexicon",
    }
