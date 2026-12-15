"""The Aspen Snowmass lift adapter (lifts only: the feed has no runs), with a trimmed copy of what the lift-status page loads."""
import pytest

from app import terrain
from app.terrain_feeds import aspen_lifts

FEED = {"lastUpdated": None, "liftStatuses": [
    {"status": "Open", "liftName": "Silver Queen Gondola", "type": "4", "area": "Lower Mountain", "hoursOfOperation": "9:00 AM - 3:30 PM"},
    {"status": "Closed", "liftName": "Hero's", "type": "4", "area": "Hero's", "hoursOfOperation": "9:00 AM - 2:30 PM"},
    {"status": "On Hold", "liftName": "Ajax Express", "type": "4", "area": "Upper Mountain", "hoursOfOperation": "9:00 AM - 3:30 PM"},
    {"status": "Open", "liftName": "Magic Carpet", "type": "1", "area": "Main", "hoursOfOperation": "0:00 - 0:00"},
    {"status": "Closed", "liftName": "Magic Carpet", "type": "1", "area": "Main", "hoursOfOperation": "0:00 - 0:00"},
]}


class FakeClient:
    def __init__(self, payload):
        self.payload, self.calls = payload, []

    def get_json(self, url, params, kind, label):
        self.calls.append((url, params))
        return self.payload


def test_the_feed_gives_lifts_only_with_statuses():
    client = FakeClient(FEED)
    items = aspen_lifts.adapter({"mountain": "AspenMountain"})(client)
    assert client.calls == [(aspen_lifts.URL, {"mountain": "AspenMountain"})]
    by = {i["name"]: i for i in items}
    assert {i["kind"] for i in items} == {"lift"}
    assert by["Silver Queen Gondola"]["status"] == "open" and by["Hero's"]["status"] == "closed"
    assert by["Ajax Express"]["status"] == "hold"
    assert len(items) == 4 and by["Magic Carpet"]["status"] == "open"          # a lift listed twice counts once
    assert all(not i["note"] for i in items)                                   # the regular hours are not news
    assert terrain.clean_items(items)                                          # and the store accepts them


@pytest.mark.parametrize("doc", [{}, {"liftStatuses": []}, {"liftStatuses": None}, [], {"lifts": [{"liftName": "x"}]}])
def test_a_changed_shape_raises_so_the_last_document_is_kept(doc):
    with pytest.raises(ValueError):
        aspen_lifts.adapter({"mountain": "Snowmass"})(FakeClient(doc))


def test_an_unknown_mountain_is_refused():
    with pytest.raises(ValueError):
        aspen_lifts.adapter({"mountain": "Elsewhere"})
