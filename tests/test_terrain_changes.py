"""What opened since yesterday and since last Sunday (terrain.window_days / window_changes, GET /api/terrain/<id>/changes).

The share clips (scripts/make_share.py) draw these windows, so the days they compare, the labels and the per-feature diff are held here."""
from __future__ import annotations

import pytest

from app import terrain
from app.archive import Archive


def item(name, status="open", kind="trail", **kw):
    return {"kind": kind, "name": name, "status": status, "difficulty": None, "groomed": None, **kw}


def put_day(a, rid, day, items):
    """Store one day document the way record_day does, without going through the clock."""
    doc = {"v": 1, "day": day, "polls": 1, "first": 0, "last": 0, "trail": {}, "lift": {}}
    for it in items:
        doc[it["kind"]][it["name"]] = it["status"]
    summary = a.kv_get(terrain.days_key(rid)) or {"v": 1, "days": {}}
    summary["days"][day] = {"trail": terrain._counts(doc["trail"]), "lift": terrain._counts(doc["lift"]), "polls": 1}
    a.kv_set_many({terrain.day_key(rid, day): doc, terrain.days_key(rid): summary})


# ---------- which days ----------
# 2026-12-17 is a Thursday; 2026-12-13 the Sunday before it.
def test_yesterday_and_last_sunday_are_picked_from_the_stored_days():
    p = terrain.window_days(["2026-12-13", "2026-12-14", "2026-12-16", "2026-12-17"])
    assert p["today"] == "2026-12-17"
    assert [(w["key"], w["base"], w["label"], w["merged"]) for w in p["windows"]] == [
        ("yesterday", "2026-12-16", "since yesterday", False), ("sunday", "2026-12-13", "since Sunday", False)]


def test_a_missing_day_falls_back_to_the_nearest_earlier_one_and_the_label_says_which():
    p = terrain.window_days(["2026-12-11", "2026-12-14", "2026-12-17"])       # no 16th, no Sunday the 13th
    got = {w["key"]: (w["base"], w["label"]) for w in p["windows"]}
    assert got == {"yesterday": ("2026-12-14", "since Dec 14"), "sunday": ("2026-12-11", "since Dec 11")}


def test_a_monday_asks_for_one_day_twice_so_there_is_one_window():
    p = terrain.window_days(["2026-12-12", "2026-12-13", "2026-12-14"])       # Monday the 14th: yesterday is the Sunday
    assert [(w["key"], w["base"], w["merged"]) for w in p["windows"]] == [("yesterday", "2026-12-13", True)]


def test_on_a_sunday_last_sunday_is_seven_days_back():
    p = terrain.window_days(["2026-12-06", "2026-12-12", "2026-12-13"])       # Sunday the 13th
    assert {w["key"]: w["base"] for w in p["windows"]} == {"yesterday": "2026-12-12", "sunday": "2026-12-06"}


def test_one_day_or_none_has_nothing_to_compare_with():
    assert terrain.window_days([]) is None
    assert terrain.window_days(["2026-12-17"]) is None


def test_a_long_gap_compares_with_the_one_old_day_we_have_and_says_so():
    p = terrain.window_days(["2026-12-17", "2026-12-30"])                      # Wednesday the 30th; nothing since the 17th
    assert [(w["key"], w["base"], w["label"], w["merged"]) for w in p["windows"]] == [("yesterday", "2026-12-17", "since Dec 17", True)]


# ---------- the diff ----------
def test_opened_and_closed_names_come_with_the_live_difficulty(tmp_path):
    a = Archive(tmp_path / "a.db")
    put_day(a, "winter-park", "2026-12-16", [item("Zephyr Express", "closed", "lift"), item("Sleepers", "closed"), item("Hot Rod", "open")])
    put_day(a, "winter-park", "2026-12-17", [item("Zephyr Express", "open", "lift"), item("Sleepers", "open"), item("Hot Rod", "closed")])
    terrain.store(a, "winter-park", [item("Sleepers", difficulty="blue"), item("Zephyr Express", kind="lift")], now=1.0)
    out = terrain.window_changes(a, "winter-park")
    assert out["today"] == "2026-12-17" and [w["key"] for w in out["windows"]] == ["yesterday"]
    w = out["windows"][0]
    assert w["opened"] == [{"kind": "lift", "name": "Zephyr Express", "difficulty": None},
                           {"kind": "trail", "name": "Sleepers", "difficulty": "blue"}]
    assert w["closed"] == [{"kind": "trail", "name": "Hot Rod"}]
    assert w["base"] == "2026-12-16" and w["label"] == "since yesterday"


def test_a_name_open_in_the_morning_of_the_base_day_is_not_new(tmp_path):
    """A day document keeps each name's best status of its day, so a run that ran Sunday and is open now did not 'open since Sunday'."""
    a = Archive(tmp_path / "a.db")
    put_day(a, "winter-park", "2026-12-13", [item("Sleepers", "open"), item("Hot Rod", "closed")])       # Sleepers ran at some poll on Sunday
    put_day(a, "winter-park", "2026-12-17", [item("Sleepers", "open"), item("Hot Rod", "open")])
    w = terrain.window_changes(a, "winter-park")["windows"]
    assert [(x["label"], x["merged"], [o["name"] for o in x["opened"]]) for x in w] == [("since Dec 13", True, ["Hot Rod"])]   # one old day: one window


def test_ids_light_map_features_and_a_section_lights_only_its_own_pieces(tmp_path):
    a = Archive(tmp_path / "a.db")
    base = [item("Village Way - Bowl", "closed"), item("Village Way - Switchyard", "closed")]
    put_day(a, "winter-park", "2026-12-16", base)
    put_day(a, "winter-park", "2026-12-17", [item("Village Way - Bowl", "open"), item("Village Way - Switchyard", "closed")])
    w = terrain.window_changes(a, "winter-park")["windows"][0]
    assert w["ids"] == [216511176]                    # the Bowl's one way; the Switchyard's two ways stay dark
    assert [o["name"] for o in w["opened"]] == ["Village Way - Bowl"]


def test_a_lift_that_opened_lights_its_line(tmp_path):
    a = Archive(tmp_path / "a.db")
    geo = terrain.load_geo("winter-park")
    lift = next(f for f in geo["features"] if f["properties"]["kind"] == "lift" and f["properties"].get("name"))
    put_day(a, "winter-park", "2026-12-16", [item(lift["properties"]["name"], "closed", "lift")])
    put_day(a, "winter-park", "2026-12-17", [item(lift["properties"]["name"], "open", "lift")])
    ids = terrain.window_changes(a, "winter-park")["windows"][0]["ids"]
    assert lift["properties"]["id"] in ids


def test_lifts_not_yet_running_are_not_closures_and_a_shut_base_day_is_not_compared_with(tmp_path):
    a = Archive(tmp_path / "a.db")
    lifts = lambda st: [item("Zephyr Express", st, "lift"), item("Super Gauge", st, "lift")]          # noqa: E731
    put_day(a, "winter-park", "2026-12-15", lifts("open"))
    put_day(a, "winter-park", "2026-12-16", lifts("closed"))                    # a shut day
    put_day(a, "winter-park", "2026-12-17", lifts("open"))
    w = terrain.window_changes(a, "winter-park")["windows"][0]
    assert w["opened"] == [] and w["ids"] == [] and w["base"] == "2026-12-16"
    put_day(a, "winter-park", "2026-12-18", lifts("closed"))                    # a morning before they spin up
    assert terrain.window_changes(a, "winter-park")["windows"][0]["closed"] == []


def test_no_history_gives_no_windows_and_an_unknown_resort_is_none(tmp_path):
    a = Archive(tmp_path / "a.db")
    assert terrain.window_changes(a, "loveland") is None
    assert terrain.window_changes(a, "winter-park") == {"id": "winter-park", "today": None, "windows": []}
    put_day(a, "winter-park", "2026-12-17", [item("Sleepers")])
    assert terrain.window_changes(a, "winter-park")["windows"] == []


def test_the_read_is_the_summary_plus_at_most_three_day_documents(tmp_path):
    a = Archive(tmp_path / "a.db")
    for d in ("2026-12-13", "2026-12-14", "2026-12-16", "2026-12-17"):
        put_day(a, "winter-park", d, [item("Sleepers", "open" if d == "2026-12-17" else "closed")])
    seen = []
    real = a.kv_get_many
    a.kv_get_many = lambda keys: seen.append(list(keys)) or real(keys)
    real1 = a.kv_get
    a.kv_get = lambda key: seen.append([key]) or real1(key)
    terrain.window_changes(a, "winter-park")
    day_reads = [k for batch in seen for k in batch if "/day/" in k]
    assert sorted(day_reads) == [terrain.day_key("winter-park", d) for d in ("2026-12-13", "2026-12-16", "2026-12-17")]


def test_the_route_serves_it_and_404s_an_unknown_resort(tmp_path, monkeypatch):
    """Built the way tests/test_front_end_honesty.py builds the app: its own SQLite file and a clean environment, so a developer's
    .env (a live database URL) is never read."""
    import importlib
    import sys
    import app.config
    a = Archive(tmp_path / "a.db")
    put_day(a, "winter-park", "2026-12-16", [item("Sleepers", "closed")])
    put_day(a, "winter-park", "2026-12-17", [item("Sleepers", "open")])
    for k, v in {"SNOW_ARCHIVE": str(tmp_path / "a.db"), "SNOW_DB_URL": " ", "SNOW_OFFLINE": "1", "SNOW_ROLE": "all", "SNOW_POLL": "0",
                 "SNOW_CACHE_DIR": "", "SNOW_STORAGE": "local", "SNOW_RADAR": "0"}.items():
        monkeypatch.setenv(k, v)
    importlib.reload(app.config)
    sys.modules.pop("app.main", None)
    try:
        main = importlib.import_module("app.main")
        from fastapi.testclient import TestClient
        c = TestClient(main.app)
        r = c.get("/api/terrain/winter-park/changes")
        assert r.status_code == 200 and r.json()["windows"][0]["opened"][0]["name"] == "Sleepers"
        assert c.get("/api/terrain/loveland/changes").status_code == 404
    finally:
        sys.modules.pop("app.main", None)
        monkeypatch.undo()
        importlib.reload(app.config)
