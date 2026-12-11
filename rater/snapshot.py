"""Build snapshot/rater_snapshot.db: a small, shareable copy of the results.

    python -m rater.cli snapshot

The app uses it when there is no local database (e.g. right after `git clone`), so the
results can be browsed without API keys or a 2-3 hour collection run.

What it keeps:   restaurants, scores, explanations; for each mention its short quote
                 (verified evidence, else a <=300-char excerpt), link, date, votes,
                 source, match type, status, model verdict and exclusion reason.
What it drops:   author names, full comment texts, raw API replies, and everything
                 marked deleted or removed (by the author or by moderators).
"""
from __future__ import annotations

import json
import sqlite3

from rater import db
from rater.config import ROOT

SNAPSHOT_PATH = ROOT / "snapshot" / "rater_snapshot.db"
GONE = ("author_deleted", "mod_removed", "removed")
MAX_TEXT = 300


def _short(text: str | None, n: int = MAX_TEXT) -> str:
    t = " ".join((text or "").split())
    return t if len(t) <= n else t[: n - 1] + "…"


def build() -> dict:
    if not db.DB_PATH.exists():
        raise SystemExit("No local database. Run the pipeline (or `rater.cli ingest`) first.")
    SNAPSHOT_PATH.parent.mkdir(parents=True, exist_ok=True)
    if SNAPSHOT_PATH.exists():
        SNAPSHOT_PATH.unlink()

    src = sqlite3.connect(f"file:{db.DB_PATH}?mode=ro", uri=True)
    src.row_factory = sqlite3.Row
    out = sqlite3.connect(SNAPSHOT_PATH)
    out.executescript(db.SCHEMA)
    out.execute("ALTER TABLE mentions ADD COLUMN list_size INTEGER DEFAULT 0") \
        if "list_size" not in {r[1] for r in out.execute("PRAGMA table_info(mentions)")} else None
    for col in ("reddit_status", "reddit_checked_at"):
        if col not in {r[1] for r in out.execute("PRAGMA table_info(mentions)")}:
            out.execute(f"ALTER TABLE mentions ADD COLUMN {col} TEXT")

    # mentions: drop deleted/removed ones entirely; shorten text
    mentions = [dict(r) for r in src.execute("SELECT * FROM mentions")]
    kept = [m for m in mentions if (m.get("reddit_status") or "") not in GONE]
    cols = list(kept[0].keys()) if kept else []
    for m in kept:
        m["snippet"] = _short(m.get("snippet"))
        ann = json.loads(m.get("annotation") or "{}")
        ann["evidence"] = _short(ann.get("evidence"), 200)
        m["annotation"] = json.dumps(ann, ensure_ascii=False)
    out.executemany(f"INSERT INTO mentions ({','.join(cols)}) VALUES ({','.join('?' * len(cols))})",
                    [tuple(m[c] for c in cols) for m in kept])

    # docs: only those behind kept mentions; no author, short text
    snip = {}
    for m in kept:
        snip.setdefault(m["doc_id"], m["snippet"])
    docs = [dict(r) for r in src.execute("SELECT * FROM docs")]
    docs = [d for d in docs if d["doc_id"] in snip]
    for d in docs:
        d["author"] = ""
        d["text"] = snip[d["doc_id"]]
        d["context"] = _short(d.get("context"), 120)
    dcols = list(docs[0].keys()) if docs else []
    out.executemany(f"INSERT INTO docs ({','.join(dcols)}) VALUES ({','.join('?' * len(dcols))})",
                    [tuple(d[c] for c in dcols) for d in docs])

    # restaurants, scores, meta, latest run: as they are (no personal data)
    for table in ("restaurants", "scores", "meta"):
        rows = [tuple(r) for r in src.execute(f"SELECT * FROM {table}")]
        if rows:
            out.executemany(f"INSERT INTO {table} VALUES ({','.join('?' * len(rows[0]))})", rows)
    run = src.execute("SELECT * FROM runs WHERE finished_at IS NOT NULL ORDER BY run_id DESC LIMIT 1").fetchone()
    if run:
        out.execute(f"INSERT INTO runs VALUES ({','.join('?' * len(run))})", tuple(run))
    out.execute("INSERT INTO meta VALUES ('snapshot', ?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                (json.dumps({"built_at": db.now(), "from_run": run["run_id"] if run else None}),))
    out.commit()
    out.execute("PRAGMA journal_mode=DELETE")
    out.execute("VACUUM")
    out.close()
    src.close()
    size_kb = SNAPSHOT_PATH.stat().st_size // 1024
    res = {"mentions": len(kept), "dropped_deleted_or_removed": len(mentions) - len(kept),
           "docs": len(docs), "size_kb": size_kb}
    print(f"[snapshot] {SNAPSHOT_PATH} ({size_kb} KB): {res}")
    return res
