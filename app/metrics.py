"""Request timing: per-route latency, database time and cache outcome, in bounded memory.

    Server-Timing header   on every /api/ response: total, db (time and query count) and cache (hit | miss | bypass)
    GET /api/metrics       the aggregates below as JSON (guarded: see app/security.py)
    slow-request log line  one `snow.perf` log line for any request over SLOW_S, so `fly logs` shows what was slow

Nothing here stores a URL, a client address or a parameter value: routes are aggregated by their template
(`/api/resort/{rid}`), and each route keeps only the last RING durations.
"""
from __future__ import annotations

import contextvars
import logging
import threading
import time
from collections import deque
from contextlib import contextmanager

RING = 500            # durations kept per route (and for the database)
SLOW_S = 1.0          # log requests slower than this
log = logging.getLogger("snow.perf")


def percentile(sorted_vals: list[float], q: float) -> float | None:
    """Linear-interpolated percentile (q in 0..1) of an already sorted list; None when empty."""
    if not sorted_vals:
        return None
    if len(sorted_vals) == 1:
        return sorted_vals[0]
    pos = q * (len(sorted_vals) - 1)
    lo = int(pos)
    hi = min(lo + 1, len(sorted_vals) - 1)
    return sorted_vals[lo] + (sorted_vals[hi] - sorted_vals[lo]) * (pos - lo)


class RequestScope:
    """What one request accumulates while it runs (shared by reference with the worker threads it uses)."""
    __slots__ = ("db_s", "db_n", "cache", "if_none_match")

    def __init__(self, if_none_match: str = ""):
        self.db_s = 0.0
        self.db_n = 0
        self.cache = "bypass"
        self.if_none_match = if_none_match


_scope: contextvars.ContextVar[RequestScope | None] = contextvars.ContextVar("snow_request_scope", default=None)


def current() -> RequestScope | None:
    return _scope.get()


def note_cache(outcome: str) -> None:
    sc = _scope.get()
    if sc is not None:
        sc.cache = outcome


def _summary(vals) -> dict:
    s = sorted(vals)
    r = lambda x: None if x is None else round(x * 1000, 1)
    return {"p50_ms": r(percentile(s, 0.5)), "p95_ms": r(percentile(s, 0.95)), "max_ms": r(s[-1] if s else None)}


class _Route:
    __slots__ = ("n", "status", "durations", "db_s", "hits", "misses")

    def __init__(self, ring: int = RING):
        self.n = 0
        self.status: dict[str, int] = {}
        self.durations: deque[float] = deque(maxlen=ring)
        self.db_s = 0.0
        self.hits = 0
        self.misses = 0


class Metrics:
    def __init__(self, ring: int = RING, clock=time.perf_counter):
        self._clock = clock
        self._ring = ring
        self._lock = threading.Lock()
        self._routes: dict[str, _Route] = {}
        self._db: deque[float] = deque(maxlen=ring)
        self._db_n = 0
        self._db_errors = 0
        self.started = time.time()
        self.ready_at: float | None = None             # when the first dataset finished loading

    # ---- recording ----
    def mark_ready(self) -> None:
        if self.ready_at is None:
            self.ready_at = time.time()

    def record_db(self, seconds: float, ok: bool = True) -> None:
        sc = _scope.get()
        if sc is not None:
            sc.db_s += seconds
            sc.db_n += 1
        with self._lock:
            self._db.append(seconds)
            self._db_n += 1
            if not ok:
                self._db_errors += 1

    def record_request(self, route: str, status: int, seconds: float, sc: RequestScope) -> None:
        with self._lock:
            r = self._routes.get(route)
            if r is None:
                if len(self._routes) >= 200:                  # route templates are few; this only stops a misrouting flood
                    route = "(other)"
                    r = self._routes.get(route)
                if r is None:
                    r = self._routes[route] = _Route(self._ring)
            r.n += 1
            key = f"{status // 100}xx"
            r.status[key] = r.status.get(key, 0) + 1
            r.durations.append(seconds)
            r.db_s += sc.db_s
            if sc.cache == "hit":
                r.hits += 1
            elif sc.cache == "miss":
                r.misses += 1

    # ---- reading ----
    def snapshot(self) -> dict:
        with self._lock:
            routes = {}
            for name, r in sorted(self._routes.items()):
                cached = r.hits + r.misses
                routes[name] = {"requests": r.n, "status": dict(r.status), **_summary(r.durations),
                                "cache_hit_rate": round(r.hits / cached, 3) if cached else None,
                                "mean_db_ms": round(r.db_s / r.n * 1000, 1) if r.n else 0.0}
            db = {"queries": self._db_n, "errors": self._db_errors, **_summary(self._db)}
        now = time.time()
        return {"uptime_s": round(now - self.started, 1),
                "boot_to_ready_s": None if self.ready_at is None else round(self.ready_at - self.started, 1),
                "routes": routes, "db": db}

    # ---- the ASGI-facing helpers ----
    def begin(self, if_none_match: str = "") -> tuple[RequestScope, contextvars.Token, float]:
        sc = RequestScope(if_none_match)
        return sc, _scope.set(sc), self._clock()

    def end(self, route: str, status: int, sc: RequestScope, token: contextvars.Token, t0: float, path: str) -> float:
        _scope.reset(token)
        seconds = self._clock() - t0
        self.record_request(route, status, seconds, sc)
        if seconds >= SLOW_S:
            log.warning("slow request route=%s status=%s total_ms=%d db_ms=%d queries=%d cache=%s",
                        route, status, seconds * 1000, sc.db_s * 1000, sc.db_n, sc.cache)
        return seconds


def server_timing(seconds: float, sc: RequestScope) -> str:
    return (f"total;dur={seconds * 1000:.1f}, db;dur={sc.db_s * 1000:.1f};desc=\"{sc.db_n} queries\", "
            f"cache;desc=\"{sc.cache}\"")


METRICS = Metrics()


@contextmanager
def db_timer():
    """Wrap one archive query: its time goes to the current request (if any) and to the database histogram."""
    t = time.perf_counter()
    ok = True
    try:
        yield
    except BaseException:
        ok = False
        raise
    finally:
        METRICS.record_db(time.perf_counter() - t, ok)


def add_measurement(app, metrics: Metrics | None = None) -> None:
    """Time every request (static files excluded) and add Server-Timing to /api/ answers. Call it after the other middleware
    so it is the outermost layer."""
    m = metrics or METRICS

    @app.middleware("http")
    async def measure(request, call_next):
        path = request.url.path
        if path.startswith("/static/"):
            return await call_next(request)
        sc, token, t0 = m.begin(request.headers.get("if-none-match", ""))
        status, resp = 500, None
        try:
            resp = await call_next(request)
            status = resp.status_code
            return resp
        finally:
            route = request.scope.get("route")
            seconds = m.end(getattr(route, "path", None) or "(unmatched)", status, sc, token, t0, path)
            if resp is not None and path.startswith("/api/"):
                resp.headers["Server-Timing"] = server_timing(seconds, sc)
