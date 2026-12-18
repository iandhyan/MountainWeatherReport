"""Radar frames and pattern cycles round-trip through either store; a web-only reader follows what the builder writes."""
import json
import time
from datetime import datetime, timedelta, timezone

import numpy as np
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app import pattern as P
from app import radar as R
from app.blobstore import CachedStore, LocalStore, R2Store, SupabaseStore
from tests.fake_r2 import RO, RW, FakeR2
from tests.fake_supabase import KEY, FakeSupabase


@pytest.fixture
def fake():
    f = FakeSupabase()
    yield f
    f.close()


@pytest.fixture
def r2():
    f = FakeR2()
    yield f
    f.close()


@pytest.fixture(params=["local", "supabase", "r2"])
def mk(request, tmp_path, fake, r2):
    """mk(namespace, key=True) -> a fresh handle on the same underlying storage (writer, or the web tier's reader: key-less for
    Supabase, a read-only token behind the volume cache for R2, as open_store builds them)."""
    def make(ns, key=True):
        if request.param == "local":
            return LocalStore(tmp_path / ns)
        if request.param == "r2":
            if key:
                return R2Store(r2.url, r2.bucket, ns, *RW, backoff=0.01)
            return CachedStore(R2Store(r2.url, r2.bucket, ns, *RO, backoff=0.01), tmp_path / "volume" / ns)
        return SupabaseStore(fake.url, fake.bucket, ns, key=KEY if key else "")
    make.kind = request.param
    make.fake = fake
    return make


class Counting:
    """Wraps a store and records which names were written."""

    def __init__(self, inner):
        self.inner, self.puts = inner, []

    def put(self, name, *a, **kw):
        self.puts.append(name)
        return self.inner.put(name, *a, **kw)

    def __getattr__(self, k):
        return getattr(self.inner, k)


# ============================== radar ==============================
T0 = datetime(2026, 11, 19, 12, tzinfo=timezone.utc)


@pytest.fixture
def radar_net(monkeypatch):
    """No network: two fixed runs, a tiny grid for every frame."""
    state = {"hrrr": T0, "gfs": T0}
    monkeypatch.setattr(R, "latest_runs", lambda now=None: (state["hrrr"], state["gfs"]))
    monkeypatch.setattr(R, "fetch_refc", lambda url: b"")
    monkeypatch.setattr(R, "decode", lambda b: (None, None, None))
    monkeypatch.setattr(R, "regrid_hrrr", lambda lat, lon, dbz, fill=None, domain=None: np.full((6, 6), 35.0, np.float32))
    monkeypatch.setattr(R, "regrid_gfs", lambda lat, lon, dbz, domain=None: np.full((6, 6), 35.0, np.float32))
    return state


def frame_files(store, area="west"):
    east = area == "east"
    return [n for n in store.list() if R.FRAME_RE.match(n) and n.startswith("east_") == east]


def test_radar_build_writes_frames_and_manifest_to_the_store(mk, radar_net):
    store = mk("radar")
    svc = R.RadarService(store=store, workers=4)
    m = svc.build(T0 + timedelta(hours=1))
    names = frame_files(store)
    assert len(names) == len(m["frames"]) > 40 and "manifest.json" in store.list()
    for fr in m["frames"]:
        name = fr["url"].rsplit("/", 1)[1]
        assert name in names
        assert fr["url"] == (f"/api/radar/frames/{name}" if store.public_url(name) is None else store.public_url(name))   # R2 is private
    png = store.get(names[0])
    assert png[:8] == b"\x89PNG\r\n\x1a\n"
    assert json.loads(store.get("manifest.json"))["runs"]["HRRR"] == R._iso(T0)
    if mk.kind == "supabase":                                       # immutable frames, short-lived manifest
        assert mk.fake.objects["radar/" + names[0]]["cache"] == R.FRAME_CACHE
        assert mk.fake.objects["radar/manifest.json"]["cache"] == R.MANIFEST_CACHE
        assert mk.fake.objects["radar/" + names[0]]["type"] == "image/png"


def test_radar_second_build_reuses_frames_and_a_new_run_replaces_the_old_ones(mk, radar_net):
    store = Counting(mk("radar"))
    svc = R.RadarService(store=store, workers=4)
    svc.build(T0 + timedelta(hours=1))
    first = set(frame_files(store))
    store.puts.clear()
    svc.build(T0 + timedelta(hours=1, minutes=30))                  # same runs: nothing to render
    assert store.puts == ["manifest.json", "manifest_east.json"]
    radar_net["hrrr"] = radar_net["gfs"] = T0 + timedelta(hours=6)   # the next synoptic run lands
    svc.build(T0 + timedelta(hours=7))
    now = set(frame_files(store))
    assert now and not (now & first)                                 # every old frame was removed, only after the manifest moved on
    assert all(R.FRAME_RE.match(n) for n in now)


def test_radar_builds_an_eastern_area_beside_the_western_one(mk, radar_net):
    store = mk("radar")
    svc = R.RadarService(store=store, workers=4)
    west = svc.build(T0 + timedelta(hours=1))
    east = json.loads(store.get("manifest_east.json"))
    assert (west["area"], east["area"]) == ("west", "east") and west["runs"] == east["runs"]
    assert {f["url"].rsplit("/", 1)[1] for f in east["frames"]} == set(frame_files(store, "east"))
    assert len(east["frames"]) >= len(west["frames"])                 # the eastern day starts two hours earlier
    assert svc.snapshot("east")["bounds"] == east["bounds"] != svc.snapshot()["bounds"]
    web = R.RadarService(store=mk("radar", key=False), follow=True)
    assert web.snapshot("east")["frames"] and web.snapshot("west")["frames"]


def test_radar_downloads_each_message_once_for_both_areas(mk, radar_net, monkeypatch):
    urls = []
    monkeypatch.setattr(R, "fetch_refc", lambda url: urls.append(url) or b"")
    store = mk("radar")
    R.RadarService(store=store, workers=1).build(T0 + timedelta(hours=1))
    own = [u for u in urls if "hrrr" in u]
    assert own and len(own) == len(set(own))
    assert len(urls) - len(own) <= len(set(u for u in urls if "gfs" in u)) + len(own)      # a GFS hour: once as a frame, once as the fill


def test_radar_run_rebuilds_when_the_eastern_manifest_is_missing(mk, radar_net):
    store = mk("radar")
    R.RadarService(store=store, workers=4).build(T0 + timedelta(hours=1))
    store.delete(["manifest_east.json"])
    fresh = R.RadarService(store=mk("radar"), workers=4)
    built = []
    fresh.build = lambda now=None: built.append(1)
    fresh._run(False)
    assert built == [1]


def test_radar_build_does_not_delete_what_is_not_a_frame(mk, radar_net):
    store = mk("radar")
    store.put("notes.txt", b"keep me")
    R.RadarService(store=store, workers=4).build(T0 + timedelta(hours=1))
    assert store.get("notes.txt") == b"keep me"


def test_radar_run_skips_a_rebuild_when_the_stored_manifest_is_current(mk, radar_net):
    svc = R.RadarService(store=mk("radar"), workers=4)
    svc.build(T0 + timedelta(hours=1))
    fresh = R.RadarService(store=mk("radar"), workers=4)            # a new process (e.g. the next cron run) finds the manifest
    assert fresh.state == "ready" and len(fresh.snapshot()["frames"]) > 40
    built = []
    fresh.build = lambda now=None: built.append(1)
    fresh._run(False)
    assert built == []                                              # same HRRR/GFS runs: nothing to do


def test_radar_web_tier_follows_the_builders_manifest(mk, radar_net):
    builder = R.RadarService(store=mk("radar"), workers=4)
    web = R.RadarService(store=mk("radar", key=False), follow=True)
    assert web.snapshot()["frames"] == [] and web.state == "idle"
    builder.build(T0 + timedelta(hours=1))
    web._manifest_checked = 0                                       # the refresh interval has passed
    snap = web.snapshot()
    assert len(snap["frames"]) > 40 and snap["runs"]["HRRR"] == R._iso(T0) and web.state == "ready"
    radar_net["hrrr"] = radar_net["gfs"] = T0 + timedelta(hours=6)
    builder.build(T0 + timedelta(hours=7))
    assert web.snapshot()["runs"]["HRRR"] == R._iso(T0)             # within the refresh interval: no store round trip
    web._manifest_checked = 0
    assert web.snapshot()["runs"]["HRRR"] == R._iso(T0 + timedelta(hours=6))


def test_radar_web_tier_survives_an_unreachable_store(radar_net):
    class Down:
        local = False
        def get(self, name): raise ConnectionError("no route")
        def public_url(self, name): return "http://x/" + name
    web = R.RadarService(store=Down(), follow=True)
    assert web.snapshot()["frames"] == [] and "ConnectionError" in web.error


def test_radar_frame_route_serves_local_files_and_redirects_to_a_bucket(mk, radar_net):
    store = mk("radar")
    svc = R.RadarService(store=store, workers=4)
    m = svc.build(T0 + timedelta(hours=1))
    if mk.kind == "r2":                                            # a private bucket: the web tier serves frames from its volume
        svc = R.RadarService(store=mk("radar", key=False), follow=True)
    app = FastAPI()
    app.include_router(R.make_router(svc))
    c = TestClient(app, follow_redirects=False)
    name = m["frames"][0]["url"].rsplit("/", 1)[1]
    r = c.get(f"/api/radar/frames/{name}")
    if mk.kind in ("local", "r2"):
        assert r.status_code == 200 and r.headers["content-type"] == "image/png" and r.content[:4] == b"\x89PNG"
    else:
        assert r.status_code == 307 and r.headers["location"] == store.public_url(name)
    for bad in ("manifest.json", "hrrr_x.png", "..%5Cx.png"):
        assert c.get(f"/api/radar/frames/{bad}").status_code == 404
    assert c.get("/api/radar/manifest").json()["frames"][0]["url"] == m["frames"][0]["url"]


# ============================== pattern ==============================
NY, NX = 4, 5
CYCLE = datetime(2026, 11, 19, 6, tzinfo=timezone.utc)


@pytest.fixture
def pattern_net(monkeypatch):
    """No network: every hour returns a constant field whose value is the cycle's hour, so cycles are distinguishable."""
    lat, lon = np.linspace(65, 20, NY), np.linspace(190, 300, NX)
    cur = {"v": 0.0}

    def fake_step(cycle, f):
        return {k: np.full((NY, NX), cur["v"] + f, np.float32) for k in P.KEYS if k != "z500_anom"}, (lat, lon)
    monkeypatch.setattr(P, "_fetch_step", fake_step)
    monkeypatch.setattr(P, "ensure_climatology", lambda store=None: None)
    return cur


def test_pattern_build_writes_the_cycle_then_the_pointer(mk, pattern_net):
    store = mk("pattern")
    name = P.build_cycle(CYCLE, workers=2, store=store)
    assert name == "gefs_2026111906.npz" and store.list() == ["gefs_2026111906.npz", "latest.json"]
    assert json.loads(store.get("latest.json"))["name"] == name
    d = P.load_cycle(store.get(name))
    assert d["z500"].shape == (len(P.HOURS), NY, NX) and float(d["init"][0]) == CYCLE.timestamp() and "z500_anom" not in d
    assert P.latest_stored(store) == name
    if mk.kind == "supabase":
        assert mk.fake.objects["pattern/" + name]["cache"] == "max-age=31536000"
        assert mk.fake.objects["pattern/latest.json"]["cache"] == "max-age=60"


def test_pattern_keeps_only_the_newest_cycles_and_never_prunes_unrelated_files(mk, pattern_net):
    store = mk("pattern")
    store.put("clim500.npz", b"clim")
    for h in (0, 6, 12, 18):
        P.build_cycle(CYCLE.replace(hour=h), workers=2, store=store, keep=2)
    cycles = [n for n in store.list() if P.CYCLE_RE.match(n)]
    assert cycles == ["gefs_2026111912.npz", "gefs_2026111918.npz"]
    assert store.get("clim500.npz") == b"clim" and P.latest_stored(store) == "gefs_2026111918.npz"


def test_latest_stored_falls_back_to_listing_when_there_is_no_pointer(tmp_path):
    s = LocalStore(tmp_path)                                         # e.g. a folder of cycles from before pointers existed
    assert P.latest_stored(s) is None
    s.put("gefs_2026111906.npz", b"x")
    s.put("gefs_2026111812.npz", b"x")
    assert P.latest_stored(s) == "gefs_2026111906.npz"
    s.put("latest.json", b"not json")
    assert P.latest_stored(s) == "gefs_2026111906.npz"              # a broken pointer is ignored
    s.put("latest.json", json.dumps({"name": "../../etc/passwd"}).encode())
    assert P.latest_stored(s) == "gefs_2026111906.npz"              # and so is a pointer to a name that is not a cycle


def test_pattern_poller_stores_a_cycle_once(mk, pattern_net, monkeypatch):
    monkeypatch.setattr(P, "latest_cycle", lambda now=None: CYCLE)
    p = P.Pattern(store=mk("pattern"))
    assert p.check_once() == "stored" and p.check_once() == "have" and p.error is None


def test_pattern_web_reader_loads_the_cycle_and_follows_new_ones(mk, pattern_net):
    writer = mk("pattern")
    P.build_cycle(CYCLE, workers=2, store=writer)
    reader = Counting(mk("pattern", key=False))
    web = P.Pattern(store=reader)
    d1 = web.data()
    assert d1 is not None and float(d1["init"][0]) == CYCLE.timestamp()
    assert web.data() is d1                                          # cached: same object back
    pattern_net["v"] = 1000.0
    P.build_cycle(CYCLE.replace(hour=12), workers=2, store=writer)
    if mk.kind in ("supabase", "r2"):
        assert web.data() is d1                                      # inside the refresh interval: no round trip, still the old cycle
        web._checked = 0
    d2 = web.data()
    assert d2 is not d1 and float(d2["init"][0]) == CYCLE.replace(hour=12).timestamp() and float(d2["z500"][0, 0, 0]) == 1000.0


def test_pattern_reader_with_nothing_stored_and_with_an_unreachable_store(mk):
    assert P.Pattern(store=mk("pattern", key=False)).data() is None

    class Down(LocalStore):
        local = False
        def get(self, name): raise ConnectionError("no route")
    p = P.Pattern(store=Down("nowhere"))
    assert p.data() is None and "ConnectionError" in p.error


def test_pattern_reader_keeps_serving_the_loaded_cycle_if_the_store_goes_away(tmp_path, pattern_net):
    s = LocalStore(tmp_path)
    P.build_cycle(CYCLE, workers=2, store=s)
    p = P.Pattern(store=s)
    d = p.data()

    class Flaky(LocalStore):
        local = False
        def get(self, name): raise TimeoutError("slow")
    p.store, p._checked = Flaky(tmp_path), 0
    assert p.data() is d and "TimeoutError" in p.error


def test_climatology_is_read_from_the_store_when_present(tmp_path):
    s = LocalStore(tmp_path)
    s.put(P.CLIM_NAME, P._npz_bytes(z=np.ones((365, 2, 2), np.float32), lat=np.array([20.0, 21.0]), lon=np.array([190.0, 191.0])))
    c = P.ensure_climatology(s)
    assert c["z"].shape == (365, 2, 2) and list(c["lat"]) == [20.0, 21.0]


def test_anomaly_layer_is_added_when_a_climatology_exists(tmp_path, monkeypatch, pattern_net):
    lat, lon = np.linspace(65, 20, NY), np.linspace(190, 300, NX)
    clim = {"z": np.full((365, NY, NX), 5000.0, np.float32), "lat": lat, "lon": lon}
    monkeypatch.setattr(P, "ensure_climatology", lambda store=None: clim)
    s = LocalStore(tmp_path)
    P.build_cycle(CYCLE, workers=2, store=s)
    d = P.load_cycle(s.get("gefs_2026111906.npz"))
    assert "z500_anom" in d and np.allclose(d["z500_anom"][0], d["z500"][0] - 5000.0)
