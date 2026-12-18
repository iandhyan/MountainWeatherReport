"""A public site (SNOW_ROLE=web / SNOW_PUBLIC=1): what a stranger can and cannot make it do. Covers the audit of Dec 2026:
bandwidth that skipped the rate limiter, IPv6 address rotation, error text on public routes, API docs, security headers."""
import importlib
import sys

import pytest

from app import security as S
from app.config import Settings


@pytest.fixture
def pub(tmp_path, monkeypatch):
    """app.main as a public site over a throwaway archive (never data/archive.db), offline, with small limits so they can be hit."""
    import app.config
    for k, v in {"SNOW_ARCHIVE": str(tmp_path / "a.db"), "SNOW_DB_URL": "", "SNOW_OFFLINE": "1", "SNOW_ROLE": "all", "SNOW_PUBLIC": "1",
                 "SNOW_POLL": "0", "SNOW_CACHE_DIR": "", "SNOW_STORAGE": "local", "SNOW_RADAR": "0", "SNOW_PATTERN": "0",
                 "SNOW_RATE_LIMIT": "6", "SNOW_STATIC_RATE_LIMIT": "10"}.items():
        monkeypatch.setenv(k, v)
    importlib.reload(app.config)
    sys.modules.pop("app.main", None)
    main = importlib.import_module("app.main")
    from fastapi.testclient import TestClient
    yield main, TestClient(main.app)
    sys.modules.pop("app.main", None)
    monkeypatch.undo()
    importlib.reload(app.config)


# ---------- settings ----------
def test_a_public_site_limits_static_files_and_caps_concurrent_work_by_default():
    w = Settings.from_env({"SNOW_ROLE": "web"})
    assert (w.rate_limit, w.static_rate_limit, w.max_misses) == (240, 1200, 3)
    local = Settings.from_env({})
    assert (local.rate_limit, local.static_rate_limit) == (0, 0)
    assert Settings.from_env({"SNOW_ROLE": "web", "SNOW_STATIC_RATE_LIMIT": "50", "SNOW_MAX_MISSES": "2"}).static_rate_limit == 50
    assert Settings.from_env({"SNOW_MAX_MISSES": "0"}).max_misses == 1                  # never zero slots: nothing could be computed


# ---------- who is "one client" ----------
def test_an_ipv6_subscriber_is_one_client_however_many_addresses_it_has():
    a, b = "2001:db8:1:2:aaaa:bbbb:cccc:dddd", "2001:db8:1:2:1111:2222:3333:4444"
    assert S.normalize_client(a) == S.normalize_client(b) == "2001:db8:1:2::/64"
    assert S.normalize_client("2001:db8:1:3::1") != S.normalize_client(a)               # another /64 is another client
    assert S.normalize_client("2001:db8:1:2::1%eth0") == "2001:db8:1:2::/64"            # a scope suffix does not break it
    assert S.normalize_client("::ffff:1.2.3.4") == "1.2.3.4" == S.normalize_client("1.2.3.4")
    assert S.normalize_client("unknown") == "unknown"


def test_rotating_ipv6_addresses_does_not_buy_fresh_budgets(pub):
    _, c = pub
    codes = [c.get("/api/resorts", headers={"Fly-Client-IP": f"2001:db8:9:9::{i:x}"}).status_code for i in range(1, 10)]
    assert codes[:6] == [200] * 6 and 429 in codes[6:]                                  # budget 6: the seventh address is the same client


# ---------- bandwidth: static files and pages ----------
def test_static_files_and_pages_have_a_budget_of_their_own(pub):
    _, c = pub
    h = {"Fly-Client-IP": "5.5.5.5"}
    assert all(c.get("/static/js/shell.js", headers=h).status_code == 200 for _ in range(10))
    r = c.get("/static/js/shell.js", headers=h)
    assert r.status_code == 429 and int(r.headers["retry-after"]) >= 1
    assert c.get("/", headers=h).status_code == 429                                     # pages draw on the same budget
    assert c.get("/healthz", headers=h).status_code == 200                              # the host's health check is never counted
    assert c.get("/static/js/shell.js", headers={"Fly-Client-IP": "6.6.6.6"}).status_code == 200     # someone else is unaffected


def test_the_api_and_the_static_budgets_are_separate(pub):
    _, c = pub
    h = {"Fly-Client-IP": "7.7.7.7"}
    assert all(c.get("/api/resorts", headers=h).status_code == 200 for _ in range(6))
    assert c.get("/api/resorts", headers=h).status_code == 429
    assert c.get("/static/js/shell.js", headers=h).status_code == 200                   # a spent API budget does not block the page's own files


def test_big_static_files_and_payload_reads_cost_several_requests():
    assert S.static_cost("/static/data/terrain/vail.geojson") == S.STATIC_HEAVY_COST
    assert S.static_cost("/static/vendor/maplibre/maplibre-gl.js") == S.STATIC_HEAVY_COST
    assert S.static_cost("/static/js/shell.js") == 1.0 and S.static_cost("/static/data/terrain/dem/vail/10/3/4.png") == 1.0
    assert S.request_cost("/api/hourly/vail") == S.PAYLOAD_COST > 1 and S.request_cost("/api/example/vail") == S.PAYLOAD_COST
    assert S.request_cost("/api/outlook") == 1.0


def test_files_that_never_change_are_cached_by_browsers_and_our_own_scripts_are_not(pub):
    _, c = pub
    assert c.get("/static/vendor/maplibre/maplibre-gl.js").headers["cache-control"] == "public, max-age=86400"
    assert c.get("/static/js/shell.js").headers["cache-control"] == "no-cache"          # an edited script is never served stale
    assert c.get("/static/css/app.css").headers["cache-control"] == "no-cache"


# ---------- what a stranger is told ----------
LEAK = 'OperationalError: connection to server at "aws-0-us-east-1.pooler.supabase.com" (1.2.3.4), port 5432 failed: FATAL: password authentication failed for user "web_ro.abcdefghijklmnop"'


def test_public_error_hides_the_text_on_a_public_site_only():
    assert S.public_error(LEAK, Settings.from_env({"SNOW_ROLE": "web"})) == "unavailable"
    assert S.public_error(LEAK, Settings.from_env({})) == LEAK                          # the owner's own machine keeps the detail
    assert S.public_error(None, Settings.from_env({"SNOW_ROLE": "web"})) is None and S.public_error("", Settings.from_env({})) is None


def test_a_503_while_loading_does_not_carry_the_database_error(pub):
    main, c = pub
    main.svc.ingestor.last_error = LEAK
    r = c.get("/api/outlook")
    assert r.status_code == 503 and "pooler" not in r.text and "web_ro" not in r.text and r.json()["detail"]["error"] == "unavailable"


def test_the_pattern_and_radar_routes_do_not_carry_error_text_either(pub):
    main, c = pub
    main.pattern.data = lambda: None                       # whatever cycle this machine happens to hold, there is none to serve
    main.pattern.error = LEAK
    r = c.get("/api/pattern/meta")
    assert r.status_code == 503 and "pooler" not in r.text and r.json()["detail"]["error"] == "unavailable"
    main.radar.error = LEAK
    r = c.get("/api/radar/manifest")
    assert r.status_code == 200 and "pooler" not in r.text and r.json()["error"] == "unavailable"


def test_the_api_docs_are_not_served_on_a_public_site(pub):
    _, c = pub
    for path in ("/docs", "/redoc", "/openapi.json"):
        assert c.get(path).status_code == 404


def test_security_headers_are_on_every_answer_and_hsts_only_behind_tls(pub):
    _, c = pub
    for path in ("/", "/api/resorts", "/static/vendor/maplibre/maplibre-gl.js", "/robots.txt"):
        r = c.get(path, headers={"Fly-Client-IP": f"9.9.9.{len(path)}"})
        assert r.headers["x-content-type-options"] == "nosniff", path
        assert "frame-ancestors 'self'" in r.headers["content-security-policy"] and r.headers["x-frame-options"] == "SAMEORIGIN"
        assert r.headers["referrer-policy"] == "strict-origin-when-cross-origin"
        assert "strict-transport-security" not in r.headers
    r = c.get("/api/resorts", headers={"X-Forwarded-Proto": "https", "Fly-Client-IP": "8.8.8.8"})
    assert r.headers["strict-transport-security"].startswith("max-age=")


# ---------- near-identical requests are one request ----------
def test_snapping_keeps_every_value_the_pages_send_and_merges_the_rest(pub):
    main, _ = pub
    snap = main.snap_params
    for kw in ({"threshold": 1.0}, {"threshold": 3.0}, {"threshold": 6.0}, {"tt": 6.0}, {"tt": 36.0}, {"orog": 1.0}, {"orog": 1.6}, {"orog": 1.3}):
        assert snap(kw) == kw, kw                                                       # nothing the interface can send changes
    assert snap({"threshold": 3.0001})["threshold"] == snap({"threshold": 2.9})["threshold"] == 3.0
    assert snap({"orog": 1.0049})["orog"] == 1.0 and snap({"tt": 12.4})["tt"] == 12.0
    assert snap({"threshold": 0.01})["threshold"] == 0.5 and snap({"threshold": 59.9})["threshold"] == 60.0     # inside the route's own range
    assert snap({"lat": 39.51, "lon": -106.03}) == {"lat": 39.5, "lon": -106.0}
    assert snap({"lat": 39.5, "lon": -106.0}) == {"lat": 39.5, "lon": -106.0}
    ids = [m["id"] for m in main.MODELS]
    assert snap({"models": ",".join(reversed(ids))})["models"] == "" == snap({"models": ""})["models"]       # every model = no filter
    assert snap({"models": f"{ids[1]},{ids[0]},{ids[1]}"})["models"] == ",".join(sorted(ids[:2]))
    assert snap({"models": "nope"})["models"] == "nope"                                  # unknown names still reach the route, which says 422
    assert snap({"resorts": "vail,aspen,vail,"})["resorts"] == "aspen,vail"
    assert snap({"rid": "vail", "start": 1}) == {"rid": "vail", "start": 1}              # anything else is left alone
