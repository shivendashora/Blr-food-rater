"""Ingest: raw files -> match -> clean -> annotate -> score -> SQLite (data/rater.db).

    python -m rater.cli ingest

Safe to run any number of times. Each run:
  * adds docs it hasn't seen (tagged with the run id; known docs get fresh vote counts)
  * re-matches everything (matching rules may have changed), so mentions are always
    consistent with the current rules
  * annotates: the LLM only sees mentions it hasn't annotated before (answers are
    cached on disk by prompt version + text); the lexicon is instant
  * re-scores every restaurant and records a row in `runs`, which the UI watches
Also writes data/processed/mentions.json and scores.json for anyone reading files.
"""
from __future__ import annotations

from collections import Counter

from rater import clean, db, llm, match, score, verify
from rater.config import PROCESSED, load_restaurants, write_json
from rater.pipeline import load_docs


def ingest(note: str = "") -> dict:
    restaurants = load_restaurants()
    docs = load_docs()
    if not docs:
        raise SystemExit("No raw data yet. Run a collector first (python -m rater.cli collect-reddit).")
    provider, model = llm._provider()
    annotator = "lexicon" if provider == "lexicon" else f"{provider}/{model}"

    with db.connect() as con:
        run_id = db.start_run(con, annotator)
        con.commit()                                   # so a reader sees the run is in progress
        db.upsert_restaurants(con, restaurants)
        docs_new = db.upsert_docs(con, docs, run_id)
        print(f"[ingest] run {run_id}: {len(docs)} docs ({docs_new} new), "
              f"{len(restaurants)} restaurants, annotator={annotator}")

        mentions = match.build_mentions(docs, restaurants)
        clean.clean(mentions)
        st = verify.statuses(docs)
        for m in mentions:
            info = st.get(m["doc_id"]) if m["source"] in ("reddit", "youtube") else None
            m["reddit_status"] = (info or {}).get("status", "unchecked" if m["source"] in ("reddit", "youtube") else "")
            m["reddit_checked_at"] = (info or {}).get("checked_at")
        print(f"[ingest] Reddit status of mentions: "
              f"{dict(Counter(m['reddit_status'] for m in mentions if m['reddit_status']))}")
        print(f"[ingest] {len(mentions)} restaurant mentions "
              f"{dict(Counter(m['match_type'] for m in mentions))}")
        llm.annotate_all(mentions, {r["id"]: r["name"] for r in restaurants})
        result = score.score_all(mentions, restaurants)

        mentions_new = db.replace_mentions(con, mentions, run_id)
        db.replace_scores(con, result, run_id)
        scored = sum(1 for r in result["restaurants"].values() if r["overall"] is not None)
        db.finish_run(con, run_id, docs_total=len(docs), docs_new=docs_new,
                      mentions_total=len(mentions), mentions_new=mentions_new,
                      restaurants_scored=scored, note=note)

    write_json(PROCESSED / "mentions.json", mentions)
    write_json(PROCESSED / "scores.json", result)
    excluded = Counter((m["excluded_reason"] or "").split(" (")[0] for m in mentions if m["excluded_reason"])
    used = sum(1 for m in mentions if not m["excluded_reason"])
    print(f"[ingest] mentions used for scoring: {used}; excluded: {dict(excluded)}")
    print(f"[ingest] {mentions_new} new mentions this run; {scored} restaurants have an overall score")
    print(f"[ingest] saved to {db.DB_PATH}")
    return {"run_id": run_id, "docs_new": docs_new, "mentions_new": mentions_new, "scored": scored}
