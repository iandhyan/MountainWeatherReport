"""The Vail Resorts adapter: the community Ski Run Scraper dataset on GitHub (never Vail's own sites), with trimmed copies of its files."""
import time
from datetime import datetime, timedelta, timezone

import pytest

from app import terrain
from app.terrain_feeds import skirun_dataset as sk

NOW = time.time()


def iso(hours_ago):
    return (datetime.fromtimestamp(NOW, timezone.utc) - timedelta(hours=hours_ago)).isoformat().replace("+00:00", "Z")


def trail(name, diff="Blue", is_open=True, groomed=True, kind="Skiing"):
    return {"Id": 1, "Name": name, "Difficulty": diff, "IsOpen": is_open, "IsGroomed": groomed, "TrailInfo": "", "TrailType": kind, "IsTrailWork": False}


def terrain_doc(hours_ago=3):
    return {"Date": "2026-12-14T19:29:30-07:00", "ResortId": 1, "IsSuccessful": True, "ErrorDetails": None, "scrapedAt": iso(hours_ago), "provider": "vail",
            "GroomingAreas": [
                {"Name": "Dercum Mountain", "Lifts": [], "Trails": [trail("Schoolmarm"), trail("Spring Dipper", "Green", False, False),
                                                                    trail("Montezuma", "DoubleBlack"), trail("Dercum Terrain Park", "TerrainPark"),
                                                                    trail("Dercum Gate", "Unknown", False, False, "Unknown")]},
                {"Name": "All Summer Terrain", "Lifts": [], "Trails": [trail("Summer Trail")]}],
            "Lifts": [{"Name": "Peru Express", "Status": "Open"}]}


def lifts_doc(hours_ago=0.2):
    return {"resort": "keystone", "generated": iso(hours_ago), "lifts": [
        {"name": "River Run Gondola", "status": "Scheduled", "type": "gondola"}, {"name": "Peru Express", "status": "Open"},
        {"name": "Bergman Express", "status": "Closed"}, {"name": "Peru Express", "status": "Closed"}]}


class FakeClient:
    def __init__(self, terrain_hours=3, lift_hours=0.2, files=("2026-12-15", "2026-12-14")):
        self.calls, self.terrain_hours, self.lift_hours, self.files = [], terrain_hours, lift_hours, files

    def get_json(self, url, params, kind, label):
        self.calls.append(url)
        if url.endswith("/terrain/index.json"):
            return {"resort": "keystone", "files": list(self.files)}
        if "/terrain/" in url:
            return terrain_doc(self.terrain_hours)
        return lifts_doc(self.lift_hours)


def test_runs_and_lifts_come_from_the_datasets_files_only():
    client = FakeClient()
    items = sk.adapter({"resort": "keystone"})(client)
    assert all(u.startswith("https://raw.githubusercontent.com/jacobschulman/ski-run-scraper/") for u in client.calls)
    assert client.calls[1].endswith("/keystone/terrain/2026-12-15.json")                  # the newest day in the index
    by = {(i["kind"], i["name"]): i for i in items}
    assert by[("trail", "Schoolmarm")]["status"] == "open" and by[("trail", "Schoolmarm")]["groomed"] is True
    assert by[("trail", "Spring Dipper")]["status"] == "closed" and by[("trail", "Spring Dipper")]["difficulty"] == "green"
    assert by[("trail", "Montezuma")]["difficulty"] == "dbl" and by[("trail", "Dercum Terrain Park")]["difficulty"] == "park"
    assert ("trail", "Dercum Gate") not in by and ("trail", "Summer Trail") not in by    # backcountry gates, the summer-terrain area
    assert by[("lift", "River Run Gondola")]["status"] == "scheduled" and by[("lift", "Peru Express")]["status"] == "open"
    assert sum(1 for i in items if i["name"] == "Peru Express") == 1                       # a name listed twice counts once
    assert terrain.clean_items(items)


def test_stale_data_is_never_shown_as_live():
    with pytest.raises(ValueError, match="stale"):
        sk.adapter({"resort": "keystone"})(FakeClient(terrain_hours=60))                  # a snapshot from two and a half days ago
    with pytest.raises(ValueError, match="stale"):
        sk.adapter({"resort": "keystone"})(FakeClient(lift_hours=9))                      # the 15-minute file stopped updating


@pytest.mark.parametrize("doc", [{}, {"GroomingAreas": None}, {"IsSuccessful": False, "GroomingAreas": []}, []])
def test_a_changed_terrain_shape_raises(doc):
    with pytest.raises(ValueError):
        sk.trail_items(doc, NOW)


def test_an_empty_index_or_unknown_resort_is_refused():
    with pytest.raises(ValueError):
        sk.adapter({"resort": "keystone"})(FakeClient(files=()))
    with pytest.raises(ValueError):
        sk.adapter({"resort": "elsewhere"})
