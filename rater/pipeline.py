"""raw docs -> mentions -> cleaned -> annotated -> scores."""
from __future__ import annotations

from rater import clean, llm, match, score
from rater.config import PROCESSED, RAW, load_restaurants, read_json, write_json


def load_docs() -> list[dict]:
    docs = []
    for name in ("reddit", "instagram", "youtube"):
        docs += read_json(RAW / f"{name}.json", []) or []
    return docs


def extract() -> list[dict]:
    restaurants = load_restaurants()
    docs = load_docs()
    if not docs:
        raise SystemExit("No raw data. Run `python -m rater.cli collect` first "
                         "(or `python -m rater.cli demo` for the offline sample).")
    mentions = match.build_mentions(docs, restaurants)
    print(f"[extract] {len(docs)} docs -> {len(mentions)} candidate mentions")
    clean.clean(mentions)
    llm.annotate_all(mentions, {r["id"]: r["name"] for r in restaurants})
    write_json(PROCESSED / "mentions.json", mentions)
    return mentions


def run_scoring() -> dict:
    mentions = read_json(PROCESSED / "mentions.json")
    if mentions is None:
        mentions = extract()
    result = score.score_all(mentions, load_restaurants())
    write_json(PROCESSED / "mentions.json", mentions)     # now with weights / exclusions
    write_json(PROCESSED / "scores.json", result)
    ranked = sorted(result["restaurants"].values(),
                    key=lambda r: -(r["overall"] if r["overall"] is not None else -1))
    print(f"[score] {len(ranked)} restaurants scored")
    for r in ranked[:10]:
        print(f"   {r['name'][:32]:32s} overall={r['overall']}  conf={r['confidence']}  "
              f"used={r['mentions_used']}/{r['mentions_total']}")
    return result
