"""GEFS pattern module: index parsing, cropping, packing, gradients, climatology interpolation."""
from datetime import datetime, timezone

import numpy as np
import pytest

from app import pattern as P

IDX = """1:0:d=2026111612:HGT:500 mb:240 hour fcst:ens mean
2:1000:d=2026111612:TMP:500 mb:240 hour fcst:ens mean
3:2500:d=2026111612:UGRD:250 mb:240 hour fcst:ens mean
4:4000:d=2026111612:PRMSL:mean sea level:240 hour fcst:ens mean
"""


def test_byte_range_ends_where_the_next_message_starts():
    e = P.parse_idx(IDX)
    assert P.byte_range(e, "HGT", "500 mb") == "bytes=0-999"
    assert P.byte_range(e, "UGRD", "250 mb") == "bytes=2500-3999"
    assert P.byte_range(e, "PRMSL", "mean sea level") == "bytes=4000-"      # last message runs to the end of the file
    assert P.byte_range(e, "VGRD", "250 mb") is None


def test_crop_keeps_the_region_north_first():
    lat = np.arange(90, -90.1, -0.5)
    lon = np.arange(0, 360, 0.5)
    vals = np.add.outer(lat, lon * 0).astype(np.float32)
    la, lo, v = P.crop(lat, lon, vals)
    assert la[0] == P.LAT_N and la[-1] == P.LAT_S and np.all(np.diff(la) < 0)
    assert lo[0] == P.LON_W and lo[-1] == P.LON_E
    assert v.shape == (len(la), len(lo)) and v[0, 0] == P.LAT_N
    # a field that arrives south-first is flipped to north-first
    la2, _, v2 = P.crop(lat[::-1], lon, vals[::-1])
    assert la2[0] == P.LAT_N and v2[0, 0] == P.LAT_N


@pytest.mark.parametrize("name,vals", [("z500", [5400.0, 5612.3, 5999.9]), ("mslp", [980.0, 1013.25, 1040.0]),
                                       ("z500_anom", [-250.0, 0.0, 180.5]), ("u700", [-60.0, 0.0, 45.5])])
def test_pack_unpack_round_trip(name, vals):
    a = np.array(vals + [np.nan], dtype=np.float32)
    back = P.unpack(P.pack(a, name), name)
    assert np.isnan(back[-1])
    assert np.allclose(back[:-1], a[:-1], atol=1.0 / P.LAYERS[name]["scale"])


def test_front_proxy_is_the_temperature_gradient_per_100_km():
    lat = np.arange(65, 19.9, -0.5)
    lon = np.arange(190, 300.1, 0.5)
    # 1 K per degree of latitude northward = 1 / 111.2 K per km = 0.899 K per 100 km
    t = np.broadcast_to((lat - 20.0)[:, None] * -1.0, (len(lat), len(lon))).astype(np.float32)
    g = P.gradient_km(t[None], lat, lon)[0]
    assert g[40, 100] == pytest.approx(100 / 111.2, rel=1e-3)
    flat = P.gradient_km(np.zeros((1, len(lat), len(lon)), np.float32), lat, lon)
    assert float(flat.max()) == 0.0


def test_climatology_is_interpolated_onto_the_model_grid_by_day_of_year():
    cl_lat = np.array([20.0, 22.5, 25.0])
    cl_lon = np.array([190.0, 192.5, 195.0])
    z = np.zeros((365, 3, 3), np.float32)
    z[:, :, :] = 5000.0
    z[319] = 5600.0                                     # day 320 (Nov 16)
    lat = np.array([25.0, 22.5, 21.25, 20.0])
    lon = np.array([190.0, 191.25, 195.0])
    out = P.climatology_on_grid({"z": z, "lat": cl_lat, "lon": cl_lon}, lat, lon,
                                [datetime(2026, 11, 16, tzinfo=timezone.utc), datetime(2026, 11, 17, tzinfo=timezone.utc)])
    assert out.shape == (2, 4, 3)
    assert np.allclose(out[0], 5600.0) and np.allclose(out[1], 5000.0)
    # a leap-day style 366th day falls back on day 365
    P.climatology_on_grid({"z": z, "lat": cl_lat, "lon": cl_lon}, lat, lon, [datetime(2024, 12, 31, tzinfo=timezone.utc)])


def test_layers_are_derived_from_stored_fields():
    d = {"u250": np.full((2, 3, 3), 3.0, np.float32), "v250": np.full((2, 3, 3), 4.0, np.float32), "z500": np.zeros((2, 3, 3))}
    assert np.allclose(P.layer(d, "jet"), 5.0)
    assert P.layer(d, "z500_anom") is None


# ---------- storm tracks ----------
def _field(centers, nt=12, ny=91, nx=221):
    """A flat 1020 hPa field with a Gaussian low (depth 25 hPa, width ~6 deg) at each step's (j, i) center."""
    jj, ii = np.mgrid[0:ny, 0:nx]
    f = np.full((nt, ny, nx), 1020.0, np.float32)
    for t, cs in enumerate(centers):
        for (j, i, depth) in cs:
            f[t] -= depth * np.exp(-((jj - j) ** 2 + (ii - i) ** 2) / (2 * 12.0 ** 2))
    return f


def test_a_moving_low_becomes_one_track_and_a_stalled_blip_does_not():
    lat = np.arange(65, 19.9, -0.5)
    lon = np.arange(190, 300.1, 0.5)
    centers = [[(45, 40 + 8 * t, 25.0)] for t in range(12)]                      # 4 degrees east per step
    centers[3].append((20, 150, 18.0))                                              # a second low that lasts a single step
    f = _field(centers)
    lows = P.find_lows(f, lat, lon)
    assert all(len(l) >= 1 for l in lows) and len(lows[3]) == 2
    tr = P.link_tracks(lows, list(range(0, 72, 6)))
    assert len(tr) == 1
    pts = tr[0]["points"]
    assert len(pts) == 12 and pts[0][0] == 0 and pts[-1][0] == 66
    assert pts[0][2] < pts[-1][2]                                                   # moves east (longitude increases)
    assert pts[0][1] == pytest.approx(65 - 45 * 0.5, abs=0.6)
    assert min(p[3] for p in pts) < 1000


def test_a_low_that_jumps_too_far_starts_a_new_track():
    lat = np.arange(65, 19.9, -0.5)
    lon = np.arange(190, 300.1, 0.5)
    centers = [[(45, 40 + 6 * t, 25.0)] for t in range(6)] + [[(45, 170 + 6 * t, 25.0)] for t in range(6)]   # teleports at step 6
    tr = P.link_tracks(P.find_lows(_field(centers), lat, lon), list(range(0, 72, 6)))
    assert len(tr) == 2
    assert [len(t["points"]) for t in sorted(tr, key=lambda t: t["points"][0][0])] == [6, 6]


def test_shallow_or_flat_fields_have_no_lows():
    lat = np.arange(65, 19.9, -0.5)
    lon = np.arange(190, 300.1, 0.5)
    assert all(not l for l in P.find_lows(np.full((3, 91, 221), 1020.0, np.float32), lat, lon))
    assert all(not l for l in P.find_lows(_field([[(45, 100, 1.5)]] * 3, nt=3), lat, lon))      # 1.5 hPa dent, 1018.5: not a low
