"""HSR Layout Restaurant Rater: Streamlit UI on data/rater.db.

    streamlit run app.py

Page 1: restaurant list with scores, intervals and confidence.
Page 2 (?r=<id>): one restaurant: aspect chart, evidence quotes with links,
excluded mentions with reasons. Every 30 s the page checks the database's `runs`
table and reloads only when a new ingest has finished.
"""
from __future__ import annotations

import altair as alt
import pandas as pd
import streamlit as st

from rater import ui_data as U

st.set_page_config(page_title="HSR Restaurant Rater", page_icon="🍽", layout="wide")
BLUE, GREY, INK_2 = "#257de0", "#666666", "#666666"     # dataviz reference palette, slot 1
SITE = {"reddit": "Reddit", "youtube": "YouTube", "instagram": "Instagram"}
DIM_LABEL = {"taste": "Taste", "value": "Value for money", "quality": "Quality & hygiene",
             "service": "Service", "ambience": "Ambience", "overall": "Overall"}


# ---------------------------------------------------------------- data + live updates
run = U.latest_run()
if run is None:
    st.error("No data yet. Run `python -m rater.cli ingest` first.")
    st.stop()


@st.cache_data(show_spinner="Loading ratings…")
def load(run_id: int) -> dict:
    return U.load(run_id)


data = load(run["run_id"])
T, M = data["table"], data["mentions"]

seen = st.session_state.setdefault("seen_run", run["run_id"])
if run["run_id"] != seen:
    added = U.mentions_added_since(seen)
    st.session_state.seen_run = run["run_id"]
    st.toast(f"New data: {added} new mention{'s' if added != 1 else ''} since your last view"
             if added else "Ratings refreshed (no new mentions)", icon="🔄")


@st.fragment(run_every="30s")
def watch_for_new_data() -> None:
    latest = U.latest_run()
    if latest and latest["run_id"] != st.session_state.seen_run:
        st.rerun(scope="app")
    st.caption(f"🟢 Live: checks for new data every 30 s · last update "
               f"{U.local_time(run['finished_at'])}")


def fmt(v, nd=1) -> str:
    return "—" if v is None or pd.isna(v) else f"{v:.{nd}f}"


# ---------------------------------------------------------------- page 1: list
def list_page() -> None:
    sources = " and ".join(SITE.get(x, x) for x in sorted(M["source"].unique()))
    st.title("🍽 HSR Layout Restaurant Rater")
    st.caption(f"What people say on {sources} about restaurants within 2 km of HSR Layout, "
               f"Bengaluru · {len(T)} restaurants · {len(M)} mentions found, "
               f"{int((M['excluded_reason'].isna()).sum())} used · scored by {run['annotator']}")
    watch_for_new_data()
    if U.using_snapshot():
        st.info(f"Showing the shared snapshot from {U.local_time(run['finished_at'])} (no local "
                f"database yet). Quotes are shortened and author names removed. Run the pipeline "
                f"(see COMMANDS.md) for fresh data.", icon="📦")
    rd = M[M["source"] == "reddit"]
    used_rd = rd[rd["excluded_reason"].isna()]
    gone = rd["reddit_status"].isin(["author_deleted", "mod_removed", "removed"]).sum()
    st.caption(f"Reddit check: {int((used_rd['reddit_status'] == 'live').sum())} of {len(used_rd)} "
               f"quotes used are confirmed still on Reddit · "
               f"{int((used_rd['reddit_status'] == 'post_removed').sum())} under a removed post · "
               f"{int((used_rd['reddit_status'] == 'unchecked').sum())} not yet checked · "
               f"{int(gone)} excluded as deleted/removed")

    with st.sidebar:
        st.header("Filters")
        q = st.text_input("Search restaurant")
        show_all = st.toggle("Include places without enough evidence", value=False)
        min_conf = st.select_slider("Minimum confidence", ["low", "medium", "high"], value="low")
        sort = st.selectbox("Sort by", ["Overall score", "Conservative (score − interval)",
                                        "Most mentions", *[DIM_LABEL[d] for d in U.DIMS]])
        st.caption("●●● high  ●●○ medium  ●○○ low  ○○○ not enough evidence\n\n"
                   "— = not enough mentions about that aspect")

    df = T.copy()
    if not show_all:
        df = df[df["overall"].notna() & (df["conf_rank"] >= U.CONF_ORDER[min_conf])]
    else:
        df = df[df["total"] > 0]
    if q:
        df = df[df["name"].str.contains(q, case=False, regex=False)]
    key = {"Overall score": "overall", "Conservative (score − interval)": "overall_lower",
           "Most mentions": "used", **{DIM_LABEL[d]: d for d in U.DIMS}}[sort]
    df = df.sort_values([key, "used"], ascending=False, na_position="last")

    short = {d: DIM_LABEL[d].split(" ")[0] for d in U.DIMS}
    view = pd.DataFrame({
        "Restaurant": df["name"], "Overall": df["overall"],
        "±": df["interval"].map(lambda v: f"± {v:.1f}" if pd.notna(v) else ""),
        "Confidence": df["confidence"].map(U.CONF_DOTS),
        "Mentions": df.apply(lambda r: f"{r['used']} of {r['total']}", axis=1),
        **{short[d]: df[d] for d in U.DIMS},
        "Cuisine": df["cuisine"]})
    score_col = lambda label, help_, w: st.column_config.ProgressColumn(
        label, min_value=0, max_value=10, format="%.1f", help=help_, width=w)
    st.write(f"**{len(df)} restaurants** · click a row to see the evidence")
    event = st.dataframe(
        view, hide_index=True, width="stretch", height=min(35 * len(view) + 40, 940),
        on_select="rerun", selection_mode="single-row",
        column_config={
            "Restaurant": st.column_config.TextColumn("Restaurant", width="medium"),
            "Overall": score_col("Overall", "0–10, pulled towards the HSR average when there "
                                            "are few mentions", "small"),
            "±": st.column_config.TextColumn("±", help="95% uncertainty of Overall", width=60),
            "Confidence": st.column_config.TextColumn("Confidence", width=90,
                                                      help="●●● high ●●○ medium ●○○ low"),
            "Mentions": st.column_config.TextColumn("Mentions", width=80,
                                                    help="mentions used for the score, of all found"),
            **{short[d]: score_col(short[d], DIM_LABEL[d], 100) for d in U.DIMS},
            "Cuisine": st.column_config.TextColumn("Cuisine", width="small")})
    if event.selection.rows:
        st.query_params["r"] = df.iloc[event.selection.rows[0]]["id"]
        st.rerun()

    with st.expander("How the scores work"):
        st.markdown(HOW_IT_WORKS)


# ---------------------------------------------------------------- page 2: detail
def reddit_marker(m: pd.Series, date: str) -> str:
    """One line saying what we know about this item on Reddit today."""
    st_, when = m.get("reddit_status") or "", m.get("reddit_checked_at")
    checked = U.local_time(when)[:11] if isinstance(when, str) and when else ""
    site = SITE.get(str(m["source"]), str(m["source"]))
    if st_ == "live":
        return f"🟢 Checked on {site} {checked}: still live · posted {date}"
    if st_ == "post_removed":
        return (f"🟡 The post was removed by Reddit moderators; this comment is still visible under it "
                f"· posted {date}")
    if st_ == "unchecked":
        return (f"⚪ Not yet checked on {site}: archived copy from {date}; the original may since "
                f"have been deleted")
    return f"Archived copy from {date}"


def evidence_card(m: pd.Series, dim: str) -> None:
    a = m["annotation"]
    v = a.get(dim)
    sign = {True: "➕ positive", False: "➖ negative"}.get(v > 0 if v else None, "• neutral")
    quote = a.get("evidence") if a.get("evidence_verified") else None
    text = quote or " ".join(str(m["snippet"] or m["text"]).split())[:300]
    badges = []
    if m["language"] == "code-mixed":
        badges.append("🗣 code-mixed")
    if a.get("is_sarcastic"):
        badges.append("🙃 sarcasm")
    if m["match_type"] in ("fuzzy", "ambiguous", "context"):
        badges.append(f"🔎 {m['match_type']} match")
    if m["author_capped"]:
        badges.append("⚖ author capped")
    if m.get("list_size"):
        badges.append(f"📋 list of {m['list_size']} places (counts 1/{m['list_size']})")
    where = (m["context"] or "")[:60]
    date = m["created"].strftime("%b %Y") if pd.notna(m["created"]) else ""
    site = SITE.get(str(m["source"]), str(m["source"]))
    meta = [f"{site} {m['kind']}", where, f"▲{m['votes']}", f"[open on {site} ↗]({m['url']})", *badges]
    with st.container(border=True):
        st.markdown(f"**{sign}** ({v:+d}) · “{text}”" if v is not None else f"“{text}”")
        st.caption(" · ".join(x for x in meta if x))
        st.caption(reddit_marker(m, date))
        if a.get("reasoning"):
            st.caption(f"Model: {a['reasoning']}")


def dimension_chart(detail: dict, prior: dict) -> alt.Chart:
    rows = []
    for d in U.ALL_DIMS:
        x = (detail.get("dimensions") or {}).get(d) or {}
        if x.get("score") is not None:
            rows.append({"aspect": DIM_LABEL[d], "score": x["score"],
                         "lo": max(0, x["score"] - x["interval"]),
                         "hi": min(10, x["score"] + x["interval"]),
                         "avg": prior.get(d), "n": x["n"], "conf": x["confidence"]})
    df = pd.DataFrame(rows)
    order = [DIM_LABEL[d] for d in U.ALL_DIMS]
    y = alt.Y("aspect:N", sort=order, title=None, axis=alt.Axis(labelLimit=200))
    tip = [alt.Tooltip("aspect:N", title="Aspect"), alt.Tooltip("score:Q", title="Score"),
           alt.Tooltip("lo:Q", title="Interval from"), alt.Tooltip("hi:Q", title="Interval to"),
           alt.Tooltip("avg:Q", title="HSR average"), alt.Tooltip("n:Q", title="Mentions"),
           alt.Tooltip("conf:N", title="Confidence")]
    x = alt.X("score:Q", scale=alt.Scale(domain=[0, 10]), title="Score (0–10)",
              axis=alt.Axis(grid=True, gridColor="#efefef", tickCount=5))
    bars = alt.Chart(df).mark_bar(color=BLUE, size=14, cornerRadiusEnd=4).encode(y=y, x=x, tooltip=tip)
    whisk = alt.Chart(df).mark_rule(color="#666666", strokeWidth=2).encode(y=y, x="lo:Q", x2="hi:Q",
                                                                            tooltip=tip)
    avg = alt.Chart(df).mark_tick(color="#191919", thickness=3, size=26).encode(y=y, x="avg:Q", tooltip=tip)
    label = alt.Chart(df).mark_text(align="left", dx=6, dy=-11, color="#191919", fontSize=12).encode(
        y=y, x="hi:Q", text=alt.Text("score:Q", format=".1f"))
    return (bars + whisk + avg + label).properties(height=alt.Step(46)).configure_view(strokeWidth=0)


def detail_page(rid: str) -> None:
    hit = T[T["id"] == rid]
    if hit.empty:
        st.warning("That restaurant isn't in the list any more.")
        if st.button("← All restaurants"):
            st.query_params.clear(); st.rerun()
        return
    r = hit.iloc[0]
    d = r["detail"]
    ms = M[M["restaurant_id"] == rid]
    if st.button("← All restaurants"):
        st.query_params.clear(); st.rerun()
    st.title(r["name"])
    st.caption(f"{r['amenity'].replace('_', ' ')}{' · ' + r['cuisine'] if r['cuisine'] else ''} · "
               f"[map ↗]({r['osm']}) · confidence {U.CONF_DOTS[r['confidence']]} {r['confidence']}")
    watch_for_new_data()

    c = st.columns(4)
    if r["overall"] is not None and pd.notna(r["overall"]):
        c[0].metric("Overall", f"{r['overall']:.1f} ± {r['interval']:.1f}")
    else:
        c[0].metric("Overall", "not enough evidence",
                    help=f"Provisional {fmt(r['overall_provisional'])} from {r['used']} mention(s); "
                         "at least 3 are needed to show a score.")
    c[1].metric("Consistency", fmt(r["consistency"]), help="10 = everyone agrees (needs ≥ 5 mentions)")
    recent = r["recent"]
    delta = (recent - r["overall"]) if recent is not None and pd.notna(recent) and r["overall"] else None
    c[2].metric("Last 6 months", fmt(recent), delta=f"{delta:+.1f}" if delta else None,
                help="Average of mentions from the last 180 days (needs ≥ 3)")
    c[3].metric("Mentions used", f"{r['used']} of {r['total']}")
    excl = d.get("excluded") or {}
    srcs = d.get("sources") or {}
    st.caption(f"{r['total']} mentions found → {r['used']} used"
               + (" · excluded: " + " · ".join(f"{v} {k}" for k, v in excl.items()) if excl else "")
               + (" · sources: " + " · ".join(f"{k.capitalize()} {v}" for k, v in srcs.items()) if srcs else ""))

    if any((d.get("dimensions") or {}).get(x, {}).get("score") is not None for x in U.ALL_DIMS):
        st.subheader("Scores by aspect")
        st.caption("Blue bar = score · grey line = 95% uncertainty range · black tick = HSR average")
        st.altair_chart(dimension_chart(d, data["prior"]), width="stretch")

    st.subheader("Evidence")
    used = ms[ms["excluded_reason"].isna()].sort_values("weight", ascending=False)
    for dim in U.ALL_DIMS:
        x = (d.get("dimensions") or {}).get(dim) or {}
        if not x.get("n"):
            continue
        sc = f"{x['score']:.1f} ± {x['interval']:.1f}" if x.get("score") is not None else "no score yet"
        head = (f"{DIM_LABEL[dim]}: {sc} · {U.CONF_DOTS[x['confidence']]} · {x['n']} mention{'s' if x['n'] != 1 else ''} "
                f"({x['positive']}+ / {x['negative']}− / {x['neutral']} neutral)")
        with st.expander(head, expanded=(dim == "overall")):
            st.caption(x.get("explanation", ""))
            ev = used[used["annotation"].apply(lambda a: a.get(dim) is not None)]
            show = ev if st.toggle(f"Show all {len(ev)}", key=f"all_{dim}") else ev.head(5)
            for _, m in show.iterrows():
                evidence_card(m, dim)

    ex = ms[ms["excluded_reason"].notna()]
    if len(ex):
        with st.expander(f"Excluded mentions ({len(ex)}): check the filters"):
            reasons = ex["excluded_reason"].str.split(" (", regex=False).str[0]
            tabs = st.tabs([f"{k} ({v})" for k, v in reasons.value_counts().items()])
            for tab, reason in zip(tabs, reasons.value_counts().index):
                with tab:
                    for _, m in ex[reasons == reason].iterrows():
                        with st.container(border=True):
                            if m.get("reddit_status") in ("author_deleted", "mod_removed", "removed"):
                                st.markdown("*Text not shown: this was deleted or removed on Reddit.*")
                            else:
                                st.markdown(f"“{' '.join(str(m['snippet'] or m['text']).split())[:300]}”")
                            st.caption(f"⛔ {m['excluded_reason']} · [open on Reddit ↗]({m['url']})"
                                       + (f" · Model: {m['annotation'].get('reasoning')}"
                                          if m["annotation"].get("reasoning") else ""))

    with st.expander("How the scores work"):
        st.markdown(HOW_IT_WORKS)


HOW_IT_WORKS = """
* **Where the data comes from:** public Reddit posts and comments (r/bangalore, r/bengaluru,
  r/BangaloreFood) through free archive APIs; restaurants within 2 km of HSR Layout from OpenStreetMap.
* **Matching:** a mention is a text that names the restaurant (spelling variants and typos included).
  Ordinary words ("shift"), dish names ("litti chokha"), chains and other branches are filtered out.
* **Judging:** Gemini reads each mention and decides whether it is really about this restaurant, whether
  it is an ad, a first-hand visit or sarcastic, and scores taste, value, quality, service, ambience and
  overall from −2 to +2, quoting the words it relied on. Aspects that aren't mentioned stay empty.
* **Weighting:** first-hand visits, upvoted and recent posts count more; one person can't carry a
  restaurant (each author's weight is capped). A comment that lists 5 or more restaurants counts as
  one review shared between them, not a full review for each.
* **Archived copies and Reddit status:** quotes come from public Reddit archives, saved when the
  comment was posted. Each quote is marked with what we know about it on Reddit today:
  🟢 checked, still live · 🟡 its post was removed by moderators but the comment is still visible
  (kept) · ⚪ not yet checked (kept). Comments **deleted by their author** or **removed by
  moderators** are excluded and listed under "Excluded mentions" with that reason. Statuses come
  from `python -m rater.cli verify` (Reddit's official API) and `data/manual/removed_on_reddit.txt`.
* **Shrinkage:** with few mentions a score is pulled towards the HSR average (as if every place started
  with 5 average mentions), so three raves don't put a place at the top.
* **Confidence:** at least 3 usable mentions are needed to show a score; ●●● needs about 10.
  The ± is a 95% uncertainty range. *Conservative* sorting uses score − ±.
"""

rid = st.query_params.get("r")
if rid:
    detail_page(rid)
else:
    list_page()
