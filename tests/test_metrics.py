"""Request timing: percentile maths, bounded memory, route templating, Server-Timing, and who may read /api/metrics."""
import pytest
from fastapi import Depends, FastAPI
from fastapi.testclient import TestClient

from app import metrics as M
from app import security as S
from app.config import Settings


def test_percentile():
    v = [1.0, 2.0, 3.0, 4.0, 5.0]
    assert M.percentile(v, 0.5) == 3.0
    assert M.percentile(v, 1.0) == 5.0
    assert M.percentile(v, 0.25) == 2.0
    assert M.percentile([7.0], 0.95) == 7.0
    assert M.percentile([], 0.5) is None


def make():
    m = M.Metrics(ring=5)
    app = FastAPI()

    @app.get("/api/item/{rid}")
    def item(rid: str):
        with M.db_timer():
            pass
        M.note_cache("miss")
        return {"rid": rid}

    @app.get("/page")
    def page():
        return {"ok": True}

    M.add_measurement(app, m)
    return m, TestClient(app)


def test_routes_are_aggregated_by_template_not_by_url():
    m, cl = make()
    for rid in ("vail", "aspen", "alta"):
        cl.get(f"/api/item/{rid}")
    routes = m.snapshot()["routes"]
    assert list(routes) == ["/api/item/{rid}"]
    assert routes["/api/item/{rid}"]["requests"] == 3
    assert routes["/api/item/{rid}"]["status"] == {"2xx": 3}


def test_server_timing_is_on_api_answers_only_and_counts_queries():
    _, cl = make()
    r = cl.get("/api/item/vail")
    st = r.headers["server-timing"]
    assert "total;dur=" in st and '1 queries' in st and 'cache;desc="miss"' in st
    assert "server-timing" not in cl.get("/page").headers


def test_the_ring_buffer_is_bounded():
    m = M.Metrics(ring=5)
    sc = M.RequestScope()
    for i in range(50):
        m.record_request("/api/x", 200, i / 1000, sc)
        m.record_db(0.001)
    snap = m.snapshot()
    assert snap["routes"]["/api/x"]["requests"] == 50                # counts are exact
    assert len(m._routes["/api/x"].durations) == 5 and len(m._db) == 5  # memory is not
    assert snap["routes"]["/api/x"]["max_ms"] == 49.0


def test_the_route_table_is_bounded():
    m = M.Metrics()
    sc = M.RequestScope()
    for i in range(500):
        m.record_request(f"/r{i}", 404, 0.001, sc)
    assert len(m.snapshot()["routes"]) <= 201


def test_cache_hit_rate_per_route():
    m = M.Metrics()
    for outcome in ("miss", "hit", "hit", "hit"):
        sc = M.RequestScope()
        sc.cache = outcome
        m.record_request("/api/x", 200, 0.01, sc)
    assert m.snapshot()["routes"]["/api/x"]["cache_hit_rate"] == 0.75


def test_db_time_outside_a_request_still_lands_in_the_histogram():
    m = M.Metrics()
    m.record_db(0.002)
    m.record_db(0.004, ok=False)
    db = m.snapshot()["db"]
    assert db["queries"] == 2 and db["errors"] == 1


def test_boot_to_ready_is_reported_once():
    m = M.Metrics()
    assert m.snapshot()["boot_to_ready_s"] is None
    m.mark_ready()
    first = m.ready_at
    m.mark_ready()
    assert m.ready_at == first and m.snapshot()["boot_to_ready_s"] is not None


# ---------- who may read /api/metrics ----------
@pytest.mark.parametrize("env,mode", [
    ({}, "open"),
    ({"SNOW_PUBLIC": "1"}, "closed"),
    ({"SNOW_ROLE": "web"}, "closed"),
    ({"SNOW_ROLE": "web", "SNOW_ADMIN_TOKEN": "t"}, "token"),         # unlike refresh, a read-only report may be opened on the web tier
    ({"SNOW_ADMIN_TOKEN": "t"}, "token"),
])
def test_metrics_mode(env, mode):
    assert S.metrics_mode(Settings.from_env(env)) == mode


def guarded(env):
    app = FastAPI()

    @app.get("/api/metrics", dependencies=[Depends(S.make_metrics_guard(Settings.from_env(env)))])
    def report():
        return {"ok": True}
    return TestClient(app)


def test_metrics_guard():
    assert guarded({}).get("/api/metrics").status_code == 200
    assert guarded({"SNOW_ROLE": "web"}).get("/api/metrics").status_code == 403
    tok = guarded({"SNOW_ROLE": "web", "SNOW_ADMIN_TOKEN": "s3cret"})
    assert tok.get("/api/metrics").status_code == 401
    assert tok.get("/api/metrics", headers={"Authorization": "Bearer wrong"}).status_code == 401
    assert tok.get("/api/metrics", headers={"Authorization": "Bearer s3cret"}).status_code == 200
