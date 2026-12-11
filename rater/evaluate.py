"""How do we know the scores are right? Three checks.

1. Hand labels (the main check). `make-labels` samples ~100 mentions into a CSV,
   over-sampling the hard cases (ambiguous names, fuzzy matches, code-mixed text,
   Instagram). The model's answers are NOT in the sheet, so the labeller is not
   anchored. Fill the gold_* columns, save as data/eval/labels.csv, run `eval`.
   We report, for the LLM and for the lexicon baseline side by side:
     - restaurant matching precision/recall (gold_about)
     - promotional-post precision/recall
     - sarcasm recall
     - per-dimension polarity accuracy and Cohen's kappa, overall and on the
       code-mixed and sarcastic subsets
2. External yardstick: Spearman rank correlation between our overall score and the
   Google Maps rating (never used in scoring). Expect a moderate positive value, not
   1.0: Google stars and Reddit opinion measure different crowds.
3. Stability: re-run annotation with a second free model (e.g. Groq) into a separate
   cache and compare; scores that flip between models are not trustworthy.
"""
from __future__ import annotations

import csv
import random

from rater import lexicon
from rater.config import DIMENSIONS, EVAL, PROCESSED, RAW, read_json

GOLD_DIMS = DIMENSIONS + ["overall"]


def make_labels(n: int = 100, seed: int = 7) -> None:
    mentions = read_json(PROCESSED / "mentions.json") or []
    if not mentions:
        raise SystemExit("Run extract first.")
    rnd = random.Random(seed)
    hard = [m for m in mentions if m["match_type"] in ("ambiguous", "fuzzy")
            or m.get("language") == "code-mixed" or m["source"] == "instagram"]
    easy = [m for m in mentions if m not in hard]
    rnd.shuffle(hard)
    rnd.shuffle(easy)
    sample = hard[: n // 2] + easy[: n - min(len(hard), n // 2)]
    sample = sample[:n]
    EVAL.mkdir(parents=True, exist_ok=True)
    path = EVAL / "to_label.csv"
    cols = ["mention_id", "restaurant_id", "source", "kind", "text", "context", "url",
            "gold_about", "gold_promotional", "gold_sarcastic", *[f"gold_{d}" for d in GOLD_DIMS]]
    with open(path, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=cols)
        w.writeheader()
        for m in sample:
            w.writerow({"mention_id": m["mention_id"], "restaurant_id": m["restaurant_id"],
                        "source": m["source"], "kind": m["kind"], "text": m["text"][:800],
                        "context": (m.get("context") or "")[:200], "url": m["url"]})
    print(f"[eval] wrote {len(sample)} rows to {path}\n"
          "  Fill gold_about/promotional/sarcastic with 1 or 0 and each gold_<dimension> with\n"
          "  -2..2 (blank = not mentioned). Save as data/eval/labels.csv, then run `eval`.")


def _int(x):
    x = (x or "").strip()
    return None if x == "" else int(float(x))


def _sign(v):
    return None if v is None else (v > 0) - (v < 0)


def _kappa(a: list[int], b: list[int]) -> float | None:
    if len(a) < 5:
        return None
    try:
        from sklearn.metrics import cohen_kappa_score
        return round(float(cohen_kappa_score(a, b)), 2)
    except Exception:
        return None


def _prf(pairs):
    tp = sum(1 for g, p in pairs if g and p)
    fp = sum(1 for g, p in pairs if not g and p)
    fn = sum(1 for g, p in pairs if g and not p)
    prec = tp / (tp + fp) if tp + fp else None
    rec = tp / (tp + fn) if tp + fn else None
    return {"precision": round(prec, 2) if prec is not None else None,
            "recall": round(rec, 2) if rec is not None else None, "support": tp + fn}


def _polarity(rows, key):
    out = {}
    for d in GOLD_DIMS:
        g, p = [], []
        for gold, ann in rows:
            gv = _int(gold.get(f"gold_{d}"))
            if gv is None:
                continue
            g.append(_sign(gv))
            p.append(_sign(ann.get(d)) if ann.get(d) is not None else 9)   # 9 = missed
        if g:
            acc = sum(x == y for x, y in zip(g, p)) / len(g)
            out[d] = {"n": len(g), "accuracy": round(acc, 2), "kappa": _kappa(g, p)}
    return out


def evaluate() -> dict:
    path = EVAL / "labels.csv"
    if not path.exists():
        raise SystemExit(f"No {path}. Run `make-labels`, fill it in, save as labels.csv.")
    by_id = {m["mention_id"]: m for m in (read_json(PROCESSED / "mentions.json") or [])}
    gold_rows = [r for r in csv.DictReader(open(path, encoding="utf-8")) if r["mention_id"] in by_id]
    report = {"n_labelled": len(gold_rows)}
    for name, get_ann in (("llm", lambda m: m["annotation"]),
                          ("lexicon_baseline", lambda m: lexicon.annotate(m))):
        rows = [(g, get_ann(by_id[g["mention_id"]])) for g in gold_rows]
        sec = {
            "matching": _prf([(_int(g["gold_about"]) == 1, a.get("about_restaurant", True))
                              for g, a in rows if _int(g["gold_about"]) is not None]),
            "promotional": _prf([(_int(g["gold_promotional"]) == 1,
                                  a.get("is_promotional") or bool(by_id[g["mention_id"]].get("promo_rules")))
                                 for g, a in rows if _int(g["gold_promotional"]) is not None]),
            "sarcasm": _prf([(_int(g["gold_sarcastic"]) == 1, a.get("is_sarcastic"))
                             for g, a in rows if _int(g["gold_sarcastic"]) is not None]),
            "polarity_all": _polarity(rows, "all"),
            "polarity_code_mixed": _polarity(
                [(g, a) for g, a in rows if by_id[g["mention_id"]].get("language") == "code-mixed"], "cm"),
            "polarity_sarcastic": _polarity(
                [(g, a) for g, a in rows if _int(g.get("gold_sarcastic")) == 1], "sarc"),
        }
        report[name] = sec

    scores = (read_json(PROCESSED / "scores.json") or {}).get("restaurants", {})
    google = read_json(RAW / "google_places.json", {}) or {}
    pairs = [(scores[k]["overall_provisional"], v["rating"]) for k, v in google.items()
             if k in scores and v.get("rating") and scores[k].get("overall_provisional") is not None]
    if len(pairs) >= 5:
        from scipy.stats import spearmanr
        rho, p = spearmanr([a for a, _ in pairs], [b for _, b in pairs])
        report["google_spearman"] = {"rho": round(float(rho), 2), "p_value": round(float(p), 3),
                                     "n": len(pairs)}
    from rater.config import write_json
    write_json(EVAL / "report.json", report)
    _print(report)
    return report


def _print(rep: dict) -> None:
    print(f"\nLabelled mentions: {rep['n_labelled']}")
    for name in ("llm", "lexicon_baseline"):
        s = rep[name]
        print(f"\n== {name} ==")
        for k in ("matching", "promotional", "sarcasm"):
            print(f"  {k:12s} P={s[k]['precision']} R={s[k]['recall']} (n={s[k]['support']})")
        for subset in ("polarity_all", "polarity_code_mixed", "polarity_sarcastic"):
            cells = ", ".join(f"{d}: acc {v['accuracy']} k {v['kappa']} (n={v['n']})"
                              for d, v in s[subset].items())
            print(f"  {subset}: {cells or '-'}")
    if "google_spearman" in rep:
        g = rep["google_spearman"]
        print(f"\nSpearman vs Google rating: rho={g['rho']} p={g['p_value']} n={g['n']}")
