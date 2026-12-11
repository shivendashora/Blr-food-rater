"""SQLite storage: one file (data/rater.db), no server.

Tables
  restaurants  one row per place in the restaurant list
  docs         one row per collected post / comment / caption (first_seen_run = run that added it)
  mentions     one row per (doc, restaurant): match, flags, annotation, weight, exclusion
  scores       one row per restaurant: headline numbers + full score JSON
  runs         one row per ingest; the UI polls max(run_id) to notice new data

JSON-ish fields (lists, annotation, score detail) are stored as JSON text.
"""
from __future__ import annotations

import json
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone

from rater.config import DATA

DB_PATH = DATA / "rater.db"

SCHEMA = """
CREATE TABLE IF NOT EXISTS runs (
    run_id         INTEGER PRIMARY KEY AUTOINCREMENT,
    started_at     TEXT NOT NULL,
    finished_at    TEXT,
    annotator      TEXT,
    docs_total     INTEGER, docs_new INTEGER,
    mentions_total INTEGER, mentions_new INTEGER,
    restaurants_scored INTEGER,
    note           TEXT
);
CREATE TABLE IF NOT EXISTS restaurants (
    id TEXT PRIMARY KEY, name TEXT NOT NULL, amenity TEXT, cuisine TEXT,
    lat REAL, lon REAL, osm TEXT, aliases TEXT, ambiguous TEXT, also_listed_as TEXT
);
CREATE TABLE IF NOT EXISTS docs (
    doc_id TEXT PRIMARY KEY, source TEXT, kind TEXT, author TEXT, text TEXT, context TEXT,
    url TEXT, created_at TEXT, score INTEGER, owner_restaurant_id TEXT,
    context_restaurant_id TEXT, first_seen_run INTEGER
);
CREATE TABLE IF NOT EXISTS mentions (
    mention_id TEXT PRIMARY KEY, doc_id TEXT, restaurant_id TEXT, match_type TEXT,
    matched_alias TEXT, other_restaurants TEXT, snippet TEXT, promo_rules TEXT,
    language TEXT, duplicate_of TEXT, annotation TEXT, annotator TEXT,
    excluded_reason TEXT, weight REAL, author_capped INTEGER, first_seen_run INTEGER,
    list_size INTEGER DEFAULT 0, reddit_status TEXT, reddit_checked_at TEXT
);
CREATE INDEX IF NOT EXISTS mentions_by_restaurant ON mentions(restaurant_id);
CREATE TABLE IF NOT EXISTS scores (
    restaurant_id TEXT PRIMARY KEY, run_id INTEGER, overall REAL, overall_provisional REAL,
    overall_lower REAL, confidence TEXT, mentions_total INTEGER, mentions_used INTEGER,
    detail TEXT
);
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT);
"""


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


@contextmanager
def connect(path=None):
    path = path or DB_PATH
    path.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(path, timeout=30)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA journal_mode=WAL")      # the UI can read while ingest writes
    con.executescript(SCHEMA)
    cols = {r[1] for r in con.execute("PRAGMA table_info(mentions)")}
    for col, typ in (("list_size", "INTEGER DEFAULT 0"), ("reddit_status", "TEXT"),
                     ("reddit_checked_at", "TEXT")):
        if col not in cols:                          # older databases
            con.execute(f"ALTER TABLE mentions ADD COLUMN {col} {typ}")
    try:
        yield con
        con.commit()
    finally:
        con.close()


def _j(x) -> str:
    return json.dumps(x, ensure_ascii=False, default=str)


def start_run(con, annotator: str) -> int:
    cur = con.execute("INSERT INTO runs (started_at, annotator) VALUES (?, ?)", (now(), annotator))
    return cur.lastrowid


def finish_run(con, run_id: int, **counts) -> None:
    cols = ", ".join(f"{k} = ?" for k in counts)
    con.execute(f"UPDATE runs SET finished_at = ?, {cols} WHERE run_id = ?",
                (now(), *counts.values(), run_id))


def upsert_restaurants(con, restaurants: list[dict]) -> None:
    con.executemany(
        """INSERT INTO restaurants (id, name, amenity, cuisine, lat, lon, osm, aliases, ambiguous,
                                    also_listed_as)
           VALUES (?,?,?,?,?,?,?,?,?,?)
           ON CONFLICT(id) DO UPDATE SET name=excluded.name, amenity=excluded.amenity,
             cuisine=excluded.cuisine, lat=excluded.lat, lon=excluded.lon, osm=excluded.osm,
             aliases=excluded.aliases, ambiguous=excluded.ambiguous,
             also_listed_as=excluded.also_listed_as""",
        [(r["id"], r["name"], r.get("amenity"), r.get("cuisine"), r.get("lat"), r.get("lon"),
          r.get("osm"), _j(r.get("aliases", [])), _j(r.get("ambiguous", [])),
          _j(r.get("also_listed_as", []))) for r in restaurants])
    ids = [r["id"] for r in restaurants]
    con.execute(f"DELETE FROM restaurants WHERE id NOT IN ({','.join('?' * len(ids))})", ids)


def upsert_docs(con, docs: list[dict], run_id: int) -> int:
    """Insert new docs (tagged with this run), refresh votes/context of known ones. Returns #new."""
    known = {r[0] for r in con.execute("SELECT doc_id FROM docs")}
    con.executemany(
        """INSERT INTO docs (doc_id, source, kind, author, text, context, url, created_at, score,
                             owner_restaurant_id, context_restaurant_id, first_seen_run)
           VALUES (?,?,?,?,?,?,?,?,?,?,?,?)
           ON CONFLICT(doc_id) DO UPDATE SET score=excluded.score, text=excluded.text,
             context=excluded.context, context_restaurant_id=excluded.context_restaurant_id,
             url=excluded.url""",
        [(d["doc_id"], d.get("source"), d.get("kind"), d.get("author"), d.get("text"),
          d.get("context"), d.get("url"), d.get("created_at"), d.get("score"),
          d.get("owner_restaurant_id"), d.get("context_restaurant_id"), run_id) for d in docs])
    # Docs no longer in the raw data (e.g. now known to be deleted) leave the database too.
    current = {d["doc_id"] for d in docs}
    gone = [k for k in known if k not in current]
    con.executemany("DELETE FROM docs WHERE doc_id = ?", [(k,) for k in gone])
    if gone:
        print(f"[ingest] removed {len(gone)} doc(s) no longer in the raw data")
    return sum(1 for d in docs if d["doc_id"] not in known)


def replace_mentions(con, mentions: list[dict], run_id: int) -> int:
    """Store the full current set of mentions; keep first_seen_run for ones seen before."""
    first_seen = {r[0]: r[1] for r in con.execute("SELECT mention_id, first_seen_run FROM mentions")}
    con.execute("DELETE FROM mentions")
    rows = []
    for m in mentions:
        a = m.get("annotation") or {}
        rows.append((m["mention_id"], m["doc_id"], m["restaurant_id"], m.get("match_type"),
                     m.get("matched_alias"), _j(m.get("other_restaurants", [])), m.get("snippet"),
                     _j(m.get("promo_rules", [])), m.get("language"), m.get("duplicate_of"),
                     _j(a), a.get("annotator", ""), m.get("excluded_reason"), m.get("weight"),
                     int(bool(m.get("author_capped"))), first_seen.get(m["mention_id"], run_id),
                     int(m.get("list_size") or 0), m.get("reddit_status"), m.get("reddit_checked_at")))
    con.executemany("INSERT INTO mentions (mention_id, doc_id, restaurant_id, match_type, matched_alias, "
                    "other_restaurants, snippet, promo_rules, language, duplicate_of, annotation, annotator, "
                    "excluded_reason, weight, author_capped, first_seen_run, list_size, reddit_status, "
                    "reddit_checked_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)", rows)
    return sum(1 for m in mentions if m["mention_id"] not in first_seen)


def replace_scores(con, result: dict, run_id: int) -> None:
    con.execute("DELETE FROM scores")
    con.executemany(
        "INSERT INTO scores VALUES (?,?,?,?,?,?,?,?,?)",
        [(rid, run_id, r.get("overall"), r.get("overall_provisional"), r.get("overall_lower"),
          r.get("confidence"), r.get("mentions_total"), r.get("mentions_used"), _j(r))
         for rid, r in result["restaurants"].items()])
    con.execute("INSERT INTO meta VALUES ('score_settings', ?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                (_j({"prior": result.get("prior"), "settings": result.get("settings"),
                     "generated_at": result.get("generated_at")}),))


def latest_run(con) -> dict | None:
    row = con.execute("SELECT * FROM runs WHERE finished_at IS NOT NULL "
                      "ORDER BY run_id DESC LIMIT 1").fetchone()
    return dict(row) if row else None
