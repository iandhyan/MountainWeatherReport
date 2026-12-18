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


def test_the_first_poll_logs_nothing_then_what_opens_and_closes_is_logged(tmp_path):
    a = Archive(tmp_path / "a.db")
    poll(a, RID, [item("A", "closed"), item("B", "open"), item("Zephyr", "closed", "lift")], DEC6_10AM)
    assert terrain.digest(a)["events"] == []                      # nothing to compare with: a new resort never announces its whole map
    poll(a, RID, [item("A", "open"), item("B", "closed"), item("Zephyr", "open", "lift")], DEC6_10AM + H)
    (e,) = terrain.digest(a, now=DEC6_10AM + 2 * H)["events"]
    assert e["id"] == RID and e["t"] == DEC6_10AM + H
    assert e["o"] == {"trail": ["A"], "lift": ["Zephyr"]} and e["c"] == {"trail": ["B"]}
    assert e["first"] is False                                    # B was open before


def test_the_day_a_resort_goes_from_nothing_open_to_something_is_marked_first(tmp_path):
    a = Archive(tmp_path / "a.db")
    poll(a, RID, [item("A", "closed"), item("B", "closed")], DEC6_10AM)
    poll(a, RID, [item("A", "open"), item("B", "closed")], DEC6_10AM + H)
    assert terrain.digest(a, now=DEC6_10AM + 2 * H)["events"][0]["first"] is True


def test_a_resort_that_was_open_on_an_earlier_day_does_not_open_for_the_first_time_each_morning(tmp_path):
    a = Archive(tmp_path / "a.db")
    poll(a, RID, [item("A", "open"), item("B", "closed")], DEC6_10AM)
    poll(a, RID, [item("A", "closed"), item("B", "closed")], DEC6_10AM + 8 * H)       # trails read closed overnight
    poll(a, RID, [item("A", "open"), item("B", "closed")], DEC6_10AM + 24 * H)        # next morning
    assert terrain.digest(a, now=DEC6_10AM + 25 * H)["events"][0]["first"] is False


def test_an_unchanged_poll_and_a_feed_that_adds_rows_log_nothing(tmp_path):
    a = Archive(tmp_path / "a.db")
    poll(a, RID, [item("A", "closed")], DEC6_10AM)
    poll(a, RID, [item("A", "closed")], DEC6_10AM + H)
    poll(a, RID, [item("A", "closed"), item("Brand new", "open")], DEC6_10AM + 2 * H)
    assert terrain.digest(a)["events"] == []


def test_a_night_poll_does_not_log_lifts_as_closed(tmp_path):
    a = Archive(tmp_path / "a.db")
    poll(a, RID, [item("Zephyr", "open", "lift"), item("A", "open")], DEC6_10AM)
    night = DEC6_10AM + 12 * H                                    # 22:00 in Denver: every lift reads closed
    poll(a, RID, [item("Zephyr", "closed", "lift"), item("A", "open")], night)
    assert terrain.digest(a)["events"] == []
    assert terrain.digest(a)["resorts"][0]["lift"] == [1, 1]


def test_the_log_is_capped_in_entries_names_and_days(tmp_path):
    a = Archive(tmp_path / "a.db")
    names = [f"Run {i}" for i in range(30)]
    poll(a, RID, [item(n, "closed") for n in names], 1_000.0)
    poll(a, RID, [item(n, "open") for n in names], 1_000.0 + H)
    e = a.kv_get(terrain.EVENTS_KEY)["events"][0]
    assert len(e["o"]["trail"]) == terrain.EVENT_NAMES and e["on"]["trail"] == 30
    for i in range(terrain.EVENTS_MAX + 20):                      # flip one run back and forth
        poll(a, RID, [item("Run 0", "closed" if i % 2 else "open")] + [item(n) for n in names[1:]], 1_000.0 + (i + 2) * 60)
    assert len(a.kv_get(terrain.EVENTS_KEY)["events"]) == terrain.EVENTS_MAX
    # an entry older than the window is dropped the next time one is written
    old_t = a.kv_get(terrain.EVENTS_KEY)["events"][0]["t"]
    poll(a, RID, [item("Run 0", "open")] + [item(n) for n in names[1:]], old_t + (terrain.EVENTS_DAYS + 1) * 86400)
    left = a.kv_get(terrain.EVENTS_KEY)["events"]
    assert len(left) == 1 and left[0]["t"] > old_t


def test_the_digest_asks_only_for_recent_events_and_known_resorts(tmp_path, monkeypatch):
    a = Archive(tmp_path / "a.db")
    import time
    now = time.time()
    a.kv_set(terrain.EVENTS_KEY, {"v": 1, "events": [{"t": now - 60, "id": RID, "o": {"trail": ["A"]}, "c": {}},
                                                      {"t": now - 10 * 86400, "id": RID, "o": {"trail": ["Old"]}, "c": {}},
                                                      {"t": now - 60, "id": "nowhere", "o": {"trail": ["X"]}, "c": {}}]})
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
