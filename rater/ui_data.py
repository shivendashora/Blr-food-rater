"""Read-only data access for the Streamlit UI (app.py). The UI never calls an API."""
from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timezone

import pandas as pd

from rater.db import DB_PATH as LOCAL_DB
from rater.snapshot import SNAPSHOT_PATH

# Local database if the pipeline has run here; otherwise the committed snapshot.
DB_PATH = LOCAL_DB if LOCAL_DB.exists() else SNAPSHOT_PATH


def using_snapshot() -> bool:
    return DB_PATH == SNAPSHOT_PATH

DIMS = ["taste", "value", "quality", "service", "ambience"]
ALL_DIMS = DIMS + ["overall"]
CONF_ORDER = {"insufficient": 0, "low": 1, "medium": 2, "high": 3}
CONF_DOTS = {"high": "●●●", "medium": "●●○", "low": "●○○", "insufficient": "○○○"}


def _con() -> sqlite3.Connection:
    con = sqlite3.connect(f"file:{DB_PATH}?mode=ro", uri=True, timeout=10)
    con.row_factory = sqlite3.Row
    return con


def db_exists() -> bool:
    return DB_PATH.exists()


def latest_run() -> dict | None:
    """Cheap check the UI polls every 30 s."""
    if not DB_PATH.exists():
        return None
    with _con() as con:
        row = con.execute("SELECT * FROM runs WHERE finished_at IS NOT NULL "
                          "ORDER BY run_id DESC LIMIT 1").fetchone()
    return dict(row) if row else None


def mentions_added_since(run_id: int) -> int:
    with _con() as con:
        return con.execute("SELECT COUNT(*) FROM mentions WHERE first_seen_run > ?",
                           (run_id,)).fetchone()[0]


def load(run_id: int) -> dict:
    """Everything the UI shows, for one run (cache this by run_id)."""
    with _con() as con:
        rest = pd.read_sql_query(
            """SELECT r.id, r.name, r.amenity, r.cuisine, r.lat, r.lon, r.osm, s.detail
               FROM restaurants r LEFT JOIN scores s ON s.restaurant_id = r.id""", con)
        ments = pd.read_sql_query(
            """SELECT m.mention_id, m.restaurant_id, m.match_type, m.matched_alias, m.snippet,
                      m.language, m.annotation, m.excluded_reason, m.weight, m.author_capped, m.list_size, m.reddit_status, m.reddit_checked_at,
                      m.first_seen_run, d.source, d.kind, d.text, d.context, d.url,
                      d.created_at, d.score AS votes, d.doc_id
               FROM mentions m JOIN docs d USING (doc_id)""", con)
        runs = pd.read_sql_query("SELECT * FROM runs ORDER BY run_id DESC LIMIT 10", con)
        meta = con.execute("SELECT value FROM meta WHERE key = 'score_settings'").fetchone()
    meta = json.loads(meta[0]) if meta else {}

    rest["detail"] = rest["detail"].apply(lambda s: json.loads(s) if s else {})
    rows = []
    for _, r in rest.iterrows():
        d = r["detail"] or {}
        dims = d.get("dimensions", {})
        o = dims.get("overall", {})
        row = {"id": r["id"], "name": r["name"], "amenity": r["amenity"] or "",
               "cuisine": (r["cuisine"] or "").replace(";", ", ").replace("_", " "),
               "osm": r["osm"], "overall": d.get("overall"),
               "overall_provisional": d.get("overall_provisional"),
               "overall_lower": d.get("overall_lower"), "interval": o.get("interval"),
               "confidence": d.get("confidence", "insufficient"),
               "used": d.get("mentions_used", 0), "total": d.get("mentions_total", 0),
               "consistency": d.get("consistency"), "recent": d.get("recent_overall_10"),
               "detail": d}
        for k in DIMS:
            row[k] = (dims.get(k) or {}).get("score")
        rows.append(row)
    table = pd.DataFrame(rows)
    table["conf_rank"] = table["confidence"].map(CONF_ORDER).fillna(0)

    ments["annotation"] = ments["annotation"].apply(lambda s: json.loads(s) if s else {})
    ments["created"] = pd.to_datetime(ments["created_at"], utc=True, errors="coerce")
    return {"table": table, "mentions": ments, "runs": runs,
            "prior": meta.get("prior", {}), "settings": meta.get("settings", {})}


def local_time(iso) -> str:
    if not isinstance(iso, str) or not iso:      # None / NaN from empty database cells
        return "—"
    dt = datetime.fromisoformat(iso)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone().strftime("%d %b %Y, %H:%M")
