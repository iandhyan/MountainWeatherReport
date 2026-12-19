"""The terrain digest (open runs and lifts for every resort) and the log of new terrain. Network-free."""
import pytest

from app import terrain
from app.archive import Archive
from tests.test_terrain import DEC6_10AM, item

RID = "winter-park"
H = 3600


def poll(a, rid, rows, now):
    saved = dict(terrain.PROVIDERS)
    terrain.PROVIDERS.clear()
    terrain.PROVIDERS[rid] = lambda client: rows
    try:
        return terrain.poll(a, None, rid, now)
    finally:
        terrain.PROVIDERS.clear(); terrain.PROVIDERS.update(saved)


def test_the_digest_counts_open_runs_and_lifts_per_resort(tmp_path):
    a = Archive(tmp_path / "a.db")
    poll(a, RID, [item("A"), item("B", "closed"), item("C"), item("Zephyr", "open", "lift"), item("Gondola", "closed", "lift")], DEC6_10AM)
    row = {r["id"]: r for r in terrain.digest(a)["resorts"]}[RID]
    assert row["trail"] == [2, 3] and row["lift"] == [1, 2] and row["name"] == "Winter Park" and row["state"] == "CO"


def test_a_section_listed_twice_counts_once_as_its_most_open_one(tmp_path):
    a = Archive(tmp_path / "a.db")
    poll(a, RID, [item("Bouncer", "closed"), item("Bouncer", "open"), item("Other", "closed")], DEC6_10AM)
    assert terrain.digest(a)["resorts"][0]["trail"] == [1, 2]


# DEC6_10AM is 10:00 in Denver on Sat 2025-12-06; D(n) is n days later at the same hour
def D(n, hour=10):
    return DEC6_10AM + n * 24 * H + (hour - 10) * H


def lifts(status, *names):
    return [item(n, status, "lift") for n in names]


def log(a, now):
    return terrain.digest(a, now=now)["events"]


def test_a_first_day_logs_nothing_and_the_next_one_logs_what_opened(tmp_path):
    a = Archive(tmp_path / "a.db")
    poll(a, RID, [item("A", "closed"), item("B")], D(0))
    poll(a, RID, [item("A"), item("B")], D(0, 12))
    assert log(a, D(0, 13)) == []                                 # nothing to compare with: a new resort never announces its whole map
    poll(a, RID, [item("A"), item("B"), item("C", "closed")], D(1))
    poll(a, RID, [item("A"), item("B"), item("C")], D(1, 12))
    assert log(a, D(1, 13)) == []                                 # C was not listed the day before: a change of feed, not of snow
    poll(a, RID, [item("A"), item("B"), item("C")], D(2))
    poll(a, RID, [item("A", "closed"), item("B"), item("C")], D(3))
    poll(a, RID, [item("A"), item("B"), item("C")], D(4))
    (e,) = [x for x in log(a, D(4, 11)) if x["day"] == "2025-12-10"]
    assert (e["base"], e["t"], e["o"]) == ("2025-12-09", D(4), {"trail": ["A"]})


def test_lifts_reading_closed_before_they_spin_up_are_not_news(tmp_path):
    """The Keystone case: every morning the whole mountain reads closed, an hour later it is open."""
    a = Archive(tmp_path / "a.db")
    for n in range(3):
        poll(a, RID, lifts("open", "Ruby", "Peru", "Ranger") + [item("A")], D(n))
        poll(a, RID, lifts("closed", "Ruby", "Peru", "Ranger") + [item("A", "closed")], D(n + 1, 9))
        assert log(a, D(n + 1, 9)) == []                          # not "3 lifts closed"
        poll(a, RID, lifts("open", "Ruby", "Peru", "Ranger") + [item("A")], D(n + 1))
        assert log(a, D(n + 1, 11)) == []                         # and not "3 lifts opened"


def test_a_day_has_one_entry_of_openings_and_its_closures_arrive_the_next_day(tmp_path):
    a = Archive(tmp_path / "a.db")
    poll(a, RID, [item("A", "closed"), item("B"), item("C", "closed")], D(0))
    poll(a, RID, [item("A"), item("B", "closed"), item("C", "closed")], D(1))
    poll(a, RID, [item("A"), item("B", "closed"), item("C")], D(1, 13))
    (e,) = log(a, D(1, 14))
    assert e["o"] == {"trail": ["A", "C"]} and e["c"] == {} and e["t"] == D(1, 13) and e["first"] is False
    poll(a, RID, [item("A"), item("B", "closed"), item("C")], D(1, 15))       # nothing more: the time does not move
    assert log(a, D(1, 16))[0]["t"] == D(1, 13)
    poll(a, RID, [item("A"), item("B", "closed"), item("C")], D(2))           # the 7th is over
    (e,) = log(a, D(2, 11))
    assert (e["day"], e["o"], e["c"], e["t"]) == ("2025-12-07", {"trail": ["A", "C"]}, {"trail": ["B"]}, D(1, 13))


def test_the_day_a_resort_goes_from_nothing_open_to_something_is_marked_first(tmp_path):
    a = Archive(tmp_path / "a.db")
    poll(a, RID, [item("A", "closed"), item("B", "closed")], D(0))
    poll(a, RID, [item("A"), item("B", "closed")], D(1))
    assert log(a, D(1, 11))[0]["first"] is True


def test_a_day_with_nothing_open_is_not_compared_with(tmp_path):
    """A shut day (or one whose only polls found the lifts stopped) must not make the next day "all new"."""
    a = Archive(tmp_path / "a.db")
    poll(a, RID, lifts("open", "Ruby", "Peru") + [item("A")], D(0))
    poll(a, RID, lifts("closed", "Ruby", "Peru") + [item("A", "closed")], D(1))
    poll(a, RID, lifts("open", "Ruby", "Peru") + [item("A")], D(2))
    assert log(a, D(2, 11)) == []


def test_a_day_of_night_polls_only_does_not_make_every_lift_new(tmp_path):
    a = Archive(tmp_path / "a.db")
    poll(a, RID, [item("Ruby", "open", "lift"), item("A")], D(0))
    poll(a, RID, [item("Ruby", "closed", "lift"), item("A")], D(1, 22))       # lifts not folded in at night
    poll(a, RID, [item("Ruby", "open", "lift"), item("A")], D(2))
    assert log(a, D(2, 11)) == []
    assert terrain.history(a, RID, now=D(2, 11))["opened"] == []


def test_a_first_record_made_only_at_night_does_not_make_every_run_new(tmp_path):
    """Alta, first recorded by one night check with its feed showing every run shut, then 92 runs "opened" the next morning."""
    night = {"trail": [0, 116], "lift": [0, 0], "polls": 1}
    morning = {"trail": [0, 116], "lift": [0, 5], "polls": 3}
    opened = {"trail": [92, 116], "lift": [5, 5], "polls": 4}
    assert terrain.day_base({"2026-12-14": night, "2026-12-15": opened}, "2026-12-15", "trail") is None
    # a daytime check that found it shut is a real comparison: the next openings are news
    assert terrain.day_base({"2026-12-14": morning, "2026-12-15": opened}, "2026-12-15", "trail") == "2026-12-14"


def test_the_resort_history_holds_closures_back_until_the_day_is_over(tmp_path):
    a = Archive(tmp_path / "a.db")
    poll(a, RID, [item("A"), item("B")], D(0))
    poll(a, RID, [item("A"), item("B", "closed")], D(1))
    h = terrain.history(a, RID, now=D(1, 11))
    assert h["complete"] is False and h["closed"] == [] and h["previous"] == "2025-12-06"
    h = terrain.history(a, RID, now=D(2))
    assert h["complete"] is True and h["closed"] == [{"kind": "trail", "name": "B"}]


def test_the_old_poll_to_poll_log_is_dropped_and_rebuilt_from_the_stored_days(tmp_path):
    a = Archive(tmp_path / "a.db")
    for n, rows in enumerate([[item("A"), item("B", "closed")], [item("A", "closed"), item("B")], [item("A"), item("B")]]):
        terrain.record_day(a, RID, rows, now=D(n))
    a.kv_set(terrain.EVENTS_KEY, {"v": 1, "events": [{"t": D(2), "id": RID, "o": {"trail": ["junk"]}, "c": {}}]})
    assert log(a, D(2, 11)) == []                                 # never served, even before the next poll
    poll(a, RID, [item("A"), item("B")], D(2, 11))
    got = [(e["day"], e["o"], e["c"]) for e in log(a, D(2, 12))]
    assert got == [("2025-12-08", {"trail": ["A"]}, {}), ("2025-12-07", {"trail": ["B"]}, {"trail": ["A"]})]


def test_an_entry_added_by_a_job_still_on_the_old_code_does_not_break_the_log(tmp_path):
    a = Archive(tmp_path / "a.db")
    poll(a, RID, [item("A", "closed")], D(0))
    doc = a.kv_get(terrain.EVENTS_KEY)
    a.kv_set(terrain.EVENTS_KEY, {**doc, "events": [{"t": D(0, 11), "id": "copper", "o": {"trail": ["X"]}, "c": {}}]})
    poll(a, RID, [item("A")], D(1))
    assert [(e["id"], e["day"]) for e in log(a, D(1, 11))] == [(RID, "2025-12-07")]


def test_a_feed_that_adds_rows_logs_nothing(tmp_path):
    a = Archive(tmp_path / "a.db")
    poll(a, RID, [item("A", "closed")], D(0))
    poll(a, RID, [item("A", "closed"), item("Brand new", "open")], D(1))
    assert log(a, D(1, 11)) == []


def test_the_log_is_capped_in_entries_names_and_days(tmp_path):
    a = Archive(tmp_path / "a.db")
    names = [f"Run {i}" for i in range(30)]
    poll(a, RID, [item(n, "closed") for n in names], D(0))
    poll(a, RID, [item(n) for n in names], D(1))
    e = a.kv_get(terrain.EVENTS_KEY)["events"][0]
    assert len(e["o"]["trail"]) == terrain.EVENT_NAMES and e["on"]["trail"] == 30
    for n in range(2, terrain.EVENTS_DAYS + 5):                   # one run flips every other day
        poll(a, RID, [item("Run 0", "closed" if n % 2 else "open")] + [item(x) for x in names[1:]], D(n))
    kept = [e["day"] for e in a.kv_get(terrain.EVENTS_KEY)["events"]]
    assert kept == sorted(kept, reverse=True) and len(kept) == len(set(kept)) <= terrain.EVENTS_DAYS


def test_the_digest_asks_only_for_recent_events_and_known_resorts(tmp_path, monkeypatch):
    a = Archive(tmp_path / "a.db")
    import time
    now = time.time()
    a.kv_set(terrain.EVENTS_KEY, {"v": 2, "events": [{"t": now - 60, "day": "d", "id": RID, "o": {"trail": ["A"]}, "c": {}},
                                                      {"t": now - 10 * 86400, "day": "d", "id": RID, "o": {"trail": ["Old"]}, "c": {}},
                                                      {"t": now - 60, "day": "d", "id": "nowhere", "o": {"trail": ["X"]}, "c": {}}]})
    ev = terrain.digest(a, days=7)["events"]
    assert [e["o"]["trail"] for e in ev] == [["A"]]


def test_the_route_is_declared_before_the_resort_route():
    from app import main
    paths = [getattr(r, "path", "") for r in main.app.routes]
    assert paths.index("/api/terrain/summary") < paths.index("/api/terrain/{rid}")


# ---------------------------------------------------------------- front end: the digest reaches the main pages
from pathlib import Path                                                    # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
_js = lambda n: (ROOT / "static" / "js" / n).read_text(encoding="utf-8")   # noqa: E731


def test_outlook_and_the_resort_page_show_open_terrain_and_new_terrain():
    out, res, lst = _js("outlook.js"), _js("resort.js"), _js("resorts.js")
    assert "terrainDigest()" in out and "drawTerrain(dg)" in out and "inScope(r.id)" in out and "inScope(e.id)" in out
    assert "'New terrain'" in out and "'Open now'" in out
    assert "terrainDigest()" in res and "drawTerrainNow(dg, r.name)" in res and "e.id === RID" in res
    assert "terrainDigest()" in lst and "rl-new" in lst
    sh = _js("shell.js")
    assert "/api/terrain/summary" in sh and "function terrainEvent(" in sh
    assert "?tab=terrain" in sh                                             # an alert opens the resort's map and history


def test_a_missing_digest_leaves_terrain_out_instead_of_failing_the_page():
    sh = _js("shell.js")
    body = sh[sh.index("async function terrainDigest()"):sh.index("const plural")]
    assert "return null" in body and "e.loading || e.paused" in body


def test_the_pages_carry_the_new_names():
    nav = _js("shell.js")
    for label in ("'Overview'", "'Open terrain'", "'Forecast changes'", "'Model accuracy'", "'How it works'"):
        assert label in nav, label
    assert "setTitle('Overview'" in _js("outlook.js")
    assert "<title>Rope Drop Report" in (ROOT / "static" / "pages" / "outlook.html").read_text(encoding="utf-8")


def test_the_digest_says_since_when_a_resort_has_been_recorded(tmp_path):
    """So a page can say a record is only starting instead of "nothing has opened or closed"."""
    a = Archive(tmp_path / "a.db")
    poll(a, RID, [item("A")], D(0))
    assert terrain.digest(a, now=D(0))["resorts"][0]["since"] == "2025-12-06"
    poll(a, RID, [item("A")], D(3))
    assert terrain.digest(a, now=D(3))["resorts"][0]["since"] == "2025-12-06"
