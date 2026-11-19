"""A deployment open to strangers: refresh policy, trimmed status, per-client rate limit."""
import pytest
from fastapi import Depends, FastAPI
from fastapi.testclient import TestClient

from app import security as S
from app.config import Settings


# ---------- refresh policy ----------
@pytest.mark.parametrize("env,mode", [
    ({}, "open"),                                                      # the single-user local app, as before
    ({"SNOW_ADMIN_TOKEN": "t"}, "token"),
    ({"SNOW_PUBLIC": "1"}, "closed"),                                  # exposed without a token: nobody may trigger fetches
    ({"SNOW_PUBLIC": "1", "SNOW_ADMIN_TOKEN": "t"}, "token"),
    ({"SNOW_ROLE": "web"}, "closed"),
    ({"SNOW_ROLE": "web", "SNOW_ADMIN_TOKEN": "t"}, "closed"),         # the web tier never fetches, token or not
    ({"SNOW_ROLE": "ingest"}, "open"),
])
def test_refresh_mode(env, mode):
    assert S.refresh_mode(Settings.from_env(env)) == mode


def guarded(settings):
    app = FastAPI()

    @app.post("/refresh", dependencies=[Depends(S.make_refresh_guard(settings))])
    def refresh():
        return {"started": True}
    return TestClient(app)


def test_guard_open_and_closed():
    assert guarded(Settings.from_env({})).post("/refresh").status_code == 200
    r = guarded(Settings.from_env({"SNOW_ROLE": "web"})).post("/refresh")
    assert r.status_code == 403 and "disabled" in r.json()["detail"]


def test_guard_token():
    c = guarded(Settings.from_env({"SNOW_ADMIN_TOKEN": "s3cret"}))
    assert c.post("/refresh").status_code == 401
    assert c.post("/refresh", headers={"Authorization": "Bearer nope"}).status_code == 401
    assert c.post("/refresh", headers={"Authorization": "s3cret"}).status_code == 401           # the Bearer scheme is required
    assert c.post("/refresh", headers={"Authorization": "bearer s3cret"}).status_code == 401    # and compared exactly
    r = c.post("/refresh", headers={"Authorization": "Bearer s3cret"})
    assert r.status_code == 200 and r.json() == {"started": True}
    assert c.post("/refresh").headers["www-authenticate"] == "Bearer"


def test_guard_never_reveals_the_token():
    r = guarded(Settings.from_env({"SNOW_ADMIN_TOKEN": "s3cret-value"})).post("/refresh", headers={"Authorization": "Bearer wrong"})
    assert "s3cret-value" not in r.text and "s3cret-value" not in str(r.headers)


def test_guard_handles_non_ascii_credentials_without_crashing():
    c = guarded(Settings.from_env({"SNOW_ADMIN_TOKEN": "s3cret"}))
    assert c.post("/refresh", headers={"Authorization": "Bearer café".encode("latin-1")}).status_code == 401


# ---------- public status ----------
STATUS = {"state": "ready", "ready": True, "error": "HTTP 500 from https://internal.example/x", "progress": {"done": 1, "total": 2},
          "recent": [{"ts": 1, "kind": "error", "label": "x", "status": 500, "detail": "secret path /srv/app"}],
          "archive": {"rows": 10, "bytes": 5, "file_bytes": 123456, "runs": {"m": 1}},
          "radar": {"on": True, "state": "error", "error": "ConnectionError: host db.internal"},
          "pattern": {"on": True, "error": None}, "hrrr": {"error": "RuntimeError: x"}, "snotel": {"error": None},
          "refresh": {"running": True, "result": {"message": "internal"}}, "usage": {"forecast": 3}}


def test_public_status_hides_internals_but_keeps_what_the_pages_read():
    out = S.public_status(STATUS)
    assert out["recent"] == [] and out["error"] == "unavailable" and "file_bytes" not in out["archive"]
    assert out["radar"]["error"] == "unavailable" and out["hrrr"]["error"] == "unavailable"
    assert out["pattern"]["error"] is None and out["snotel"]["error"] is None
    assert out["refresh"] == {"running": False, "result": None}
    for k in ("state", "ready", "progress", "usage"):                    # keys the pages depend on are untouched
        assert out[k] == STATUS[k]
    assert out["archive"]["rows"] == 10 and out["radar"]["on"] is True
    blob = str(out)
    assert "internal" not in blob and "/srv/app" not in blob


def test_public_status_does_not_modify_its_input():
    import copy
    before = copy.deepcopy(STATUS)
    S.public_status(STATUS)
    assert STATUS == before


def test_public_status_with_no_error_stays_none():
    assert S.public_status({"error": None})["error"] is None


# ---------- rate limiter ----------
class Clock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


def test_burst_then_refusal_then_refill():
    c = Clock()
    rl = S.RateLimiter(60, clock=c)                                     # 1 a second, burst 60
    assert all(rl.allow("a")[0] for _ in range(60))
    ok, wait = rl.allow("a")
    assert not ok and wait == pytest.approx(1.0)
    c.t += 1.0
    assert rl.allow("a")[0] and not rl.allow("a")[0]
    c.t += 3600
    assert all(rl.allow("a")[0] for _ in range(60)) and not rl.allow("a")[0]    # a long idle refills to the burst, not beyond


def test_clients_are_independent_and_a_refusal_spends_nothing():
    c = Clock()
    rl = S.RateLimiter(2, clock=c)
    assert rl.allow("a")[0] and rl.allow("a")[0] and not rl.allow("a")[0]
    assert rl.allow("b")[0]
    for _ in range(100):
        rl.allow("a")                                                  # hammering while refused must not dig a deeper hole
    c.t += 30.0                                                        # one token per 30 s
    assert rl.allow("a")[0]


def test_heavy_requests_cost_more_and_never_exceed_the_burst():
    c = Clock()
    rl = S.RateLimiter(10, clock=c)
    assert rl.allow("a", 5)[0] and rl.allow("a", 5)[0] and not rl.allow("a", 5)[0]
    assert S.RateLimiter(3, clock=c).allow("z", 5)[0]                  # a cost above the whole burst is capped, not impossible
    assert S.request_cost("/api/frames") == S.HEAVY_COST and S.request_cost("/api/pattern/frames") == S.HEAVY_COST
    assert S.request_cost("/api/outlook") == 1.0


def test_memory_is_bounded(monkeypatch):
    monkeypatch.setattr(S, "MAX_CLIENTS", 50)
    c = Clock()
    rl = S.RateLimiter(5, clock=c)
    for i in range(500):
        rl.allow(f"ip{i}")                                             # every one spends a token, so none is "full" yet
        c.t += 0.01
    assert len(rl._b) <= 50
    c.t += 600                                                         # all refilled: idle clients are forgotten first
    for i in range(500, 520):
        rl.allow(f"ip{i}")
    assert len(rl._b) <= 50


def test_the_limiter_is_thread_safe():
    import threading
    rl = S.RateLimiter(1000, clock=lambda: 0.0)                        # time frozen: exactly 1000 tokens exist
    got = []

    def worker():
        got.append(sum(rl.allow("a")[0] for _ in range(100)))
    ts = [threading.Thread(target=worker) for _ in range(20)]
    [t.start() for t in ts]
    [t.join() for t in ts]
    assert sum(got) == 1000


# ---------- the middleware ----------
def limited_app(per_minute, clock):
    app = FastAPI()
    S.add_rate_limit(app, S.RateLimiter(per_minute, clock=clock))

    @app.get("/api/x")
    def x():
        return {"ok": 1}

    @app.get("/api/frames")
    def frames():
        return {"big": 1}

    @app.get("/page")
    def page():
        return {"page": 1}
    return TestClient(app)


def test_middleware_limits_api_calls_only_and_reports_retry_after():
    c = Clock()
    cl = limited_app(3, c)
    assert [cl.get("/api/x").status_code for _ in range(3)] == [200, 200, 200]
    r = cl.get("/api/x")
    assert r.status_code == 429 and r.json() == {"detail": "Too many requests"} and int(r.headers["retry-after"]) >= 1
    assert cl.get("/page").status_code == 200                          # pages are not counted
    c.t += 20.0
    assert cl.get("/api/x").status_code == 200


def test_middleware_charges_heavy_paths_more_and_separates_clients_by_header():
    c = Clock()
    cl = limited_app(10, c)
    assert cl.get("/api/frames", headers={"Fly-Client-IP": "1.1.1.1"}).status_code == 200
    assert cl.get("/api/frames", headers={"Fly-Client-IP": "1.1.1.1"}).status_code == 200
    assert cl.get("/api/frames", headers={"Fly-Client-IP": "1.1.1.1"}).status_code == 429          # 5 + 5 spent the 10
    assert cl.get("/api/frames", headers={"Fly-Client-IP": "2.2.2.2"}).status_code == 200


def test_client_key_prefers_the_proxy_header():
    class Req:
        def __init__(self, headers, host="9.9.9.9"):
            self.headers = headers
            self.client = type("C", (), {"host": host})() if host else None
    assert S.client_key(Req({"fly-client-ip": "1.2.3.4", "x-forwarded-for": "5.6.7.8"})) == "1.2.3.4"
    assert S.client_key(Req({"x-forwarded-for": "5.6.7.8, 10.0.0.1"})) == "5.6.7.8"
    assert S.client_key(Req({})) == "9.9.9.9" and S.client_key(Req({}, host=None)) == "unknown"


# ---------- settings ----------
def test_security_settings_defaults():
    s = Settings.from_env({})
    assert (s.public, s.admin_token, s.rate_limit, s.watch_s) == (False, "", 0, 0)
    w = Settings.from_env({"SNOW_ROLE": "web"})
    assert (w.public, w.rate_limit, w.watch_s) == (True, 240, 300.0)
    p = Settings.from_env({"SNOW_PUBLIC": "1", "SNOW_RATE_LIMIT": "0", "SNOW_ADMIN_TOKEN": " tok "})
    assert (p.public, p.rate_limit, p.admin_token, p.watch_s) == (True, 0, "tok", 0)
    assert Settings.from_env({"SNOW_ROLE": "web", "SNOW_RATE_LIMIT": "30", "SNOW_WATCH_S": "60"}).rate_limit == 30
    assert Settings.from_env({"SNOW_ROLE": "web", "SNOW_WATCH_S": "60"}).watch_s == 60
    with pytest.raises(ValueError):
        Settings.from_env({"SNOW_RATE_LIMIT": "lots"})
