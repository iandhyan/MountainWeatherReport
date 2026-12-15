"""The Terrain page's "Published map": the resort's own trail-map image, with the names printed on it located in image pixels.
Network-free. No coordinates are involved: names are matched to the status feed by name only."""
import importlib
import importlib.util
import json
import sys
from pathlib import Path

import pytest

from app import terrain
from app.archive import Archive

ROOT = Path(__file__).resolve().parent.parent


def item(name, status="open", kind="trail", **kw):
    return {"kind": kind, "name": name, "status": status, "difficulty": None, "groomed": None, **kw}


# ---------------------------------------------------------------- the committed labels files
WITH_MAP = [r for r in terrain.RESORT_IDS if "map" in terrain.load_config(r)]      # resorts with a published map set up


@pytest.mark.parametrize("rid", WITH_MAP)
def test_labels_file_is_well_formed(rid):
    doc = terrain.load_labels(rid)
    assert doc, f"{rid} has no labels file"
    m, labels = doc["map"], doc["labels"]
    assert m["file"].endswith(".jpg") and m["w"] > 1000 and m["h"] > 1000 and m["page"].startswith("https://") and "(c)" in m["credit"]
    assert len(labels) > 30                                                # small hills have small maps (Eldora)
    assert 0 <= m["bearing"] < 360                                           # `build_trail_map.py bearing` was run
    assert len({l["id"] for l in labels}) == len(labels)
    for l in labels:
        assert l["kind"] in ("trail", "lift") and l["text"].strip()
        assert 0 <= l["cx"] <= m["w"] and 0 <= l["cy"] <= m["h"], l
        assert 0 < l["w"] <= 400 and 0 < l["h"] <= 120 and -90 <= l["angle"] <= 90, l
    assert sum(1 for l in labels if l["kind"] == "lift") >= 4


# ---------------------------------------------------------------- joining names on the image to the status feed
@pytest.mark.parametrize("rid", WITH_MAP)
def test_every_label_lights_up_when_the_feed_says_so(tmp_path, rid):
    labels = terrain.load_labels(rid)["labels"]
    a = Archive(tmp_path / "a.db")
    # a section row ("March Hare Upper") lights the labels its sections file lists, so the feed needs those rows too
    rows = [item(l["text"], "open", l["kind"]) for l in labels] + [
        item(n, "open") for n, spec in terrain._sections_doc(rid).items() if not n.startswith("_") and n != "cuts" and spec.get("labels")]
    terrain.store(a, rid, rows, now=7.0)
    v = terrain.label_view(a, rid)
    assert v["available"] is True and v["fetched"] == 7.0
    assert all(f["status"] == "open" and f["matched"] != "none" for f in v["features"])
    assert v["unmatched"] == [] and v["map"]["file"] == terrain.load_labels(rid)["map"]["file"]


def test_label_view_without_status_draws_nothing_lit_and_unknown_resort_is_none(tmp_path):
    a = Archive(tmp_path / "a.db")
    v = terrain.label_view(a, "copper")
    assert v["available"] is False and v["fetched"] is None and all(f["status"] == "unknown" for f in v["features"])
    assert terrain.label_view(a, "loveland") is None


def test_label_view_unmatched_names_and_kind_rule(tmp_path):
    a = Archive(tmp_path / "a.db")
    first = next(l for l in terrain.load_labels("winter-park")["labels"] if l["kind"] == "trail")
    terrain.store(a, "winter-park", [item(first["text"], "closed"), item("Not On This Map", "open"),
                                     item("The Gondola", "open", kind="trail")], now=1.0)      # a trail named like a lift must not light the lift
    v = terrain.label_view(a, "winter-park")
    assert "Not On This Map" in v["unmatched"]
    by = {f["id"]: f["status"] for f in v["features"]}
    gondola = next(l for l in terrain.load_labels("winter-park")["labels"] if l["text"] == "The Gondola" and l["kind"] == "lift")
    assert by[gondola["id"]] == "unknown"


def test_label_view_survives_a_database_error():
    class Down:
        def kv_get(self, key):
            raise RuntimeError("database unreachable")
    v = terrain.label_view(Down(), "copper")
    assert v["available"] is False and v["labels"]


# ---------------------------------------------------------------- the image: local folder first, then the configured store
class S:
    def __init__(self, storage="local"):
        self.storage = storage


def test_map_image_prefers_the_local_folder_then_the_bucket(tmp_path, monkeypatch):
    import app.blobstore as bs
    monkeypatch.setitem(bs.LOCAL_DIRS, "maps", tmp_path)
    name = terrain.load_labels("copper")["map"]["file"]
    assert terrain.map_image(S(), "copper") is None and terrain.map_image(S(), "loveland") is None
    (tmp_path / name).write_bytes(b"\xff\xd8local")
    assert terrain.map_image(S(), "copper") == b"\xff\xd8local"
    (tmp_path / name).unlink()
    asked = []

    class Remote:
        def get(self, n):
            asked.append(n)
            return b"\xff\xd8remote"
    monkeypatch.setattr(bs, "open_store", lambda settings, ns: asked.append(ns) or Remote())
    assert terrain.map_image(S("r2"), "copper") == b"\xff\xd8remote" and asked == ["maps", name]
    assert terrain.map_image(S("local"), "copper") is None        # a local setup never reaches for a bucket


# ---------------------------------------------------------------- routes
@pytest.fixture
def web(tmp_path, monkeypatch):
    """app.main against a throwaway archive (never data/archive.db or a database named by .env), offline, with an empty maps folder."""
    import app.blobstore as bs
    import app.config
    for k, v in {"SNOW_ARCHIVE": str(tmp_path / "a.db"), "SNOW_DB_URL": " ", "SNOW_OFFLINE": "1", "SNOW_ROLE": "all", "SNOW_POLL": "0",
                 "SNOW_CACHE_DIR": "", "SNOW_STORAGE": "local", "SNOW_RADAR": "0"}.items():
        monkeypatch.setenv(k, v)
    maps = tmp_path / "maps"
    maps.mkdir()
    monkeypatch.setitem(bs.LOCAL_DIRS, "maps", maps)

    def make(extra=None):
        for k, v in (extra or {}).items():
            monkeypatch.setenv(k, v)
        importlib.reload(app.config)
        sys.modules.pop("app.main", None)
        main = importlib.import_module("app.main")
        from fastapi.testclient import TestClient
        return main, TestClient(main.app), maps
    yield make
    sys.modules.pop("app.main", None)
    monkeypatch.undo()
    importlib.reload(app.config)


def test_routes(web):
    main, cl, maps = web()
    lst = {r["id"]: r for r in cl.get("/api/terrain").json()["resorts"]}
    assert lst["copper"]["published_map"] and lst["winter-park"]["published_map"]
    for rid in ("copper", "winter-park"):                                   # the topo view opens turned like the painting:
        assert lst[rid]["bearing"] == terrain.map_bearing(rid)              # both are drawn from the valley, looking roughly south
        assert 135 <= lst[rid]["bearing"] <= 225
    r = cl.get("/api/terrain/copper/labels")
    assert r.status_code == 200
    j = r.json()
    assert j["available"] is False and len(j["labels"]) > 100 and j["map"]["credit"]
    assert cl.get("/api/terrain/loveland/labels").status_code == 404
    assert cl.get("/api/terrain/copper/map").status_code == 404           # no image rendered yet
    (maps / j["map"]["file"]).write_bytes(b"\xff\xd8\xff\xe0fake-jpeg")
    r = cl.get("/api/terrain/copper/map")
    assert r.status_code == 200 and r.headers["content-type"] == "image/jpeg" and r.content.startswith(b"\xff\xd8")
    assert "max-age" in r.headers["cache-control"]
    assert cl.get("/api/terrain/loveland/map").status_code == 404


def test_history_route(web):
    main, cl, maps = web()
    j = cl.get("/api/terrain/eldora/history").json()
    assert j["id"] == "eldora" and j["days"] == [] and j["opened"] == [] and j["latest"] is None   # nothing stored yet
    terrain.record_day(main.archive, "eldora", [{"kind": "lift", "name": "Alpenglow", "status": "open"}], now=1765040400.0)
    j = cl.get("/api/terrain/eldora/history", params={"days": 7}).json()
    assert j["days"] == [{"day": "2025-12-06", "trail": [0, 0], "lift": [1, 1], "polls": 1}]
    assert cl.get("/api/terrain/loveland/history").status_code == 404
    assert cl.get("/api/terrain/eldora/history", params={"days": 0}).status_code == 422


def test_the_published_map_can_be_turned_off(web):
    main, cl, maps = web({"SNOW_TERRAIN_MAPS": "0"})
    lst = cl.get("/api/terrain").json()["resorts"]
    assert all(not r["published_map"] for r in lst)
    assert all(r["bearing"] for r in lst if terrain.load_labels(r["id"]))   # the topo view still opens turned like the trail map (resorts that have one)
    assert cl.get("/api/terrain/copper/labels").status_code == 404 and cl.get("/api/terrain/copper/map").status_code == 404
    assert cl.get("/api/terrain/copper").status_code == 200               # the topo view is unaffected


# ---------------------------------------------------------------- scripts/build_trail_map.py
def load_script(name):
    spec = importlib.util.spec_from_file_location(name, ROOT / "scripts" / f"{name}.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_tiles_cover_the_whole_map_area():
    b = load_script("build_trail_map")
    for rid, size in (("winter-park", (3000, 2113)), ("copper", (3600, 2908))):
        tiles = b.grid(rid, size)
        x1 = int(size[0] * b.MAPS[rid]["map_x1"])
        for x in range(0, x1, 37):
            for y in range(0, size[1], 41):
                assert any(t["x0"] <= x < t["x1"] and t["y0"] <= y < t["y1"] for t in tiles), (rid, x, y)
        assert all(t["x1"] - t["x0"] <= b.TILE_W and t["y1"] - t["y0"] <= b.TILE_H for t in tiles)


def test_merge_joins_tiles_and_drops_the_same_name_seen_twice(tmp_path, monkeypatch):
    b = load_script("build_trail_map")
    monkeypatch.setattr(b, "WORK", tmp_path)
    monkeypatch.setattr(b, "LABELS", tmp_path / "out")
    (tmp_path / "copper_grid.json").write_text(json.dumps({"image": [3600, 2908], "tiles": [
        {"id": "r0c0", "x0": 0, "y0": 0, "x1": 1100, "y1": 800}, {"id": "r0c1", "x0": 970, "y0": 0, "x1": 2070, "y1": 800}]}))
    (tmp_path / "copper_tiles.json").write_text(json.dumps({
        "r0c0": [{"t": "Sleepers", "k": "trail", "x": 1000, "y": 300, "w": 80, "h": 14, "a": -20}, {"t": "Zephyr Express", "k": "lift", "x": 100, "y": 50, "w": 120, "h": 20}],
        "r0c1": [{"t": "Sleeper's", "k": "trail", "x": 40, "y": 305, "w": 80, "h": 14, "a": -20}, {"t": "Sleepers", "k": "trail", "x": 600, "y": 300, "w": 80, "h": 14}]}))
    b.merge("copper")
    doc = json.loads((tmp_path / "out" / "copper_labels.json").read_text(encoding="utf-8"))
    names = [(l["text"], l["cx"], l["cy"]) for l in doc["labels"]]
    assert sorted(names) == sorted([("Sleepers", 1000, 300), ("Sleepers", 1570, 300), ("Zephyr Express", 100, 50)])   # the overlap duplicate is gone
    assert [l["id"] for l in doc["labels"]] == [1, 2, 3] and doc["map"]["w"] == 3600 and doc["map"]["file"] == "copper.jpg"
    (tmp_path / "copper_tiles.json").write_text(json.dumps({"r9c9": []}))
    with pytest.raises(SystemExit):
        b.merge("copper")


def test_fit_bearing_recovers_the_turn_of_a_painted_map():
    """Names placed by turning, scaling and shifting the lines' midpoints (plus a few misplaced ones) give back the turn."""
    import math
    import random
    b = load_script("build_trail_map")
    rnd = random.Random(7)
    for want in (0, 90, 181, 197, 300):
        th = math.radians(-want)                                             # the page shows the map turned by -bearing
        feats, labels = [], []
        for i in range(40):
            lon, lat = -105.8 + rnd.uniform(-0.03, 0.03), 39.88 + rnd.uniform(-0.03, 0.03)
            feats.append({"properties": {"name": f"Run {i}", "kind": "trail"},
                          "geometry": {"type": "LineString", "coordinates": [[lon - 0.001, lat], [lon, lat], [lon + 0.001, lat]]}})
            x, y = lon * math.cos(math.radians(39.88)), -lat
            cx, cy = 9000 * (x * math.cos(th) - y * math.sin(th)) + 5e5, 9000 * (x * math.sin(th) + y * math.cos(th)) + 4e5
            if i % 10 == 0:                                                  # a name printed somewhere else entirely
                cx, cy = cx + rnd.uniform(-400, 400), cy + rnd.uniform(-400, 400)
            labels.append({"text": f"Run {i}", "kind": "trail", "cx": cx, "cy": cy})
        labels.append({"text": "Run 1", "kind": "lift", "cx": 0, "cy": 0})  # the kind must match too
        got, used = b.fit_bearing(labels, feats)
        assert abs((got - want + 180) % 360 - 180) <= 1 and used >= 20, (want, got)
    with pytest.raises(SystemExit):
        b.fit_bearing(labels[:5], feats)


def test_box_rotates_about_the_label_centre():
    b = load_script("build_trail_map")
    pts = b.box({"cx": 100, "cy": 100, "w": 40, "h": 10, "angle": 90})
    xs, ys = [p[0] for p in pts], [p[1] for p in pts]
    assert (round(max(xs) - min(xs)), round(max(ys) - min(ys))) == (10, 40)


def test_no_anthropic_api_use_in_the_repo_scripts_or_app():
    """Owner's rule: the names are read off the image in a Claude Code session, never through an API key."""
    for p in list((ROOT / "scripts").glob("*.py")) + list((ROOT / "app").glob("*.py")):
        if p.name == "test_terrain_map.py":
            continue
        text = p.read_text(encoding="utf-8").lower()
        assert "anthropic" not in text and "api_key" not in text.replace("api-key", ""), p.name


# ---------------------------------------------------------------- scripts/upload_trail_maps.py, against the local fake of the bucket
def test_upload_puts_the_image_in_the_maps_namespace_and_the_site_can_read_it_back(tmp_path, monkeypatch):
    import app.blobstore as bs
    from app.config import Settings
    from tests.fake_r2 import RO, RW, FakeR2
    up = load_script("upload_trail_maps")
    monkeypatch.setitem(bs.LOCAL_DIRS, "maps", tmp_path)
    name = terrain.load_labels("copper")["map"]["file"]
    f = FakeR2()
    try:
        env = {"SNOW_STORAGE": "r2", "SNOW_R2_ENDPOINT": f.url, "SNOW_R2_BUCKET": f.bucket}
        writer = Settings.from_env({**env, "SNOW_ROLE": "ingest", "SNOW_R2_ACCESS_KEY_ID": RW[0], "SNOW_R2_SECRET_ACCESS_KEY": RW[1]})
        with pytest.raises(SystemExit, match="missing"):
            up.upload(writer, ["copper"])                                    # nothing rendered yet
        (tmp_path / name).write_bytes(b"\xff\xd8jpeg-bytes")
        assert up.upload(writer, ["copper"]) == [f"{name} (0.0 MB)"]
        reader = Settings.from_env({**env, "SNOW_ROLE": "web", "SNOW_CACHE_DIR": str(tmp_path / "vol"),
                                    "SNOW_R2_ACCESS_KEY_ID": RO[0], "SNOW_R2_SECRET_ACCESS_KEY": RO[1]})
        (tmp_path / name).unlink()                                           # no local copy: the web tier must get it from the bucket
        assert terrain.map_image(reader, "copper") == b"\xff\xd8jpeg-bytes"
    finally:
        f.close()
    with pytest.raises(SystemExit, match="SNOW_STORAGE=r2"):
        up.upload(Settings.from_env({}), ["copper"])
