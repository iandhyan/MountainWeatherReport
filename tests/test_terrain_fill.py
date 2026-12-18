"""Days the terrain poll missed (terrain.fill_gaps, ingest step `terrain_gaps`): Saturday takes Friday's record, Sunday takes Monday's.

The live history (2026-12) had 12-07..12-11 and 12-14..12-17 stored: the job missed Sat 12-12 and Sun 12-13."""
from __future__ import annotations

import pytest

from app import ingest_once as I
from app import terrain
from app.archive import Archive


def item(name, status="open", kind="trail", **kw):
    return {"kind": kind, "name": name, "status": status, "difficulty": None, "groomed": None, **kw}


def put_day(a, rid, day, trails, lifts=(), polls=3):
    doc = {"v": 1, "day": day, "polls": polls, "first": 1.0, "last": 2.0, "trail": dict(trails), "lift": dict(lifts)}
    summary = a.kv_get(terrain.days_key(rid)) or {"v": 1, "days": {}}
    summary["days"][day] = {"trail": terrain._counts(doc["trail"]), "lift": terrain._counts(doc["lift"]), "polls": polls}
    a.kv_set_many({terrain.day_key(rid, day): doc, terrain.days_key(rid): summary})


def live_like(tmp_path, rid="winter-park"):
    """Fri 12-11 and Mon 12-14 differ, so a copy can be told from its source."""
    a = Archive(tmp_path / "a.db")
    put_day(a, rid, "2026-12-10", {"Sleepers": "closed"})
    put_day(a, rid, "2026-12-11", {"Sleepers": "open", "Hot Rod": "closed"}, {"Zephyr Express": "open"})           # Friday
    put_day(a, rid, "2026-12-14", {"Sleepers": "open", "Hot Rod": "open"}, {"Zephyr Express": "closed"})           # Monday
    put_day(a, rid, "2026-12-15", {"Sleepers": "open", "Hot Rod": "open"})
    return a


def test_saturday_takes_fridays_data_and_sunday_mondays(tmp_path):
    a = live_like(tmp_path)
    r = terrain.fill_gaps(a, "winter-park")
    assert r["filled"] == [("2026-12-12", "2026-12-11"), ("2026-12-13", "2026-12-14")] and r["skipped"] == [] and r["restored"] == []
    sat = a.kv_get(terrain.day_key("winter-park", "2026-12-12"))
    sun = a.kv_get(terrain.day_key("winter-park", "2026-12-13"))
    assert sat["trail"] == {"Sleepers": "open", "Hot Rod": "closed"} and sat["lift"] == {"Zephyr Express": "open"}
    assert sun["trail"] == {"Sleepers": "open", "Hot Rod": "open"} and sun["lift"] == {"Zephyr Express": "closed"}
    assert (sat["day"], sat["polls"], sat["filled_from"]) == ("2026-12-12", 0, "2026-12-11")
    assert (sun["day"], sun["polls"], sun["filled_from"]) == ("2026-12-13", 0, "2026-12-14")


def test_the_summary_the_chart_reads_gets_matching_entries(tmp_path):
    a = live_like(tmp_path)
    terrain.fill_gaps(a, "winter-park")
    days = a.kv_get(terrain.days_key("winter-park"))["days"]
    assert days["2026-12-12"] == {"trail": [1, 2], "lift": [1, 1], "polls": 0, "filled_from": "2026-12-11"}
    assert days["2026-12-13"] == {"trail": [2, 2], "lift": [0, 1], "polls": 0, "filled_from": "2026-12-14"}
    assert days["2026-12-11"]["polls"] == 3 and "filled_from" not in days["2026-12-11"]           # real days are untouched
    h = terrain.history(a, "winter-park", days=30)
    assert [d["day"] for d in h["days"]] == ["2026-12-10", "2026-12-11", "2026-12-12", "2026-12-13", "2026-12-14", "2026-12-15"]


def test_a_tie_takes_the_later_day_and_a_copy_is_never_a_source(tmp_path):
    a = Archive(tmp_path / "a.db")
    put_day(a, "winter-park", "2026-12-11", {"Sleepers": "closed"})
    put_day(a, "winter-park", "2026-12-15", {"Sleepers": "open"})
    assert terrain.fill_source("2026-12-13", ["2026-12-11", "2026-12-15"]) == "2026-12-15"        # 2 and 2 days: the later one
    r = terrain.fill_gaps(a, "winter-park")
    assert r["filled"] == [("2026-12-12", "2026-12-11"), ("2026-12-13", "2026-12-15"), ("2026-12-14", "2026-12-15")]
    assert terrain.fill_source("2026-12-12", ["2026-12-11", "2026-12-14"]) == "2026-12-11"        # Saturday: Friday is nearer than Monday
    assert terrain.fill_source("2026-12-13", ["2026-12-11", "2026-12-14"]) == "2026-12-14"        # Sunday: Monday is nearer than Friday
    assert terrain.fill_source("2026-12-13", []) is None


def test_a_second_run_writes_nothing(tmp_path):
    a = live_like(tmp_path)
    terrain.fill_gaps(a, "winter-park")
    before = {k: a.kv_get(k) for k in (terrain.days_key("winter-park"), terrain.day_key("winter-park", "2026-12-12"))}
    calls = []
    real = a.kv_set_many
    a.kv_set_many = lambda d: calls.append(d) or real(d)
    assert terrain.fill_gaps(a, "winter-park") == {"filled": [], "restored": [], "skipped": []}
    assert calls == [] and before == {k: a.kv_get(k) for k in before}


def test_nothing_is_written_past_the_newest_polled_day_or_before_the_first(tmp_path):
    a = live_like(tmp_path)
    terrain.fill_gaps(a, "winter-park")
    days = a.kv_get(terrain.days_key("winter-park"))["days"]
    assert min(days) == "2026-12-10" and max(days) == "2026-12-15"                                  # no 12-16, 12-17 invented
    assert a.kv_get(terrain.day_key("winter-park", "2026-12-16")) is None


def test_a_long_outage_stays_a_visible_gap(tmp_path):
    a = Archive(tmp_path / "a.db")
    put_day(a, "winter-park", "2026-12-01", {"Sleepers": "open"})
    put_day(a, "winter-park", "2026-12-10", {"Sleepers": "open"})                                  # 8 missing days: 12-02 .. 12-09
    r = terrain.fill_gaps(a, "winter-park")
    assert r["filled"] == [] and len(r["skipped"]) == 8 and r["skipped"][0] == ("2026-12-02", "gap of 8 days")
    put_day(a, "copper", "2026-12-01", {"Hoodoo": "open"})
    put_day(a, "copper", "2026-12-09", {"Hoodoo": "open"})                                         # 7 missing: the most that is filled
    assert len(terrain.fill_gaps(a, "copper")["filled"]) == 7


def test_a_real_record_is_never_overwritten(tmp_path):
    a = live_like(tmp_path)
    put_day(a, "winter-park", "2026-12-13", {"Sleepers": "closed"}, polls=1)                       # Sunday WAS polled after all
    real = a.kv_get(terrain.day_key("winter-park", "2026-12-13"))
    r = terrain.fill_gaps(a, "winter-park")
    assert r["filled"] == [("2026-12-12", "2026-12-13")]                                            # a tie between Fri and the real Sunday: the later
    assert a.kv_get(terrain.day_key("winter-park", "2026-12-13")) == real


def test_a_record_whose_summary_entry_was_lost_gets_just_the_entry_back(tmp_path):
    a = live_like(tmp_path)
    terrain.fill_gaps(a, "winter-park")
    summary = a.kv_get(terrain.days_key("winter-park"))
    del summary["days"]["2026-12-13"]                                                                # a concurrent poll rewrote the summary
    a.kv_set(terrain.days_key("winter-park"), summary)
    doc_before = a.kv_get(terrain.day_key("winter-park", "2026-12-13"))
    r = terrain.fill_gaps(a, "winter-park")
    assert r == {"filled": [], "restored": ["2026-12-13"], "skipped": []}
    assert a.kv_get(terrain.days_key("winter-park"))["days"]["2026-12-13"]["filled_from"] == "2026-12-14"
    assert a.kv_get(terrain.day_key("winter-park", "2026-12-13")) == doc_before


def test_a_copy_does_not_share_its_maps_with_its_source(tmp_path):
    a = live_like(tmp_path)
    terrain.fill_gaps(a, "winter-park")
    sat = a.kv_get(terrain.day_key("winter-park", "2026-12-12"))
    sat["trail"]["Sleepers"] = "closed"
    a.kv_set(terrain.day_key("winter-park", "2026-12-12"), sat)
    assert a.kv_get(terrain.day_key("winter-park", "2026-12-11"))["trail"]["Sleepers"] == "open"


def test_nothing_else_is_touched(tmp_path):
    a = live_like(tmp_path)
    terrain.store(a, "winter-park", [item("Sleepers")], now=5.0)
    keys_before = {k: a.kv_get(k) for k in (terrain.kv_key("winter-park"),)}
    terrain.fill_gaps(a, "winter-park")
    assert {k: a.kv_get(k) for k in keys_before} == keys_before


def test_an_unknown_resort_or_too_little_history_is_left_alone(tmp_path):
    a = Archive(tmp_path / "a.db")
    assert terrain.fill_gaps(a, "loveland") == {"filled": [], "restored": [], "skipped": []}
    put_day(a, "winter-park", "2026-12-11", {"Sleepers": "open"})
    assert terrain.fill_gaps(a, "winter-park")["filled"] == []


def test_a_filled_day_reads_like_any_other_to_the_share_windows(tmp_path):
    a = live_like(tmp_path)
    put_day(a, "winter-park", "2026-12-14", {"Sleepers": "open", "Hot Rod": "open", "Mary Jane": "closed"}, {"Zephyr Express": "closed"})
    put_day(a, "winter-park", "2026-12-16", {"Sleepers": "open", "Hot Rod": "open", "Mary Jane": "closed"})
    put_day(a, "winter-park", "2026-12-17", {"Sleepers": "open", "Hot Rod": "open", "Mary Jane": "open"})
    terrain.fill_gaps(a, "winter-park")
    out = terrain.window_changes(a, "winter-park")
    by = {w["key"]: w for w in out["windows"]}
    assert by["sunday"]["base"] == "2026-12-13" and by["sunday"]["label"] == "since Sunday" and by["sunday"]["filled_from"] == "2026-12-14"
    assert by["yesterday"]["base"] == "2026-12-16" and by["yesterday"]["filled_from"] is None
    assert [o["name"] for o in by["sunday"]["opened"]] == ["Mary Jane"]            # Sunday's copy of Monday already had Hot Rod open


def test_the_step_is_manual_only_and_reports_what_it_wrote(tmp_path):
    class A:
        def __init__(self, fast=False, only=None):
            self.fast, self.only = fast, only
    assert "terrain_gaps" not in I.STEPS and "terrain_gaps" not in I.FAST and "terrain_gaps" in I.MANUAL
    assert I.parse_steps(A()) == I.STEPS and I.parse_steps(A(fast=True)) == I.FAST
    assert I.parse_steps(A(only="terrain_gaps")) == ("terrain_gaps",)
    assert I.parse_steps(A(only="terrain_gaps", fast=True)) == ("terrain_gaps",)
    assert "terrain_gaps" in I.HANDLERS
    with pytest.raises(SystemExit, match="unknown step"):
        I.parse_steps(A(only="terrain_gap"))
    a = live_like(tmp_path)
    status, detail = terrain.fill_all(a)
    assert status == "stored" and "winter-park: 2026-12-12 <- 2026-12-11, 2026-12-13 <- 2026-12-14" in detail
    assert terrain.fill_all(a) == ("have", "no missing days")


def test_one_resort_failing_does_not_stop_the_others(tmp_path, monkeypatch):
    a = live_like(tmp_path)
    put_day(a, "copper", "2026-12-11", {"Hoodoo": "open"})
    put_day(a, "copper", "2026-12-13", {"Hoodoo": "open"})
    real = terrain.fill_gaps

    def flaky(archive, rid):
        if rid == "winter-park":
            raise RuntimeError("database blip")
        return real(archive, rid)

    monkeypatch.setattr(terrain, "fill_gaps", flaky)
    status, detail = terrain.fill_all(a)
    assert status == "error" and "winter-park: RuntimeError" in detail and "copper: 2026-12-12 <- 2026-12-13" in detail
