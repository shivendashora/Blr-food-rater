"""Print collected raw documents so a human can check what was fetched."""
from __future__ import annotations

from collections import Counter

import yaml

from rater.config import RAW, RESTAURANTS_FILE, read_json


def show_places(n: int) -> None:
    items = yaml.safe_load(RESTAURANTS_FILE.read_text(encoding="utf-8")) or []
    print("=" * 78)
    print(f"RESTAURANT LIST  ({RESTAURANTS_FILE})")
    print(f"Total: {len(items)}   by type: {dict(Counter(r.get('amenity', '?') for r in items))}")
    print("=" * 78)
    for r in items[:n]:
        print(f"  {r['name'][:34]:34s} {r.get('amenity', ''):11s} {str(r.get('cuisine', ''))[:16]:16s}"
              f" aliases={r['aliases']} ambiguous={r['ambiguous']}")
    print(f"(showing {min(n, len(items))} of {len(items)})")


def show(source: str = "reddit", n: int = 10) -> None:
    if source == "places":
        return show_places(n)
    if source == "matches":
        return show_matches(n)
    if source == "audit":
        return show_audit()
    path = RAW / f"{source}.json"
    docs = read_json(path, None)
    if docs is None:
        print(f"No file at {path}. Run the collector first.")
        return
    print("=" * 78)
    print(f"{source.upper()} RAW DATA  ({path})")
    print(f"Total documents: {len(docs)}   by kind: {dict(Counter(d['kind'] for d in docs))}")
    dates = sorted(d["created_at"] for d in docs if d.get("created_at"))
    if dates:
        print(f"Date range: {dates[0][:10]} -> {dates[-1][:10]}")
    print("=" * 78)
    for d in sorted(docs, key=lambda d: -(d.get("score") or 0))[:n]:
        text = " ".join((d["text"] or "").split())
        print(f"\n[{d['kind']}] score={d.get('score')}  {d['created_at'][:10]}  by u/{d.get('author')}")
        if d.get("context"):
            print(f"  context: {d['context'][:100]}")
        print(f"  text   : {text[:300]}{'…' if len(text) > 300 else ''}")
        print(f"  link   : {d['url']}")
    print(f"\n(showing top {min(n, len(docs))} of {len(docs)} by score)")


def show_matches(n: int = 25) -> None:
    """Which restaurants the raw Reddit docs name, and through which alias."""
    from collections import defaultdict

    from rater.config import load_restaurants
    from rater.match import Matcher
    docs = read_json(RAW / "reddit.json", []) or []
    rs = load_restaurants()
    names = {r["id"]: r["name"] for r in rs}
    m = Matcher(rs)
    per, types, ex = Counter(), Counter(), defaultdict(list)
    hit_docs = 0
    for d in docs:
        hits = m.match(d["text"])
        hit_docs += bool(hits)
        for rid, h in hits.items():
            per[rid] += 1
            types[h["match_type"]] += 1
            if not ex[rid]:
                ex[rid] = [h["alias"], h["match_type"], " ".join(d["text"].split()), d["url"]]
    print("=" * 78)
    print(f"RESTAURANT MATCHES IN REDDIT DATA: {hit_docs} of {len(docs)} docs name a restaurant "
          f"from the list; {len(per)} restaurants found")
    print(f"match types: {dict(types)}   (ambiguous/fuzzy = needs LLM confirmation)")
    print("=" * 78)
    for rid, k in per.most_common(n):
        alias, kind, text, url = ex[rid]
        i = text.lower().find(alias.split()[0])
        s = text[max(0, i - 60): i + 90] if i >= 0 else text[:150]
        print(f"\n{k:3d}x {names[rid]}  [matched '{alias}' as {kind}]")
        print(f"      …{s}…")
        print(f"      {url}")


def _around(text: str, phrase: str, before: int = 70, after: int = 80) -> str:
    import re
    t = " ".join((text or "").split())
    low = re.sub(r"[^\w\s]", " ", t.lower().replace("'", "").replace("’", ""))
    i = low.find(phrase.split()[0]) if phrase else -1
    return t[max(0, i - before): i + after] if i >= 0 else t[:150]


def show_audit() -> None:
    """Every restaurant match in the Reddit data, for a human to check one by one."""
    from rater.config import load_restaurants
    from rater.match import Matcher
    docs = read_json(RAW / "reddit.json", []) or []
    rs = load_restaurants()
    names = {r["id"]: r["name"] for r in rs}
    m = Matcher(rs)
    kept, dropped = [], []
    for d in docs:
        for rid, h in m.match(d["text"]).items():
            kept.append((names[rid], h, d))
        for rid, h in m.last_dropped.items():
            dropped.append((names[rid], h, d))
    types = Counter(h["match_type"] for _, h, _ in kept)
    print("=" * 78)
    print(f"MATCH AUDIT: {len(kept)} restaurant matches kept in {len(docs)} docs   {dict(types)}")
    print(f"             {len(dropped)} dropped: {dict(Counter(h['reason'].split(' (')[0] for _, h, _ in dropped))}")
    print("=" * 78)
    for i, (name, h, d) in enumerate(kept, 1):
        a = h.get("seen_as") or h["alias"]
        print(f"{i:3d}. {name[:24]:24s} [{h['match_type'][:5]:5s} '{a}'] …{_around(d['text'], a)}…")
    print("\n--- DROPPED: name followed by another locality ---")
    for i, (name, h, d) in enumerate(dropped, 1):
        a = h.get("seen_as") or h["alias"]
        print(f"{i:3d}. {name[:24]:24s} [{h['reason']}] …{_around(d['text'], a, 40, 70)}…")


def show_db(n: int = 15) -> None:
    """What is in data/rater.db: table counts, recent runs, top restaurants."""
    import json as _json

    from rater import db
    with db.connect() as con:
        print("=" * 78)
        print(f"DATABASE {db.DB_PATH}")
        for t in ("restaurants", "docs", "mentions", "scores", "runs"):
            print(f"  {t:12s} {con.execute(f'SELECT COUNT(*) FROM {t}').fetchone()[0]:6d} rows")
        print("\nRecent runs:")
        for r in con.execute("SELECT * FROM runs ORDER BY run_id DESC LIMIT 5"):
            print(f"  run {r['run_id']:3d}  {r['started_at'][:19]}  {r['annotator']:10s} "
                  f"docs {r['docs_total']} (+{r['docs_new']})  mentions {r['mentions_total']} "
                  f"(+{r['mentions_new']})  scored {r['restaurants_scored']}")
        print(f"\nTop {n} restaurants by overall score (only those with enough evidence):")
        rows = con.execute("""SELECT s.*, r.name FROM scores s JOIN restaurants r ON r.id = s.restaurant_id
                              WHERE s.overall IS NOT NULL ORDER BY s.overall DESC LIMIT ?""", (n,))
        for r in rows:
            d = _json.loads(r["detail"])
            dims = "  ".join(f"{k[:5]} {v['score'] if v.get('score') is not None else '-':>4}"
                             for k, v in d["dimensions"].items() if k != "overall")
            print(f"  {r['name'][:26]:26s} {r['overall']:4.1f} ±{d['dimensions']['overall']['interval']:<4} "
                  f"{r['confidence']:7s} used {r['mentions_used']:3d}/{r['mentions_total']:<3d} {dims}")
        print("\nMost-mentioned restaurants WITHOUT a score yet (fewer than 3 usable mentions):")
        rows = con.execute("""SELECT r.name, s.mentions_total, s.mentions_used FROM scores s
                              JOIN restaurants r ON r.id = s.restaurant_id
                              WHERE s.overall IS NULL AND s.mentions_total > 0
                              ORDER BY s.mentions_total DESC LIMIT 8""")
        print("  " + ", ".join(f"{r['name']} ({r['mentions_used']}/{r['mentions_total']})" for r in rows))
