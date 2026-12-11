"""One polite HTTP helper: fixed delay, retries with backoff on 429/5xx, on-disk cache."""
from __future__ import annotations

import hashlib
import json
import threading
import time
from urllib.parse import urlparse

import requests

from rater.config import CACHE

USER_AGENT = "blr-food-rater/0.1 (assignment project; contact: see README)"
_last_call = 0.0
# Headers of the most recent live response (e.g. Arctic Shift's x-ratelimit-reset),
# so callers can pace themselves by what the server says.
last_headers: dict = {}


def get_json(url: str, params: dict | None = None, headers: dict | None = None,
             min_interval: float = 1.0, retries: int = 5, use_cache: bool = True,
             method: str = "GET", body: dict | None = None, timeout: float = 60) -> dict:
    """GET/POST JSON with a minimum gap between calls and exponential backoff.

    Responses are cached on disk keyed by the full request, so re-running the
    pipeline never re-spends quota and results are reproducible.
    """
    global _last_call, last_headers
    key_src = json.dumps([method, url, params, body], sort_keys=True, default=str)
    key = hashlib.sha256(key_src.encode()).hexdigest()[:32]
    cache_file = CACHE / "http" / f"{key}.json"
    if use_cache and cache_file.exists():
        return json.loads(cache_file.read_text(encoding="utf-8"))

    hdrs = {"User-Agent": USER_AGENT, **(headers or {})}
    delay = 2.0
    for attempt in range(retries):
        wait = min_interval - (time.time() - _last_call)
        if wait > 0:
            time.sleep(wait)
        _last_call = time.time()
        # Heartbeat: slow servers can take minutes; say so every 20 s so a quiet
        # terminal never looks like a crash.
        done = threading.Event()
        host = urlparse(url).netloc.replace("api.", "").split(".")[0]

        def _beat():
            waited = 0
            while not done.wait(20):
                waited += 20
                print(f"{time.strftime('%H:%M:%S')}      ... waiting for {host} to reply ({waited}s)",
                      flush=True)
        threading.Thread(target=_beat, daemon=True).start()
        try:
            if method == "POST":
                resp = requests.post(url, params=params, headers=hdrs, json=body, timeout=timeout)
            else:
                resp = requests.get(url, params=params, headers=hdrs, timeout=timeout)
        finally:
            done.set()
        last_headers = {k.lower(): v for k, v in resp.headers.items()}
        if resp.status_code in (429, 500, 502, 503, 504):
            retry_after = resp.headers.get("Retry-After")
            pause = float(retry_after) if retry_after and retry_after.isdigit() else delay
            why = "too many requests" if resp.status_code == 429 else "server busy"
            print(f"{time.strftime('%H:%M:%S')}      ... HTTP {resp.status_code} ({why}), "
                  f"retry {attempt + 1}/{retries} in {pause:.0f}s", flush=True)
            time.sleep(pause)
            delay *= 2
            continue
        if 400 <= resp.status_code < 500:
            # APIs such as Arctic Shift explain bad requests in a JSON body; hand that
            # back (uncached) so the caller can log it and move on instead of crashing.
            try:
                err = resp.json()
            except ValueError:
                err = {}
            if isinstance(err, dict):
                return {"data": None, "error": err.get("error") or f"HTTP {resp.status_code}", **err}
        resp.raise_for_status()
        data = resp.json()
        # Never cache an error envelope such as {"data": null, "error": "Timeout"}.
        if not (isinstance(data, dict) and data.get("error")):
            cache_file.parent.mkdir(parents=True, exist_ok=True)
            cache_file.write_text(json.dumps(data), encoding="utf-8")
        return data
    raise RuntimeError(f"Gave up after {retries} attempts: {url} {params}")
