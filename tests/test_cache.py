"""The response cache: what is reused, what invalidates it, and that it stays bounded."""
import threading
import time

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app import metrics
from app.cache import Entry, ResponseCache, cached


class Clock:
    def __init__(self):
        self.t = 0.0

    def __call__(self):
        return self.t


def entry(n=10, version="v1", expires=None):
    return Entry(b"x" * n, '"e"', version, expires)


# ---------- the store ----------
def test_get_returns_what_was_put_and_misses_for_another_version():
    c = ResponseCache(1000)
    c.put(("a", ()), entry())
    assert c.get(("a", ()), "v1") is not None
    assert c.get(("a", ()), "v2") is None                       # a new forecast run: the old answer is gone
    assert c.get(("a", ()), "v1") is None                       # and was dropped, not just skipped


def test_ttl_expiry_uses_the_clock():
    clock = Clock()
    c = ResponseCache(1000, clock=clock)
    c.put(("a", ()), entry(expires=60.0))
    clock.t = 59.0
    assert c.get(("a", ()), "v1") is not None
    clock.t = 60.0
    assert c.get(("a", ()), "v1") is None


def test_byte_cap_evicts_least_recently_used_and_never_exceeds_the_cap():
    c = ResponseCache(100)
    for i in range(6):
        c.put((i, ()), entry(30))
        assert c.stats()["bytes"] <= 100
    assert c.get((0, ()), "v1") is None and c.get((5, ()), "v1") is not None
    assert c.stats()["evictions"] >= 3


def test_recent_use_protects_an_entry_from_eviction():
    c = ResponseCache(100)
    c.put(("old", ()), entry(40))
    c.put(("mid", ()), entry(40))
    c.get(("old", ()), "v1")                                    # touch: "mid" is now the oldest
    c.put(("new", ()), entry(40))
    assert c.get(("old", ()), "v1") is not None and c.get(("mid", ()), "v1") is None


def test_an_answer_bigger_than_half_the_cap_is_not_kept():
    c = ResponseCache(100)
    assert c.put(("big", ()), entry(60)) is False
    assert c.stats()["entries"] == 0


def test_purge_drops_other_versions_and_expired_entries():
    clock = Clock()
    c = ResponseCache(1000, clock=clock)
    c.put(("old", ()), entry(version="v1"))
    c.put(("cur", ()), entry(version="v2"))
    c.put(("ttl", ()), entry(version="v2", expires=5.0))
    clock.t = 10.0
    assert c.purge("v2") == 2
    assert c.get(("cur", ()), "v2") is not None


# ---------- the decorator ----------
def make_app(cache, version=lambda: "v1", ttl=None):
    app = FastAPI()
    calls = []

    @app.get("/n")
    @cached(lambda: cache, version, ttl=ttl, name="n")
    def n(a: int = 1, b: str = "x"):
        calls.append((a, b))
        return {"a": a, "b": b, "calls": len(calls)}

    @app.get("/boom")
    @cached(lambda: cache, version, name="boom")
    def boom():
        calls.append("boom")
        raise ValueError("no")
    return app, calls


def test_second_identical_request_is_served_from_the_cache():
    c = ResponseCache(10_000)
    app, calls = make_app(c)
    cl = TestClient(app)
    first, second = cl.get("/n?a=2"), cl.get("/n?a=2")
    assert first.json() == second.json() and len(calls) == 1
    assert c.stats()["hits"] == 1 and c.stats()["misses"] == 1


def test_default_and_explicit_parameters_share_an_entry():
    c = ResponseCache(10_000)
    app, calls = make_app(c)
    cl = TestClient(app)
    cl.get("/n")
    cl.get("/n?a=1&b=x")                                        # FastAPI passes the same arguments either way
    assert len(calls) == 1


def test_different_parameters_get_different_entries():
    c = ResponseCache(10_000)
    app, calls = make_app(c)
    cl = TestClient(app)
    cl.get("/n?a=1")
    cl.get("/n?a=2")
    assert len(calls) == 2


def test_a_new_dataset_version_recomputes():
    c = ResponseCache(10_000)
    ver = ["v1"]
    app, calls = make_app(c, version=lambda: ver[0])
    cl = TestClient(app)
    cl.get("/n")
    ver[0] = "v2"
    cl.get("/n")
    assert len(calls) == 2


def test_no_dataset_yet_bypasses_the_cache():
    c = ResponseCache(10_000)
    app, calls = make_app(c, version=lambda: None)
    cl = TestClient(app)
    cl.get("/n")
    cl.get("/n")
    assert len(calls) == 2 and c.stats()["entries"] == 0


def test_errors_are_not_cached():
    c = ResponseCache(10_000)
    app, calls = make_app(c)
    cl = TestClient(app, raise_server_exceptions=False)
    assert cl.get("/boom").status_code == 500
    assert cl.get("/boom").status_code == 500
    assert calls == ["boom", "boom"] and c.stats()["entries"] == 0


def test_cache_off_runs_the_function_every_time():
    app, calls = make_app(None)
    cl = TestClient(app)
    cl.get("/n")
    cl.get("/n")
    assert len(calls) == 2


def test_etag_and_304():
    c = ResponseCache(10_000)
    app, calls = make_app(c)
    metrics.add_measurement(app, metrics.Metrics())            # the middleware hands the request's If-None-Match to the cache
    cl = TestClient(app)
    r = cl.get("/n")
    etag = r.headers["etag"]
    assert "max-age" in r.headers["cache-control"]
    again = cl.get("/n", headers={"If-None-Match": etag})
    assert again.status_code == 304 and again.content == b""
    assert cl.get("/n", headers={"If-None-Match": '"other"'}).status_code == 200


def test_concurrent_identical_requests_compute_once():
    c = ResponseCache(10_000)
    app = FastAPI()
    calls, gate = [], threading.Event()

    @app.get("/slow")
    @cached(lambda: c, lambda: "v1", name="slow")
    def slow():
        calls.append(1)
        gate.wait(5)
        return {"ok": True}

    cl = TestClient(app)
    out = []
    threads = [threading.Thread(target=lambda: out.append(cl.get("/slow").status_code)) for _ in range(5)]
    for t in threads:
        t.start()
    time.sleep(0.3)                                            # all five are waiting on the one computation
    gate.set()
    for t in threads:
        t.join(10)
    assert out == [200] * 5 and len(calls) == 1


# ---------- a flood of requests that all miss ----------
def test_only_a_few_answers_are_computed_at_once_and_a_waiter_gets_a_503_not_a_hang():
    import pytest
    from fastapi import HTTPException
    c = ResponseCache(100_000, max_misses=1, wait_s=0.2)
    release, started = threading.Event(), threading.Event()

    @cached(lambda: c, lambda: "v1", ttl=None)
    def slow(n: int):
        started.set()
        release.wait(5)
        return {"n": n}

    @cached(lambda: c, lambda: "v1", ttl=None)
    def quick(n: int):
        return {"n": n}

    quick(n=1)                                                    # already cached: needs no slot
    t = threading.Thread(target=lambda: slow(n=1))
    t.start()
    assert started.wait(5)
    with pytest.raises(HTTPException) as e:
        slow(n=2)                                                 # a different key: needs a slot, none free
    assert e.value.status_code == 503 and e.value.headers["Retry-After"]
    assert quick(n=1).status_code == 200                          # the answers already held keep being served while the slot is busy
    assert c.stats()["refused"] == 1
    release.set()
    t.join(5)
    assert slow(n=2).status_code == 200                           # the slot came back


def test_a_failing_computation_gives_its_slot_back():
    import pytest
    c = ResponseCache(100_000, max_misses=1, wait_s=0.2)

    @cached(lambda: c, lambda: "v1", ttl=None)
    def boom(n: int):
        raise ValueError("bad")

    for _ in range(3):
        with pytest.raises(ValueError):
            boom(n=1)                                             # three failures in a row: were the slot leaked, the second would be a 503


def test_normalize_makes_near_identical_requests_one_entry_and_one_computation():
    calls = []

    @cached(lambda: c, lambda: "v1", ttl=None, normalize=lambda kw: {**kw, "x": round(kw["x"])})
    def f(x: float):
        calls.append(x)
        return {"x": x}
    c = ResponseCache(100_000)
    for x in (3.0, 3.0001, 2.9, 3.2):
        f(x=x)
    assert calls == [3]                                           # the function also ran with the snapped value, so the entry is true for all
    assert c.stats()["entries"] == 1 and c.stats()["hits"] == 3


def test_no_slot_limit_by_default():
    c = ResponseCache(1000)
    with c.slot():
        with c.slot():
            with c.slot():
                pass
