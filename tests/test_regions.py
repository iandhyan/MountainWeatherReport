"""Resorts beyond Colorado: registry, map grid reach, SNOTEL stations for later additions, request pacing."""
import numpy as np
import pytest

from app import geo
from app.archive import Archive
from app.fetch import Client
from app.resorts import RESORTS
from app.snotel import Snotel


def test_every_resort_has_a_state_and_a_sensible_elevation_range():
    ids = {r["id"] for r in RESORTS}
    assert {"jackson-hole", "alta", "deer-valley", "brighton", "big-sky"} <= ids
    assert {r["state"] for r in RESORTS} == {"CO", "UT", "WY", "MT"}
    for r in RESORTS:
        assert r["base_m"] < r["elev_m"] < r["top_m"], r["id"]


def test_the_map_grid_reaches_past_every_resort_by_the_blend_radius():
    b = geo.BOUNDS
    pad_lat = (geo.RADIUS_KM) / 111.2
    for r in RESORTS:
        pad_lon = geo.RADIUS_KM / (111.32 * np.cos(np.deg2rad(r["lat"])))
        assert b["lat_min"] <= r["lat"] - pad_lat * 0.9 and r["lat"] + pad_lat * 0.9 <= b["lat_max"], r["id"]
        assert b["lon_min"] <= r["lon"] - pad_lon * 0.9 and r["lon"] + pad_lon * 0.9 <= b["lon_max"], r["id"]


def test_blend_uses_true_longitude_distance_at_montana_latitudes():
    # two points 0.5 degree of longitude apart at 45.3N are 39 km apart, not the 43 km a 39.8N scale would give
    g = geo.idw_frames([(45.3, -111.4)], np.array([[1.0]]))
    lat = np.linspace(g["lat_max"], g["lat_min"], g["ny"])
    lon = np.linspace(g["lon_min"], g["lon_max"], g["nx"])
    reach = (g["alpha"].reshape(g["ny"], g["nx"]) > 0)
    j = int(np.argmin(abs(lat - 45.3)))
    cols = lon[reach[j]]
    km = (cols.max() - cols.min()) / 2 * 111.32 * np.cos(np.deg2rad(45.3))
    assert km == pytest.approx(geo.RADIUS_KM, abs=4.5)


class FakeStations:
    def __init__(self):
        self.calls = []

    def get_json(self, url, params, kind, label):
        self.calls.append((params or {}).get("stateCodes"))
        st = {"CO": [{"stationTriplet": "842:CO:SNTL", "name": "VAIL MOUNTAIN", "latitude": 39.62, "longitude": -106.38, "elevation": 10300.0}],
              "UT": [{"stationTriplet": "1:UT:SNTL", "name": "ALTA GUARD", "latitude": 40.59, "longitude": -111.64, "elevation": 8800.0}],
              "WY": [], "MT": []}
        return st[params["stateCodes"]]


def test_resorts_added_later_get_a_station_without_touching_the_ones_already_assigned(tmp_path):
    a = Archive(tmp_path / "a.db")
    a.kv_set("snotel_assign", {"vail": {"triplet": "842:CO:SNTL", "name": "Vail Mountain", "lat": 39.62, "lon": -106.38, "elev_ft": 10300.0, "km": 3.0}})
    a.kv_set("snotel_tried", [r["id"] for r in RESORTS if r["state"] == "CO"])             # the Colorado resorts were handled earlier
    c = FakeStations()
    got = Snotel(a, c).ensure_stations()
    assert got["vail"]["km"] == 3.0                                    # unchanged
    assert got["alta"]["triplet"] == "1:UT:SNTL"
    assert "brighton" in got and "deer-valley" in got                  # within 40 km of the same station
    assert "big-sky" not in got and "jackson-hole" not in got          # no station near: left out, not matched to a far one
    assert sorted(set(c.calls)) == ["MT", "UT", "WY"]                  # only the missing states were asked about
    n = len(c.calls)
    Snotel(a, c).ensure_stations()
    assert len(c.calls) == n                                           # asked once: a resort with no station is not asked about again


class FakeResp:
    def __init__(self, remaining, reset):
        self.status_code = 200
        self.headers = {"X-RateLimit-Remaining": str(remaining), "X-RateLimit-Reset": str(reset)}

    def json(self):
        return {}


def test_forecast_requests_wait_for_the_next_minute_when_the_allowance_is_nearly_spent(tmp_path, monkeypatch):
    import app.fetch as F
    a = Archive(tmp_path / "a.db")
    c = Client(a)
    now = [1000.0]
    sleeps = []
    monkeypatch.setattr(F.time, "time", lambda: now[0])
    monkeypatch.setattr(F.time, "sleep", lambda s: (sleeps.append(round(s, 1)), now.__setitem__(0, now[0] + s)))
    replies = [FakeResp(120.0, 1030), FakeResp(500.0, 1090)]
    c._session.get = lambda *a_, **k: replies.pop(0)
    c.get_json("u", {}, "forecast", "first")
    c.get_json("u", {}, "forecast", "second")
    assert sleeps == [3.0, 27.5], sleeps          # 3 s spacing, then 120 left (< 200): wait out the rest of the minute (reset at 1030) before going
    assert c.rl_remaining == 500.0
