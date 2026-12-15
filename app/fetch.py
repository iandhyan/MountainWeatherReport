"""Minimal Open-Meteo HTTP client: spacing between calls, retry with backoff, a 429 cooldown.

It stores nothing and caches nothing. Storage is the job of `archive.py`; this only talks to the
network and records each real call in the archive's request log.
"""
from __future__ import annotations

import threading
import time

import requests

from .archive import Archive
from .config import settings

ENSEMBLE_URL = "https://ensemble-api.open-meteo.com/v1/ensemble"
FORECAST_URL = "https://api.open-meteo.com/v1/forecast"
META_URL = "https://ensemble-api.open-meteo.com/data/{model}/static/meta.json"

MIN_GAP_S = 0.4          # spacing between small calls (run-time files, stations)
FORECAST_GAP_S = 3.0     # spacing between forecast requests: each one carries many locations, and Open-Meteo rate-limits by weight
MAX_ATTEMPTS = 3
MAX_BLOCK_S = 900        # never trust a Retry-After longer than 15 minutes
PACE_MARGIN = 200        # a 10-location request costs up to about 150 of the 600 per minute: wait for the next minute when less than this is left


class FetchError(Exception):
    pass


class Client:
    def __init__(self, archive: Archive, offline: bool = False):
        self.archive = archive
        self.offline = offline
        self.blocked_until = 0.0
        self._last_call = 0.0
        self.rl_remaining: float | None = None     # from the X-RateLimit headers of the last forecast response
        self.rl_reset = 0.0
        self._lock = threading.Lock()
        self._session = requests.Session()
        ua = "co-snow-outlook/3.0"
        self._session.headers["User-Agent"] = f"{ua} ({settings.contact})" if settings.contact else ua

    def cooldown_s(self) -> int:
        return max(0, int(self.blocked_until - time.time()))

    def get_json(self, url: str, params: dict | None, kind: str, label: str):
        """kind: 'meta' or 'forecast' (what the request log counts)."""
        return self._get(url, params, kind, label).json()

    def get_text(self, url: str, params: dict | None, kind: str, label: str) -> str:
        """The same call for a page that is not JSON (a resort's own status page, whose data is embedded in its HTML)."""
        return self._get(url, params, kind, label).text

    def _get(self, url: str, params: dict | None, kind: str, label: str):
        if self.offline:
            raise FetchError("offline mode")
        if self.cooldown_s():
            raise FetchError(f"rate-limit cooldown {self.cooldown_s()}s left")
        last = "unknown"
        for attempt in range(MAX_ATTEMPTS):
            with self._lock:                      # serialise + space out real calls
                wait = (FORECAST_GAP_S if kind == "forecast" else MIN_GAP_S) - (time.time() - self._last_call)
                if wait > 0:
                    time.sleep(wait)
                if kind == "forecast" and self.rl_remaining is not None and self.rl_remaining < PACE_MARGIN and self.rl_reset > time.time():
                    time.sleep(min(self.rl_reset - time.time() + 0.5, 65))      # stay inside the per-minute allowance instead of being refused
                    self.rl_remaining = None
                self._last_call = time.time()
            try:
                r = self._session.get(url, params=params, timeout=60)
            except requests.RequestException as e:
                last = type(e).__name__
                self.archive.log("error", label, None, f"attempt {attempt + 1}: {last}")
                time.sleep(1.5 * 2 ** attempt)
                continue
            if r.status_code == 200:
                if kind == "forecast":
                    try:
                        self.rl_remaining = float(r.headers["X-RateLimit-Remaining"])
                        self.rl_reset = float(r.headers["X-RateLimit-Reset"])
                    except (KeyError, ValueError):
                        self.rl_remaining = None
                self.archive.log(kind, label, 200)
                return r
            if r.status_code == 429:
                try:
                    retry = float(r.headers.get("Retry-After", 60))
                except ValueError:
                    retry = 60.0
                self.blocked_until = time.time() + min(retry, MAX_BLOCK_S)
                self.archive.log("error", label, 429, "rate limited")
                raise FetchError("rate limited (429)")
            if 400 <= r.status_code < 500:
                self.archive.log("error", label, r.status_code, r.text[:200])
                raise FetchError(f"HTTP {r.status_code}: {r.text[:120]}")
            last = f"HTTP {r.status_code}"
            self.archive.log("error", label, r.status_code, f"attempt {attempt + 1}")
            time.sleep(1.5 * 2 ** attempt)
        raise FetchError(f"gave up after {MAX_ATTEMPTS} attempts ({last})")
