"""Alta's status adapter (app/terrain_feeds/alta_status.py), with a trimmed copy of the data the lift-and-terrain page embeds."""
import json

import pytest

from app import terrain
from app.terrain_feeds import alta_status

LIFTS = [
    {"id": 2, "name": "Sunnyside", "open": True, "notes": None,
     "runs": [{"name": "Patsey Marley", "open": True, "groomed": False, "difficulty": "green", "notes": ""},
              {"name": "Crooked Mile", "open": True, "groomed": True, "difficulty": "green", "notes": "Closes at 3:30 PM for race training."}]},
    {"id": 3, "name": "Supreme", "open": False, "notes": "Opens at 10 AM when the road is clear.",
     "runs": [{"name": "Crooked Mile", "open": False, "groomed": True, "difficulty": "green", "notes": ""},
              {"name": "Challenger", "open": False, "groomed": False, "difficulty": "black", "notes": None},
              {"name": "Nordic Ski Track - 3km", "open": True, "groomed": True, "difficulty": "green", "notes": None},
              {"name": "Summer Road", "open": False, "groomed": False, "difficulty": None, "notes": None}]},
]


def page(lifts=None, body="<html><script>\nwindow.Alta = %s;\nwindow.Other = 1;</script></html>"):
    return body % json.dumps({"DST": False, "liftStatus": {"lifts": LIFTS if lifts is None else lifts, "accessGates": [], "terrainAreas": []}})


class FakeClient:
    def __init__(self, text):
        self.text, self.calls = text, []

    def get_text(self, url, params, kind, label):
        self.calls.append(url)
        return self.text


def run(text):
    return alta_status.adapter({"kind": "alta_status", "url": "https://example.test/status"})(FakeClient(text))


def test_alta_items_come_from_the_embedded_page_data():
    items = run(page())
    by = {(i["kind"], i["name"]): i for i in items}
    assert by[("lift", "Sunnyside")]["status"] == "open" and by[("lift", "Supreme")]["status"] == "closed"
    assert by[("trail", "Patsey Marley")] == {"kind": "trail", "name": "Patsey Marley", "status": "open", "raw": "open",
                                              "difficulty": "green", "groomed": False, "note": ""}
    assert by[("trail", "Challenger")]["difficulty"] == "black" and by[("trail", "Challenger")]["status"] == "closed"
    assert by[("trail", "Crooked Mile")]["groomed"] is True


def test_a_run_served_by_two_lifts_is_one_item_and_open_if_either_is():
    items = [i for i in run(page()) if i["name"] == "Crooked Mile"]
    assert len(items) == 1 and items[0]["status"] == "open"
    assert items[0]["note"].startswith("Closes at 3:30 PM")             # the note rides with the open entry
    flipped = [dict(LIFTS[1]), dict(LIFTS[0])]
    assert [i["status"] for i in run(page(flipped)) if i["name"] == "Crooked Mile"] == ["open"]


def test_lift_notes_and_non_alpine_names():
    items = run(page())
    assert {i["name"]: i["note"] for i in items if i["kind"] == "lift"}["Supreme"].startswith("Opens at 10 AM")
    names = {i["name"] for i in items}
    assert "Nordic Ski Track - 3km" not in names and "Summer Road" not in names


def test_a_changed_page_raises_so_the_last_document_is_kept():
    with pytest.raises(ValueError):
        run("<html>no data here</html>")
    with pytest.raises(Exception):
        run("<script>window.Alta = {\"liftStatus\": {\"lifts\": 5}};</script>")
    with pytest.raises(KeyError):
        run("<script>window.Alta = {\"other\": 1};</script>")


def test_alta_goes_through_the_normal_poll(tmp_path):
    a = Archive_for(tmp_path)
    terrain.PROVIDERS["alta"] = alta_status.adapter({"url": "x"})
    try:
        out, _ = terrain.poll(a, FakeClient(page()), "alta", now=1_700_000_000)
        assert out == "stored" and len(terrain.load(a, "alta")["items"]) == 5
    finally:
        terrain.PROVIDERS["alta"] = terrain.make_adapter(terrain.load_config("alta")["feed"])


def Archive_for(tmp_path):
    from app.archive import Archive
    return Archive(str(tmp_path / "t.db"))
