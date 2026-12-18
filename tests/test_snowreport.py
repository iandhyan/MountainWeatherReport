"""The resort's own snow report (new snow in 24 h / 48 h / 7 days, base depth, season total): parsed from the feed the Terrain poll
already reads, stored once per change, served as the resort said it. Network-free; the sample is a trimmed real Mtn Powder answer."""
import importlib
import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from app import snowreport, terrain
from app.archive import Archive

ROOT = Path(__file__).resolve().parent.parent

WP = {"LastUpdate": "2026-12-15T12:27:49-0700", "BaseConditions": "Powder", "Report": "--", "SeasonTotalIn": "63",
      "PreferredBaseReporting": "base", "TotalTrailsMakingSnow": 0, "SnowMakingActive": "false",
      "BaseArea": {"BaseIn": "18", "Last24HoursIn": "6", "Last48HoursIn": "8", "Last7DaysIn": "15"},
      "MidMountainArea": {"BaseIn": "20", "Last24HoursIn": "6", "Last48HoursIn": "8", "Last7DaysIn": "15"},
      "SummitArea": {"BaseIn": "--", "Last24HoursIn": "--", "Last48HoursIn": "--", "Last7DaysIn": "--"},
      "AllMountain": {"Last24HoursIn": "6", "Last48HoursIn": "8", "Last7DaysIn": "15"}}


def utc(y, mo, d, h, mi=7):
    return datetime(y, mo, d, h, mi, tzinfo=timezone.utc).timestamp()


# ---------------------------------------------------------------- parsing
def test_parse_keeps_the_resorts_numbers_and_leaves_out_what_it_does_not_report():
    r = snowreport.parse(WP)
    assert r["areas"]["base"] == {"base_in": 18, "new24_in": 6, "new48_in": 8, "new7d_in": 15}
    assert "summit" not in r["areas"]                                       # "--" in every field: not a zero, not shown
    assert r["all"] == {"new24_in": 6, "new48_in": 8, "new7d_in": 15}
    assert r["season_in"] == 63 and r["headline"] == "base" and r["conditions"] == "Powder"
    assert r["snowmaking"] is False and r["making_trails"] is None
    assert r["reported"] == datetime(2026, 12, 15, 12, 27, 49, tzinfo=timezone(timedelta(hours=-7))).timestamp()


def test_a_real_zero_stays_a_zero_and_dashes_become_nothing():
    assert snowreport.num("0") == 0 and snowreport.num("0.5") == 0.5
    for bad in ("--", "", None, "N/A", "abc", "nan", "-3", "5000"):
        assert snowreport.num(bad) is None, bad
    r = snowreport.parse({**WP, "AllMountain": {"Last24HoursIn": "0", "Last48HoursIn": "1", "Last7DaysIn": "9"}})
    assert r["all"]["new24_in"] == 0                                         # no new snow is a number the page must show


def test_a_feed_with_no_numbers_has_no_report():
    assert snowreport.parse(None) is None and snowreport.parse("--") is None
    assert snowreport.parse({"BaseConditions": "Powder", "Report": "Great day", "AllMountain": {"Last24HoursIn": "--"}}) is None


def test_the_headline_area_falls_back_to_one_that_has_numbers():
    only_mid = {**WP, "PreferredBaseReporting": "summit", "BaseArea": {}, "SummitArea": {}}      # preferred area is empty
    assert snowreport.parse(only_mid)["headline"] == "mid"


def test_snowmaking_and_its_trail_count():
    r = snowreport.parse({**WP, "SnowMakingActive": "true", "TotalTrailsMakingSnow": 41})
    assert r["snowmaking"] is True and r["making_trails"] == 41


# ---------------------------------------------------------------- the adapter and the poll
def feeds(feed):
    from tests.test_terrain import FakeFeeds
    return FakeFeeds({terrain.MTNFEED_CONFIG.format(path="winter-park"): {"bearerToken": "SECRET-TOKEN", "resortIds": [5]},
                      terrain.MTNPOWDER_FEED: feed})


def mp(report=None):
    from tests.test_terrain import MP
    resort = dict(MP["Resorts"][0])
    if report is not None:
        resort["SnowReport"] = report
    return {"Resorts": [resort]}


def test_the_adapter_adds_the_report_without_a_second_request_and_clean_items_drops_it():
    f = feeds(mp(WP))
    rows = list(terrain.mtnpowder("winter-park")(f))
    assert len(f.calls) == 2                                                  # the widget config and the feed: same as before
    assert [r["kind"] for r in rows].count("snow_report") == 1
    assert all(r["kind"] in ("trail", "lift") for r in terrain.clean_items(rows))     # the status document never holds it


def test_a_feed_without_a_report_adds_nothing():
    assert all(r["kind"] != "snow_report" for r in terrain.mtnpowder("winter-park")(feeds(mp())))


def test_poll_stores_the_report_apart_from_the_status_and_only_when_it_changes(tmp_path):
    a = Archive(tmp_path / "a.db")
    f = feeds(mp(WP))
    assert terrain.poll(a, f, "winter-park", now=utc(2026, 12, 15, 19))[0] == "stored"
    doc = a.kv_get(snowreport.key("winter-park"))
    assert doc["report"]["season_in"] == 63 and "SECRET" not in json.dumps(doc)
    assert all(i["kind"] in ("trail", "lift") for i in terrain.load(a, "winter-park")["items"])
    writes = []
    orig = a.kv_set
    a.kv_set = lambda k, v: (writes.append(k), orig(k, v))[1]
    terrain.poll(a, f, "winter-park", now=utc(2026, 12, 15, 20))               # an hour later, nothing new
    assert not [k for k in writes if k.startswith("snow/")]                   # no write when the report is the same
    newer = {**WP, "LastUpdate": "2026-12-16T05:30:00-0700", "AllMountain": {"Last24HoursIn": "3", "Last48HoursIn": "9", "Last7DaysIn": "18"}}
    terrain.poll(a, feeds(mp(newer)), "winter-park", now=utc(2026, 12, 16, 12))
    assert a.kv_get(snowreport.key("winter-park"))["report"]["all"]["new24_in"] == 3


def test_each_resort_day_keeps_its_last_report_and_the_history_is_pruned(tmp_path):
    a = Archive(tmp_path / "a.db")
    r1 = snowreport.parse(WP)
    r2 = snowreport.parse({**WP, "AllMountain": {"Last24HoursIn": "2", "Last48HoursIn": "8", "Last7DaysIn": "15"}})
    snowreport.store(a, "winter-park", r1, "2026-12-15")
    snowreport.store(a, "winter-park", r2, "2026-12-15")                      # the same day again: the later report replaces it
    days = a.kv_get(snowreport.days_key("winter-park"))["days"]
    assert list(days) == ["2026-12-15"] and days["2026-12-15"]["new24_in"] == 2 and days["2026-12-15"]["base_in"] == 18
    for i in range(snowreport.KEEP_DAYS + 5):                                 # a long run of days cannot grow without bound
        snowreport.store(a, "winter-park", {**r1, "season_in": i}, f"2030-01-{1 + i % 28:02d}-{i}")
    assert len(a.kv_get(snowreport.days_key("winter-park"))["days"]) == snowreport.KEEP_DAYS


def test_a_failed_snow_report_write_never_costs_the_terrain_status(tmp_path, monkeypatch):
    a = Archive(tmp_path / "a.db")
    monkeypatch.setattr(snowreport, "store", lambda *x, **k: (_ for _ in ()).throw(RuntimeError("boom")))
    with pytest.raises(RuntimeError):
        terrain.poll(a, feeds(mp(WP)), "winter-park", now=utc(2026, 12, 15, 19))
    assert terrain.load(a, "winter-park")["items"]                            # stored before the report was touched


def test_view_serves_the_stored_report_and_recent_days_or_an_honest_none(tmp_path):
    a = Archive(tmp_path / "a.db")
    assert snowreport.view(a, "copper") == {"report": None, "fetched": None, "days": []}
    snowreport.store(a, "winter-park", snowreport.parse(WP), "2026-12-14", now=1000.0)
    snowreport.store(a, "winter-park", snowreport.parse({**WP, "SeasonTotalIn": "70"}), "2026-12-15", now=2000.0)
    v = snowreport.view(a, "winter-park", days=1)
    assert v["report"]["season_in"] == 70 and v["fetched"] == 2000.0
    assert [d["day"] for d in v["days"]] == ["2026-12-15"]                    # the newest day only, when asked for one


def test_every_mtn_powder_resort_is_covered_by_the_same_adapter():
    kinds = {p.stem: json.loads(p.read_text())["feed"]["kind"] for p in (ROOT / "app" / "terrain_data" / "resorts").glob("*.json")}
    assert {r for r, k in kinds.items() if k == "mtnpowder"} == {"arapahoe-basin", "deer-valley", "solitude", "steamboat", "sugarbush", "winter-park"}


# ---------------------------------------------------------------- the route
@pytest.fixture
def web(tmp_path, monkeypatch):
    import app.config
    for k, v in {"SNOW_ARCHIVE": str(tmp_path / "a.db"), "SNOW_DB_URL": " ", "SNOW_OFFLINE": "1", "SNOW_ROLE": "all", "SNOW_POLL": "0",
                 "SNOW_CACHE_DIR": "", "SNOW_STORAGE": "local", "SNOW_RADAR": "0"}.items():
        monkeypatch.setenv(k, v)
    importlib.reload(app.config)
    sys.modules.pop("app.main", None)
    main = importlib.import_module("app.main")
    from fastapi.testclient import TestClient
    yield main, TestClient(main.app)
    sys.modules.pop("app.main", None)
    monkeypatch.undo()
    importlib.reload(app.config)


def test_route_serves_a_report_null_for_a_resort_without_one_and_404_for_a_stranger(web):
    main, cl = web
    r = cl.get("/api/snowreport/copper")
    assert r.status_code == 200 and r.json() == {"report": None, "fetched": None, "days": []}
    assert cl.get("/api/snowreport/not-a-resort").status_code == 404
    snowreport.store(main.archive, "winter-park", snowreport.parse(WP), "2026-12-15", now=1000.0)
    got = cl.get("/api/snowreport/winter-park").json()
    assert got["report"]["all"]["new24_in"] == 6 and got["days"][0]["day"] == "2026-12-15"


# ---------------------------------------------------------------- the page
JS = (ROOT / "static" / "js" / "resort.js").read_text(encoding="utf-8")


def _fn(name: str) -> str:
    start = JS.index(name)
    return JS[start:JS.index("\n}\n", start) + 3]


def test_the_page_names_who_reported_it_and_when_and_shows_it_as_given():
    f = _fn("function drawReported(")
    assert "`Reported by ${name}`" in f and "R.reported" in f and "ago(" in f       # the source and its own timestamp
    assert "Number.isInteger(v)" in JS                                              # 6 stays "6″", not "6.0″"
    assert "`Updated" in f and "Update time not given" in f                          # never implies freshness it cannot show


def test_a_resort_without_a_report_gets_no_box_and_no_stray_text():
    assert "if (!R)" in _fn("function drawReported(") and "return null" in _fn("function drawReported(")
    assert "if (reported) body.append(reported)" in JS                              # append(null) would print the word "null"


def test_a_failed_report_request_does_not_fail_the_page_but_a_paused_one_still_says_so():
    f = _fn("async function snowReport(")
    assert "e.paused" in f and "e.loading" in f and "return null" in f


def test_the_report_row_has_a_layout_that_collapses_on_a_phone():
    css = (ROOT / "static" / "css" / "app.css").read_text(encoding="utf-8")
    assert ".tiles.five { grid-template-columns: repeat(5" in css
    assert ".tiles, .events, .tiles.five { grid-template-columns: minmax(0, 1fr); }" in css
