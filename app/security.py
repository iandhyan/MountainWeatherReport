"""What a deployment open to strangers must not allow: manual refreshes, internals in /api/status, unlimited request rates.

    refresh policy  (POST /api/refresh, POST /api/radar/refresh start network work, so they are not for strangers)
        role web                       closed: the web tier never fetches anything
        SNOW_ADMIN_TOKEN set           needs `Authorization: Bearer <token>`
        no token, SNOW_PUBLIC unset    open: the single-user local app, as before
        no token, SNOW_PUBLIC=1        closed
    status          a public /api/status loses the request log, error text and storage sizes
    rate limit      one token bucket per client (an IPv6 client is its whole /64, which one subscriber can rotate through freely),
                    in this process only; /api/ has its own bucket, and static files and pages have a looser one (bandwidth)
    public errors   on a public site an internal error's text (pool host, database role, bucket endpoint) never goes to a stranger
    headers         nosniff, referrer policy, no framing by other sites, HSTS behind TLS
"""
from __future__ import annotations

import hmac
import ipaddress
import threading
import time
from math import ceil

from fastapi import HTTPException, Request

HEAVY_PATHS = ("/api/frames", "/api/pattern/frames")      # multi-megabyte responses count as several requests
HEAVY_COST = 5
PAYLOAD_PREFIXES = ("/api/hourly/", "/api/example/")      # read one resort's stored forecast payloads from the database (egress) the first time
PAYLOAD_COST = 4
MAX_CLIENTS = 10_000
STATIC_HEAVY_COST = 5            # a big static file (the 3D map library, a resort's trail geometry) counts as several requests
UNCOUNTED = ("/healthz",)        # the host's own health check


# ---------------------------------------------------------------- refresh
def refresh_mode(settings) -> str:
    """'closed' | 'token' | 'open'"""
    if settings.role == "web":
        return "closed"
    if settings.admin_token:
        return "token"
    return "closed" if settings.public else "open"


def make_refresh_guard(settings):
    """A FastAPI dependency for the refresh routes."""
    mode = refresh_mode(settings)

    def guard(request: Request) -> None:
        if mode == "open":
            return
        if mode == "closed":
            raise HTTPException(403, "Manual refresh is disabled on this deployment")
        got = request.headers.get("authorization", "")
        want = f"Bearer {settings.admin_token}"
        if not hmac.compare_digest(got.encode(), want.encode()):
            raise HTTPException(401, "Missing or wrong admin token", headers={"WWW-Authenticate": "Bearer"})
    return guard


def metrics_mode(settings) -> str:
    """'closed' | 'token' | 'open'. Unlike the refresh routes this is read-only, so a token works on the web tier too."""
    if settings.admin_token:
        return "token"
    return "closed" if settings.public else "open"


def make_metrics_guard(settings):
    """A FastAPI dependency for GET /api/metrics: latency numbers and cache internals are not for strangers. Public site
    without SNOW_ADMIN_TOKEN: closed. With the token: `Authorization: Bearer <token>`. Local single-user app: open."""
    mode = metrics_mode(settings)

    def guard(request: Request) -> None:
        if mode == "open":
            return
        if mode == "closed":
            raise HTTPException(403, "Metrics are disabled on this deployment (set SNOW_ADMIN_TOKEN to enable them)")
        got = request.headers.get("authorization", "")
        if not hmac.compare_digest(got.encode(), f"Bearer {settings.admin_token}".encode()):
            raise HTTPException(401, "Missing or wrong admin token", headers={"WWW-Authenticate": "Bearer"})
    return guard


# ---------------------------------------------------------------- status
PUBLIC_ERROR = "unavailable"


def public_error(err, settings) -> str | None:
    """What a visitor may be told about an internal error. A public site says only that something is unavailable (the real text can
    name the database pooler, the role with its project reference and the bucket's account endpoint); a private one keeps the text."""
    if not err:
        return None
    return PUBLIC_ERROR if settings.public else str(err)


def public_status(st: dict) -> dict:
    """Same shape as /api/status with the internals blanked (the pages keep working; they read these keys)."""
    out = dict(st)
    out["recent"] = []
    out["error"] = "unavailable" if st.get("error") else None
    if "archive" in out:
        out["archive"] = {k: v for k, v in out["archive"].items() if k != "file_bytes"}
    for key in ("radar", "pattern", "hrrr", "snotel"):
        if isinstance(out.get(key), dict) and out[key].get("error"):
            out[key] = {**out[key], "error": "unavailable"}
    if isinstance(out.get("refresh"), dict):
        out["refresh"] = {"running": False, "result": None}
    return out


# ---------------------------------------------------------------- rate limit
class RateLimiter:
    """Token bucket per key: `per_minute` requests a minute, with a burst of the same size. Thread-safe, bounded memory."""

    def __init__(self, per_minute: int, clock=time.monotonic):
        self.rate = per_minute / 60.0
        self.cap = float(per_minute)
        self.clock = clock
        self._b: dict[str, list[float]] = {}          # key -> [tokens, last seen]
        self._lock = threading.Lock()

    def allow(self, key: str, cost: float = 1.0) -> tuple[bool, float]:
        """-> (allowed, seconds until `cost` tokens will exist). A refused request spends nothing."""
        now = self.clock()
        with self._lock:
            b = self._b.get(key)
            if b is None:
                if len(self._b) >= MAX_CLIENTS:
                    self._evict(now)
                b = self._b[key] = [self.cap, now]
            b[0] = min(self.cap, b[0] + (now - b[1]) * self.rate)
            b[1] = now
            cost = min(cost, self.cap)
            if b[0] >= cost:
                b[0] -= cost
                return True, 0.0
            return False, (cost - b[0]) / self.rate if self.rate else 60.0

    def _evict(self, now: float) -> None:
        """Forget clients whose bucket has refilled (they are indistinguishable from new ones); if none, the stalest half."""
        full = [k for k, (t, seen) in self._b.items() if t + (now - seen) * self.rate >= self.cap]
        for k in full or sorted(self._b, key=lambda k: self._b[k][1])[:len(self._b) // 2]:
            del self._b[k]


def normalize_client(addr: str) -> str:
    """Group addresses that one subscriber controls: an IPv6 /64 (a home or phone line gets that many at once, so counting each
    address would give an attacker an endless supply of fresh budgets) becomes one key; an IPv4-mapped address is its IPv4."""
    try:
        ip = ipaddress.ip_address(addr)
    except ValueError:
        return addr
    if ip.version == 6:
        if ip.ipv4_mapped is not None:
            return str(ip.ipv4_mapped)
        return str(ipaddress.IPv6Address(int(ip) >> 64 << 64)) + "/64"        # (an address with a %scope suffix has none left here)
    return str(ip)


def client_key(request: Request) -> str:
    """The caller's address. Behind a proxy (Fly) the proxy sets the real address in a header."""
    h = request.headers
    ip = h.get("fly-client-ip") or (h.get("x-forwarded-for") or "").split(",")[0].strip()
    return normalize_client(ip or (request.client.host if request.client else "unknown"))


def request_cost(path: str) -> float:
    if path in HEAVY_PATHS:
        return HEAVY_COST
    return PAYLOAD_COST if path.startswith(PAYLOAD_PREFIXES) else 1.0


def static_cost(path: str) -> float:
    """Pages and static files: one request, or several for the big files (the library behind the 3D map, trail geometry)."""
    return STATIC_HEAVY_COST if path.endswith((".geojson", ".json")) or "/vendor/maplibre/" in path else 1.0


def retry_after(seconds: float) -> str:
    return str(max(1, ceil(seconds)))


def add_rate_limit(app, limiter: RateLimiter | None, page_limiter: RateLimiter | None = None) -> None:
    """Give every /api/ request a per-client budget. With `page_limiter`, pages and static files draw on a second, much looser budget
    (a first view of the 3D map is a few hundred small tile requests), so a loop pulling files cannot run the bandwidth bill up."""
    from fastapi.responses import JSONResponse

    @app.middleware("http")
    async def rate_limit(request, call_next):
        path = request.url.path
        if path.startswith("/api/"):
            ok, wait = limiter.allow(client_key(request), request_cost(path)) if limiter is not None else (True, 0.0)
        elif page_limiter is not None and path not in UNCOUNTED:
            ok, wait = page_limiter.allow(client_key(request), static_cost(path))
        else:
            ok, wait = True, 0.0
        if not ok:
            return JSONResponse({"detail": "Too many requests"}, status_code=429, headers={"Retry-After": retry_after(wait)})
        return await call_next(request)


# ---------------------------------------------------------------- headers
SECURITY_HEADERS = {
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "strict-origin-when-cross-origin",
    # no other site may frame ours (clickjacking); the Terrain page frames itself (?embed=1), which 'self' allows. The rest only closes
    # doors the pages never use. A script-src policy would need the Leaflet and MapLibre pages tested in a browser first.
    "Content-Security-Policy": "frame-ancestors 'self'; base-uri 'self'; object-src 'none'; form-action 'self'",
    "X-Frame-Options": "SAMEORIGIN",
}
HSTS = "max-age=31536000"


def add_security_headers(app) -> None:
    @app.middleware("http")
    async def security_headers(request, call_next):
        resp = await call_next(request)
        for k, v in SECURITY_HEADERS.items():
            resp.headers.setdefault(k, v)
        if request.headers.get("x-forwarded-proto") == "https":
            resp.headers.setdefault("Strict-Transport-Security", HSTS)
        return resp
