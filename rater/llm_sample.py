"""Check the LLM on a small, deliberately mixed sample before annotating everything.

    python -m rater.cli llm-sample [-n 20]

Picks mentions from data/processed/mentions.json (written by `ingest`): known hard
cases first (common-word names, a hangover, a "shift"), then a mix of ambiguous,
fuzzy, context, code-mixed and plain exact matches. Sends them to the LLM set in
.env (forced to gemini if LLM_PROVIDER is lexicon), and prints text, Gemini's
verdict and the keyword scorer's verdict side by side. Answers are cached, so the
full run later re-uses them.
"""
from __future__ import annotations

import os
import random
import textwrap

from rater import lexicon, llm
from rater.config import EVAL, PROCESSED, load_restaurants, read_json, write_json

DIMS = ["taste", "value", "quality", "service", "ambience", "overall"]


def _pick(mentions: list[dict], n: int) -> list[dict]:
    rnd = random.Random(7)
    chosen, seen = [], set()

    def take(pool, k):
        pool = [m for m in pool if m["mention_id"] not in seen]
        for m in rnd.sample(pool, min(k, len(pool))):
            chosen.append(m)
            seen.add(m["mention_id"])

    low = lambda m: m["text"].lower()
    take([m for m in mentions if m["restaurant_id"] == "shift"], 1)
    take([m for m in mentions if "hangover" in low(m) and "bad hangover" in low(m)], 1)
    take([m for m in mentions if m["match_type"] == "ambiguous"], 4)
    take([m for m in mentions if m["match_type"] == "fuzzy"], 3)
    take([m for m in mentions if m["match_type"] == "context"], 3)
    take([m for m in mentions if m.get("language") == "code-mixed"], 2)
    take([m for m in mentions if m.get("promo_rules")], 1)
    take([m for m in mentions if m["match_type"] == "exact"], n - len(chosen))
    return chosen[:n]


def _fmt(a: dict) -> str:
    flags = [k for k, label in [("about_restaurant", "ABOUT"), ("is_firsthand", "firsthand"),
                                ("is_promotional", "PROMO"), ("is_sarcastic", "SARCASM")]
             if a.get(k)]
    if not a.get("about_restaurant", True):
        flags.insert(0, "NOT ABOUT IT")
    scores = " ".join(f"{d[:4]} {a[d]:+d}" for d in DIMS if a.get(d) is not None) or "no opinion"
    return f"{', '.join(flags) or '-'} | {scores}"


def run(n: int = 20) -> None:
    mentions = read_json(PROCESSED / "mentions.json")
    if not mentions:
        raise SystemExit("Run `python -m rater.cli ingest` first.")
    if os.getenv("LLM_PROVIDER", "lexicon").lower() == "lexicon":
        os.environ["LLM_PROVIDER"] = "gemini"
    # Re-use the same sample across prompt changes, so before/after is a fair comparison.
    ids_file = EVAL / "llm_sample_ids.json"
    saved = read_json(ids_file) or []
    by_id = {m["mention_id"]: m for m in mentions}
    if saved and not os.getenv("NEW_SAMPLE"):
        picked = [by_id[i] for i in saved if i in by_id]
        print(f"Re-using the saved sample ({len(picked)} of {len(saved)} still present; "
              f"NEW_SAMPLE=1 picks a new one)")
    else:
        picked = _pick(mentions, n)
        write_json(ids_file, [m["mention_id"] for m in picked])
    sample = [dict(m) for m in picked]
    for m in sample:
        m.pop("annotation", None)
    names = {r["id"]: r["name"] for r in load_restaurants()}
    provider, model = llm._provider()
    print(f"Sending {len(sample)} mentions to {provider}/{model} "
          f"({(len(sample) + llm.BATCH_SIZE - 1) // llm.BATCH_SIZE} requests)...\n")
    llm.annotate_all(sample, names)

    w = textwrap.TextWrapper(width=100, initial_indent="     ", subsequent_indent="     ")
    fell_back = 0
    for i, m in enumerate(sample, 1):
        a = m["annotation"]
        if a.get("annotator") == "lexicon":
            fell_back += 1
        text = " ".join((m["snippet"] or m["text"]).split())[:420]
        print("=" * 104)
        print(f"{i:2d}. {names.get(m['restaurant_id'], m['restaurant_id'])}   "
              f"[match: {m['match_type']} '{m['matched_alias']}', {m['source']} {m['kind']}, "
              f"{m.get('language')}]")
        if m.get("context"):
            print(f"     context: {' '.join(m['context'].split())[:110]}")
        print(w.fill(f"TEXT: {text}"))
        print(f"     GEMINI : {_fmt(a)}")
        if a.get("evidence"):
            print(f"              quote: \"{a['evidence']}\"")
        if a.get("reasoning"):
            print(f"              why  : {a['reasoning']}")
        print(f"     KEYWORD: {_fmt(lexicon.annotate(m))}")
    print("=" * 104)
    if fell_back:
        print(f"NOTE: {fell_back} mention(s) fell back to the keyword scorer (LLM request failed).")
