"""Resorts beyond Colorado: registry, map grid reach, SNOTEL stations for later additions, request pacing."""
import numpy as np
import pytest

from app import geo
from app.archive import Archive
from app.fetch import Client
from app.resorts import BY_ID, NORTHEAST_POINT_ELEV_M, POINT_ELEV_M, POINTS, RESORTS
from app.snotel import Snotel


def test_every_resort_has_a_state_and_a_sensible_elevation_range():
    ids = {r["id"] for r in RESORTS}
    assert {"jackson-hole", "alta", "deer-valley", "brighton", "big-sky"} <= ids
    assert {"palisades-tahoe", "northstar", "heavenly", "kirkwood", "mammoth", "big-bear"} <= ids
    assert {"killington", "stowe", "sugarbush", "loon", "wildcat", "sunday-river", "sugarloaf"} <= ids
    assert {r["state"] for r in RESORTS} == {"CO", "UT", "WY", "MT", "CA", "VT", "NH", "ME"}
    for r in RESORTS:
        assert r["base_m"] < r["elev_m"] < r["top_m"], r["id"]


def test_the_map_grid_reaches_past_every_resort_by_the_blend_radius():
    pad_lat = (geo.RADIUS_KM) / 111.2
    for r in RESORTS:
        b = geo.REGIONS[r["region"]]                                   # each resort is drawn on the grid of its own area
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
              "WY": [], "MT": [],
              "CA": [{"stationTriplet": "574:CA:SNTL", "name": "MAMMOTH PASS", "latitude": 37.65, "longitude": -119.03, "elevation": 9500.0}]}
        return st[params["stateCodes"]]


def test_resorts_added_later_get_a_station_without_touching_the_ones_already_assigned(tmp_path):
    a = Archive(tmp_path / "a.db")
    a.kv_set("snotel_assign", {"vail": {"triplet": "842:CO:SNTL", "name": "Vail Mountain", "lat": 39.62, "lon": -106.38, "elev_ft": 10300.0, "km": 3.0}})
    a.kv_set("snotel_tried", [r["id"] for r in RESORTS if r["state"] in ("CO", "CA")])     # Colorado and California were handled earlier (California: see the test below)
    # (New England is not in the list, and is never asked about: see the last test)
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


# ---------- California: its own map grid ----------
def test_every_resort_is_on_exactly_one_grid_and_california_is_not_on_the_rockies_one():
    assert set(geo.REGIONS) == set(geo.GRID) == {r["region"] for r in RESORTS}
    area = {"CA": ("california", "America/Los_Angeles"), **{s: ("northeast", "America/New_York") for s in ("VT", "NH", "ME")}}
    for r in RESORTS:
        assert (r["region"], r["tz"]) == area.get(r["state"], ("rockies", "America/Denver")), r["id"]
    b = geo.BOUNDS
    assert not any(b["lon_min"] < r["lon"] < b["lon_max"] for r in RESORTS if r["state"] == "CA")      # one Rockies grid could not hold them


def test_grid_cells_are_about_the_same_size_in_every_region_and_none_is_bigger_than_the_rockies_grid():
    cells = {}
    for name, b in geo.REGIONS.items():
        nx, ny = geo.GRID[name]
        mid = np.deg2rad((b["lat_min"] + b["lat_max"]) / 2)
        km_x = (b["lon_max"] - b["lon_min"]) * 111.32 * np.cos(mid) / nx
        km_y = (b["lat_max"] - b["lat_min"]) * 111.2 / ny
        assert 3.4 < km_x < 4.1 and 3.4 < km_y < 4.1, name
        cells[name] = nx * ny
    assert max(cells.values()) == cells["rockies"]                    # the frames payload per region never exceeds what the Rockies already cost


def test_a_california_frame_is_drawn_on_the_california_grid_and_stays_inside_it():
    tahoe, mammoth = BY_ID["heavenly"], BY_ID["mammoth"]
    g = geo.idw_frames([(tahoe["lat"], tahoe["lon"]), (mammoth["lat"], mammoth["lon"])], np.array([[10.0, 20.0], [30.0, 40.0]]), region="california")
    assert (g["nx"], g["ny"]) == geo.GRID["california"] and g["lat_min"] == geo.REGIONS["california"]["lat_min"]
    reach = g["alpha"].reshape(g["ny"], g["nx"]) > 0
    assert reach.any() and not reach[0].any() and not reach[-1].any() and not reach[:, 0].any() and not reach[:, -1].any()    # the blend ends before the grid does
    assert g["frames"].shape == (2, g["nx"] * g["ny"])


def test_the_rockies_grid_is_unchanged_by_the_regions():
    # reaches Telluride (37.93 N) since it joined the resort list: lat_min 38.25 -> 37.65 and 230 -> 246 rows, the same ~3.7 km cells
    g = geo.idw_frames([(39.6, -106.3)], np.array([[1.0]]))
    assert (g["nx"], g["ny"]) == (170, 246) and g["lon_min"] == -112.25 and g["lat_max"] == 45.85 and g["lat_min"] == 37.65


def test_california_resorts_look_up_snotel_stations_in_california(tmp_path):
    a = Archive(tmp_path / "a.db")
    a.kv_set("snotel_assign", {"vail": {"triplet": "842:CO:SNTL", "name": "Vail Mountain", "lat": 39.62, "lon": -106.38, "elev_ft": 10300.0, "km": 3.0}})
    a.kv_set("snotel_tried", [r["id"] for r in RESORTS if r["state"] != "CA" and r["region"] != "northeast"])
    c = FakeStations()
    got = Snotel(a, c).ensure_stations()
    assert c.calls == ["CA"] and got["mammoth"]["triplet"] == "574:CA:SNTL"                                          # only the state with resorts not yet looked at


# ---------- New England ----------
def test_new_england_map_points_are_read_at_a_new_england_elevation():
    ne = [p for p in POINTS if p["region"] == "northeast"]
    assert len(ne) >= 8 and {p["elev_m"] for p in ne} == {NORTHEAST_POINT_ELEV_M}
    assert NORTHEAST_POINT_ELEV_M < 1000                              # the western points sit at 3300 m: every eastern storm would be snow there
    assert {p["elev_m"] for p in POINTS if p["region"] == "rockies"} == {POINT_ELEV_M}
    b = geo.REGIONS["northeast"]
    for p in ne:
        assert b["lat_min"] < p["lat"] < b["lat_max"] and b["lon_min"] < p["lon"] < b["lon_max"], p["id"]


def test_states_with_no_snotel_gauges_are_never_asked_about(tmp_path):
    a = Archive(tmp_path / "a.db")
    a.kv_set("snotel_assign", {"vail": {"triplet": "842:CO:SNTL", "name": "Vail Mountain", "lat": 39.62, "lon": -106.38, "elev_ft": 10300.0, "km": 3.0}})
    a.kv_set("snotel_tried", [r["id"] for r in RESORTS if r["region"] != "northeast"])      # only New England is new
    c = FakeStations()
    got = Snotel(a, c).ensure_stations()                               # asking would return no rows and fail every pass
    assert c.calls == [] and list(got) == ["vail"]
