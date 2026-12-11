"""Mention annotation with a free LLM (Gemini free tier, Groq, or local Ollama).

One call annotates a batch of mentions and returns strict JSON. Every response is
cached on disk by (prompt version, model, mention), so re-runs cost nothing and the
results are reproducible. Set LLM_PROVIDER=lexicon to run with no model at all.

Providers (.env):
  LLM_PROVIDER=gemini   GEMINI_API_KEY=...  GEMINI_MODEL=<copy the exact free model id
                        from aistudio.google.com; default below>
  LLM_PROVIDER=openai   OPENAI_BASE_URL=https://api.groq.com/openai/v1  (Groq, free tier)
                        or http://localhost:11434/v1 (Ollama, fully local)
                        OPENAI_API_KEY=...  OPENAI_MODEL=...
  LLM_PROVIDER=lexicon  rule-based baseline, offline
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import time

import requests

from rater import lexicon
from rater.config import AREA_CITY, CACHE, DIMENSIONS, TARGET_AREA

PROMPT_VERSION = "v5"   # v5: recommendation lists count; dish-name targets
BATCH_SIZE = int(os.getenv("LLM_BATCH_SIZE", "12"))
MIN_INTERVAL = float(os.getenv("LLM_MIN_INTERVAL", "6"))   # free tiers are ~10 RPM

SYSTEM = """You annotate social-media mentions of Bangalore restaurants for a rating system.
Texts are informal and often mix English with romanised Kannada or Hindi
(e.g. "sakkath taste maga", "paisa vasool", "bekar service", "chennagilla", "ekdum mast").
Read them as a local would.

For EACH item you get: id, target restaurant, the text, and context (the parent post
title or caption it replies to). Judge the text ONLY with respect to the target
restaurant. If it compares several places, score only the target.

Return a JSON array, one object per item, with exactly these keys:
  "id": copy the item id
  "about_restaurant": true only if the text really refers to the target restaurant as a
      place to eat. false for homonyms (Nandini milk, MTR packaged mixes, the actor
      Nagarjuna, "empire" as a word) or passing references with no opinion ("near Toit").
      The target is the outlet in the area named in "target" (for example HSR Layout).
      If the text clearly means a different branch or city ("the one in Koramangala",
      "MTR Lalbagh"), set about_restaurant=false. If it doesn't say which branch, judge
      it as about the target.
      If the target's name is also a dish or food ("Litti Chokha corner", "Coffee Bean",
      "Donne Biryani House") and the text uses those words for the dish itself or names
      a different vendor for it ("litti chokha from Jai Mata Di foodzone"), set
      about_restaurant=false.
  "is_firsthand": true if the writer describes their own visit or order; false for
      questions, hearsay, or news.
  "is_promotional": true if it reads as an ad, paid/invited/collab post, offer, or is
      written by the restaurant.
  "is_sarcastic": true if the literal words mean the opposite of the intent
      ("great, only waited 90 minutes for a dosa").
  "taste", "value", "quality", "service", "ambience", "overall": integer from -2 to 2
      reflecting the writer's REAL intent (after undoing sarcasm), or null if the text
      says nothing about that aspect. value = price vs what you get. quality =
      freshness, hygiene, consistency. Do not infer aspects that are not mentioned;
      null is better than a guess. "overall" may be set even if no aspect is.
      Recommendations ARE opinions. If the writer lists the target under "my favourites",
      "go-to places", "must try", "best ...", or gives it as an answer to a question like
      "where should I eat X?" / "your favourite Y?", set overall=+1 (+2 when they say
      favourite / best / must try), and set taste=+1 if it is recommended for a dish.
      Treat every place in the same list the same way. Only a bare list with no
      positive or negative framing (e.g. a directory or "places near X: a, b, c") is no opinion.
  "evidence": the shortest exact quote (max 25 words) from the text that supports
      the scores, copied verbatim, or "" if there is none.
  "reasoning": one short sentence explaining the scores, mentioning sarcasm or
      code-mixed phrases if they mattered.
Output only the JSON array."""

FIELDS = ["about_restaurant", "is_firsthand", "is_promotional", "is_sarcastic",
          *DIMENSIONS, "overall", "evidence", "reasoning"]


def _item(m: dict, names: dict[str, str]) -> dict:
    text = m["text"] if len(m["text"]) <= 1500 else m["snippet"]
    target = names.get(m["restaurant_id"], m["restaurant_id"])
    if TARGET_AREA:
        target = f"{target} ({TARGET_AREA}, {AREA_CITY})"
    return {"id": m["mention_id"], "target": target,
            "text": text, "context": (m.get("context") or "")[:300],
            "source": f"{m['source']} {m['kind']}"}


def _provider() -> tuple[str, str]:
    p = os.getenv("LLM_PROVIDER", "gemini").lower()
    if p == "gemini":
        return p, os.getenv("GEMINI_MODEL", "gemini-flash-lite-latest")
    if p == "openai":
        return p, os.getenv("OPENAI_MODEL", "llama-3.3-70b-versatile")
    return "lexicon", "lexicon"


_last = 0.0


class LLMError(RuntimeError):
    pass


def _post_with_retry(url: str, tries: int = 4, **kw) -> requests.Response:
    """POST; on 429 / 5xx (quota, "model overloaded") wait 10, 20, 40 s and try again.
    Errors never include the URL's query string or headers, so keys can't leak."""
    delay = 10
    for attempt in range(tries):
        try:
            r = requests.post(url, **kw)
        except requests.RequestException as e:
            err = f"{type(e).__name__}"
        else:
            if r.ok:
                return r
            err = f"HTTP {r.status_code}"
            if r.status_code not in (429, 500, 502, 503, 504):
                raise LLMError(f"{err}: {r.text[:200]}")
        if attempt < tries - 1:
            print(f"[llm] {err}, retrying in {delay}s")
            time.sleep(delay)
            delay *= 2
    raise LLMError(f"{err} after {tries} tries")


def _call(provider: str, model: str, items: list[dict]) -> str:
    global _last
    wait = MIN_INTERVAL - (time.time() - _last)
    if wait > 0:
        time.sleep(wait)
    _last = time.time()
    user = json.dumps(items, ensure_ascii=False)
    if provider == "gemini":
        key = os.environ["GEMINI_API_KEY"]
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
        body = {"systemInstruction": {"parts": [{"text": SYSTEM}]},
                "contents": [{"role": "user", "parts": [{"text": user}]}],
                "generationConfig": {"temperature": 0, "responseMimeType": "application/json"}}
        # Key in a header, never in the URL, so it can't leak into errors or logs.
        r = _post_with_retry(url, headers={"x-goog-api-key": key}, json=body, timeout=120)
        return r.json()["candidates"][0]["content"]["parts"][0]["text"]
    base = os.getenv("OPENAI_BASE_URL", "https://api.groq.com/openai/v1").rstrip("/")
    r = _post_with_retry(f"{base}/chat/completions", timeout=180,
                         headers={"Authorization": f"Bearer {os.getenv('OPENAI_API_KEY', 'ollama')}"},
                         json={"model": model, "temperature": 0,
                               "messages": [{"role": "system", "content": SYSTEM},
                                            {"role": "user", "content": user}]})
    return r.json()["choices"][0]["message"]["content"]


def _parse(raw: str) -> list[dict]:
    raw = raw.strip()
    raw = re.sub(r"^```(?:json)?|```$", "", raw, flags=re.M).strip()
    try:
        data = json.loads(raw)
    except json.JSONDecodeError:
        # Models sometimes copy a stray backslash from the quoted text ("\u" without 4 hex
        # digits, "\x"): escape lone backslashes and try once more.
        fixed = re.sub(r'\\u(?![0-9a-fA-F]{4})', r'\\\\u', raw)
        fixed = re.sub(r'\\(?!["\\/bfnrtu])', r'\\\\', fixed)
        data = json.loads(fixed)
    if isinstance(data, dict):           # some models wrap the array
        data = next((v for v in data.values() if isinstance(v, list)), [data])
    return data


def _annotate_batch(provider: str, model: str, batch: list[dict], names: dict) -> list[dict]:
    """One request for the batch; if the answer can't be read, split the batch in half and
    retry each half (down to single mentions) before giving up on any mention."""
    try:
        return _parse(_call(provider, model, [_item(m, names) for m in batch]))
    except Exception as e:                # bad JSON, quota, server error
        if len(batch) == 1:
            print(f"[llm]   mention {batch[0]['mention_id'][:40]} failed ({str(e)[:80]}); "
                  f"keyword scorer used for it")
            return []
        half = len(batch) // 2
        print(f"[llm]   batch of {len(batch)} failed ({str(e)[:80]}); retrying as {half} + "
              f"{len(batch) - half}")
        return (_annotate_batch(provider, model, batch[:half], names)
                + _annotate_batch(provider, model, batch[half:], names))


def _validate(a: dict, mention: dict) -> dict:
    out = {}
    for k in ["about_restaurant", "is_firsthand", "is_promotional", "is_sarcastic"]:
        out[k] = bool(a.get(k, k == "about_restaurant" or k == "is_firsthand"))
    for d in DIMENSIONS + ["overall"]:
        v = a.get(d)
        try:
            out[d] = None if v is None or v == "" else max(-2, min(2, int(round(float(v)))))
        except (TypeError, ValueError):
            out[d] = None
    ev = str(a.get("evidence") or "")
    # Keep evidence honest: it must actually appear in the text.
    out["evidence"] = ev if ev and ev.lower()[:40] in mention["text"].lower() else ""
    out["evidence_verified"] = bool(out["evidence"])
    out["reasoning"] = str(a.get("reasoning") or "")[:300]
    return out


def _cache_key(model: str, m: dict) -> str:
    src = json.dumps([PROMPT_VERSION, model, m["mention_id"], m["text"], m.get("context")])
    return hashlib.sha256(src.encode()).hexdigest()[:32]


def annotate_all(mentions: list[dict], names: dict[str, str]) -> list[dict]:
    provider, model = _provider()
    cache_dir = CACHE / "llm"
    cache_dir.mkdir(parents=True, exist_ok=True)
    todo = []
    for m in mentions:
        f = cache_dir / f"{_cache_key(model, m)}.json"
        if provider != "lexicon" and f.exists():
            m["annotation"] = json.loads(f.read_text(encoding="utf-8"))
        else:
            todo.append(m)
    if provider == "lexicon":
        for m in todo:
            m["annotation"] = lexicon.annotate(m)
        return mentions

    print(f"[llm] {provider}/{model}: {len(mentions) - len(todo)} cached, {len(todo)} to annotate")
    for i in range(0, len(todo), BATCH_SIZE):
        batch = todo[i:i + BATCH_SIZE]
        by_id = {m["mention_id"]: m for m in batch}
        results = _annotate_batch(provider, model, batch, names)
        for a in results:
            m = by_id.get(str(a.get("id")))
            if m is None:
                continue
            ann = _validate(a, m) | {"annotator": f"{provider}/{model}"}
            m["annotation"] = ann
            (cache_dir / f"{_cache_key(model, m)}.json").write_text(
                json.dumps(ann, ensure_ascii=False), encoding="utf-8")
        for m in batch:
            if "annotation" not in m:
                m["annotation"] = lexicon.annotate(m)
        print(f"[llm] {min(i + BATCH_SIZE, len(todo))}/{len(todo)}")
    return mentions
