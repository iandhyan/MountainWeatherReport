"""In-process response cache for the JSON endpoints.

One Fly machine serves the site, so a bounded dictionary in the process is all that is needed (no Redis, no extra bill).

    key       (endpoint name, the endpoint's already-validated arguments), so `?threshold=3` and the default share an entry
    value     the encoded JSON bytes, an ETag, the dataset version it was built from, and an expiry time
    valid     while the dataset version is unchanged (a new forecast run therefore invalidates by itself) AND the entry has
              not passed its TTL. `versioned=False` ignores the version (data that does not come from the forecast dataset).
    bound     total bytes (SNOW_CACHE_MB). Least recently used entries go first; an entry bigger than half the cap is not kept.
    stampede  concurrent identical requests compute once (a per-key lock), the rest take the stored answer.

Only successful answers are stored: an exception (for example 503 while loading) passes straight through.
A client that sends `If-None-Match` with the current ETag gets a bodyless 304.
"""
from __future__ import annotations

import functools
import hashlib
import json
import threading
import time
from collections import OrderedDict
from contextlib import contextmanager
from dataclasses import dataclass

from fastapi import Response
from fastapi.encoders import jsonable_encoder

from . import metrics

BROWSER_CACHE = "public, max-age=30, stale-while-revalidate=120"


@dataclass
class Entry:
    body: bytes
    etag: str
    version: object
    expires: float | None


class ResponseCache:
    def __init__(self, max_bytes: int, clock=time.monotonic):
        self.max_bytes = max_bytes
        self._clock = clock
        self._d: OrderedDict[tuple, Entry] = OrderedDict()
        self._bytes = 0
        self._lock = threading.Lock()
        self._flights: dict[tuple, list] = {}              # key -> [lock, users]
        self.hits = self.misses = self.evictions = 0

    # ---- storage ----
    def get(self, key: tuple, version) -> Entry | None:
        with self._lock:
            e = self._d.get(key)
            if e is None:
                return None
            if e.version != version or (e.expires is not None and self._clock() >= e.expires):
                self._drop(key)
                return None
            self._d.move_to_end(key)
            return e

    def put(self, key: tuple, entry: Entry) -> bool:
        size = len(entry.body)
        if size > self.max_bytes // 2:
            return False
        with self._lock:
            if key in self._d:
                self._drop(key)
            self._d[key] = entry
            self._bytes += size
            while self._bytes > self.max_bytes and self._d:
                self._drop(next(iter(self._d)))
                self.evictions += 1
        return True

    def _drop(self, key: tuple) -> None:                   # caller holds the lock
        e = self._d.pop(key, None)
        if e is not None:
            self._bytes -= len(e.body)

    def purge(self, current_version=None) -> int:
        """Drop expired entries and entries built from another dataset version; -> how many went."""
        n = 0
        with self._lock:
            now = self._clock()
            for key, e in list(self._d.items()):
                stale = e.version is not None and current_version is not None and e.version != current_version
                if stale or (e.expires is not None and now >= e.expires):
                    self._drop(key)
                    n += 1
        return n

    def clear(self) -> None:
        with self._lock:
            self._d.clear()
            self._bytes = 0

    @contextmanager
    def flight(self, key: tuple):
        """Serialise work on one key; the lock record is removed when the last user leaves (bounded memory)."""
        with self._lock:
            rec = self._flights.setdefault(key, [threading.Lock(), 0])
            rec[1] += 1
        try:
            with rec[0]:
                yield
        finally:
            with self._lock:
                rec[1] -= 1
                if rec[1] == 0:
                    self._flights.pop(key, None)

    def stats(self) -> dict:
        with self._lock:
            total = self.hits + self.misses
            return {"entries": len(self._d), "bytes": self._bytes, "max_bytes": self.max_bytes, "hits": self.hits,
                    "misses": self.misses, "evictions": self.evictions,
                    "hit_rate": round(self.hits / total, 3) if total else None}


def encode(result) -> bytes:
    """Same JSON FastAPI would send for a returned dict (jsonable_encoder, compact separators, no NaN)."""
    return json.dumps(jsonable_encoder(result), ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode("utf-8")


def make_etag(body: bytes) -> str:
    return '"' + hashlib.blake2b(body, digest_size=10).hexdigest() + '"'


def _response(entry: Entry) -> Response:
    headers = {"ETag": entry.etag, "Cache-Control": BROWSER_CACHE}
    sc = metrics.current()
    if sc is not None and sc.if_none_match and entry.etag in [t.strip() for t in sc.if_none_match.split(",")]:
        return Response(status_code=304, headers=headers)
    return Response(content=entry.body, media_type="application/json", headers=headers)


def cached(cache_getter, version_getter=None, ttl: float | None = None, name: str | None = None):
    """Cache a route function's result.

    cache_getter()    -> the ResponseCache, or None when caching is off (the function then runs as normal)
    version_getter()  -> the current dataset version; None means "no dataset yet", which bypasses the cache so the function
                         can raise its usual 503. Pass no getter for answers that do not depend on the forecast dataset.
    ttl               seconds an entry stays valid (None = until the version changes).
    """
    def deco(fn):
        label = name or fn.__name__

        @functools.wraps(fn)
        def wrapper(*args, **kwargs):
            cache = cache_getter()
            version = version_getter() if version_getter else "-"
            if cache is None or version is None:
                metrics.note_cache("bypass")
                return fn(*args, **kwargs)
            key = (label, tuple(sorted((k, repr(v)) for k, v in kwargs.items())))
            e = cache.get(key, version)
            if e is None:
                with cache.flight(key):
                    e = cache.get(key, version)                  # another request may have filled it while this one waited
                    if e is None:
                        body = encode(fn(*args, **kwargs))
                        e = Entry(body, make_etag(body), version, None if ttl is None else cache._clock() + ttl)
                        cache.put(key, e)
                        with cache._lock:
                            cache.misses += 1
                        metrics.note_cache("miss")
                        return _response(e)
            with cache._lock:
                cache.hits += 1
            metrics.note_cache("hit")
            return _response(e)
        return wrapper
    return deco
