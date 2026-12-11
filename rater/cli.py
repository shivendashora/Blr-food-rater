"""Command line entry point.

    python -m rater.cli collect-places     # restaurant list for TARGET_AREA (OpenStreetMap)
    python -m rater.cli collect            # all collectors
    python -m rater.cli collect-reddit | collect-instagram | collect-google
    python -m rater.cli extract            # match -> clean -> annotate
    python -m rater.cli ingest             # everything -> SQLite data/rater.db (re-runnable)
    python -m rater.cli db [-n 15]         # what is in the database
    python -m rater.cli verify             # are evidence comments still online?
    python -m rater.cli snapshot           # small shareable copy of the results (snapshot/)
    python -m rater.cli score
    python -m rater.cli all                # collect + extract + score
    python -m rater.cli make-labels        # evaluation sheet
    python -m rater.cli eval
    python -m rater.cli demo               # offline: invented sample data + lexicon
    python -m rater.cli show [--source reddit] [-n 10]   # print collected raw data
    collect-reddit --quick                 # small validation run (1 subreddit, 3 queries)
    show --source places                   # print the restaurant list
"""
from __future__ import annotations

import argparse
import os
import shutil

from rater.config import RAW, ROOT


def main(argv=None):
    ap = argparse.ArgumentParser(prog="rater")
    ap.add_argument("command", choices=["collect-places", "collect-youtube", "collect", "collect-reddit", "collect-instagram",
                                        "collect-google", "extract", "score", "all",
                                        "make-labels", "eval", "demo", "show", "ingest", "db", "llm-sample", "verify", "snapshot"])
    ap.add_argument("-n", type=int, default=100, help="rows for make-labels / show")
    ap.add_argument("--only", help="collect a single restaurant id (quick check)")
    ap.add_argument("--source", default="reddit", help="places | reddit | youtube | instagram")
    ap.add_argument("--quick", action="store_true", help="small validation run")
    ap.add_argument("--fresh", action="store_true",
                    help="collect-reddit: replace saved data instead of merging into it")
    ap.add_argument("--after", help="collect-reddit: only posts after this date (YYYY-MM-DD)")
    ap.add_argument("--budget-min", type=float,
                    help="collect-reddit / collect-youtube: stop after this many minutes, saving what it has")
    ap.add_argument("--new-only", action="store_true",
                    help="collect-reddit: only posts since the last completed run (for refreshes)")
    args = ap.parse_args(argv)
    c = args.command

    if c == "collect-places":
        from rater.collect import places
        places.collect()
    if c in ("collect", "collect-reddit", "all"):
        from rater.collect import reddit
        reddit.collect(only=args.only, quick=args.quick, fresh=args.fresh,
                       new_only=args.new_only, after=args.after,
                       budget_min=args.budget_min)
    if c in ("collect", "collect-youtube", "all"):
        from rater.collect import youtube
        youtube.collect(budget_min=args.budget_min)
    if c in ("collect", "collect-instagram", "all"):
        from rater.collect import instagram
        instagram.collect()
    if c in ("collect", "collect-google", "all"):
        from rater.collect import google_places
        google_places.collect()
    if c == "demo":
        os.environ["LLM_PROVIDER"] = "lexicon"
        from rater import config
        config.RESTAURANTS_FILE = config.CITY_RESTAURANTS_FILE   # demo texts are city-wide
        RAW.mkdir(parents=True, exist_ok=True)
        shutil.copy(ROOT / "tests" / "fixtures" / "demo_docs.json", RAW / "reddit.json")
        (RAW / "instagram.json").write_text("[]", encoding="utf-8")
        print("[demo] copied invented sample documents (NOT real data) into", RAW)
    if c in ("extract", "all", "demo"):
        from rater import pipeline
        pipeline.extract()
    if c in ("score", "all", "demo"):
        from rater import pipeline
        pipeline.run_scoring()
    if c == "llm-sample":
        from rater import llm_sample
        llm_sample.run(args.n if args.n != 100 else 20)
    if c == "snapshot":
        from rater import snapshot
        snapshot.build()
    if c == "verify":
        from rater import verify
        from rater.config import PROCESSED, read_json
        ms = read_json(PROCESSED / "mentions.json", []) or []
        verify.verify(sorted({m["doc_id"] for m in ms if m["source"] in ("reddit", "youtube")}),
                      force=args.fresh)
    if c == "ingest":
        from rater import ingest
        ingest.ingest()
    if c == "db":
        from rater import show
        show.show_db(args.n)
    if c == "show":
        from rater import show
        show.show(args.source, args.n)
    if c == "make-labels":
        from rater import evaluate
        evaluate.make_labels(args.n)
    if c == "eval":
        from rater import evaluate
        evaluate.evaluate()


if __name__ == "__main__":
    main()
