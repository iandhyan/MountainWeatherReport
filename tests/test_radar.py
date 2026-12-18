"""Offline tests for app.radar (no network): grid geometry, frame planning, rendering, naming."""
from datetime import datetime, timedelta, timezone

import numpy as np
from PIL import Image

from app import radar as R

UTC = timezone.utc


def test_grid_is_mercator_uniform_and_hits_bounds():
    s, w, n, e = R.BOUNDS
    assert abs(R.LATS[0] - n) < 1e-9 and abs(R.LATS[-1] - s) < 1e-9
    assert R.LONS[0] == w and abs(R.LONS[-1] - e) < 1e-9
    d = np.diff(R._merc_y(R.LATS))
    assert np.ptp(d) < 1e-9                      # rows evenly spaced in Mercator Y => Leaflet overlay aligns
    assert abs(np.degrees(abs(d.mean())) - R.GRID_STEP_DEG) < 1e-3     # square pixels


def test_plan_frames_contiguous_and_switches_model_once():
    now = datetime(2026, 11, 16, 18, 7, tzinfo=UTC)
    run = datetime(2026, 11, 16, 12, tzinfo=UTC)
    plan = R.plan_frames(run, run, now)
    times = [v for *_, v in plan]
    steps = [b - a for a, b in zip(times, times[1:])]
    assert set(steps) == {timedelta(hours=1), timedelta(hours=3), timedelta(hours=4), timedelta(hours=6)}
    hrrr_end = run + timedelta(hours=R.HRRR_MAX_FXX)
    cut = run + timedelta(hours=R.GFS_HOURLY_FXX)
    assert all(b - a == timedelta(hours=1) for a, b in zip(times, times[1:]) if b <= hrrr_end)          # HRRR: hourly
    assert all(b - a == timedelta(hours=4) for a, b in zip(times, times[1:]) if hrrr_end <= a and b <= cut)   # then every 4 hours
    late = [b - a for a, b in zip(times, times[1:]) if a >= cut]                                         # after GFS goes 3-hourly:
    assert set(late) <= {timedelta(hours=3), timedelta(hours=6)}                                          # nearest published hour to each 4-hour mark
    assert sum(late, timedelta()) / len(late) == timedelta(hours=4)                                       # 4 hours on average
    models = [m for m, *_ in plan]
    assert models == sorted(models, key=lambda m: m != "hrrr")           # all hrrr, then all gfs
    assert plan[0][3] >= R._local_midnight_utc(now)                      # starts no earlier than local "today"
    assert times[-1] == run + timedelta(hours=R.GFS_MAX_FXX)             # reaches 15 days


def test_plan_frames_when_gfs_run_is_older_than_hrrr():
    now = datetime(2026, 11, 16, 18, 7, tzinfo=UTC)
    hrrr = datetime(2026, 11, 16, 12, tzinfo=UTC)
    gfs = datetime(2026, 11, 16, 6, tzinfo=UTC)
    plan = R.plan_frames(hrrr, gfs, now)
    gfs_frames = [(f, v) for m, r, f, v in plan if m == "gfs"]
    assert all(v == gfs + timedelta(hours=f) for f, v in gfs_frames)     # fxx counted from the GFS run
    times = [v for *_, v in plan]
    assert len(times) == len(set(times))                                  # no duplicate valid times


def test_render_png_transparency_and_colors(tmp_path):
    g = np.full((20, 30), -20.0, dtype=np.float32)
    g[5, 5] = 12      # lowest bin
    g[6, 6] = 52      # orange bin
    g[7, 7] = 9.9     # just under threshold -> transparent
    p = tmp_path / "x.png"
    R.render_png(g, p)
    im = Image.open(p).convert("RGBA")
    assert im.size == (30, 20)
    assert im.getpixel((0, 0))[3] == 0 and im.getpixel((7, 7))[3] == 0
    assert im.getpixel((5, 5))[:3] == (0x04, 0xE9, 0xE7)
    assert im.getpixel((6, 6))[:3] == (0xFD, 0x95, 0x00)
    assert im.getpixel((5, 5))[3] == 255


def test_frame_name_pattern_blocks_traversal():
    run = datetime(2026, 11, 16, 12, tzinfo=UTC)
    assert R.FRAME_RE.match(R.frame_name("hrrr", run, 6))
    assert R.FRAME_RE.match(R.frame_name("gfs", run, 360))
    for bad in ("../manifest.json", "..\\x.png", "hrrr_x.png", "manifest.json"):
        assert not R.FRAME_RE.match(bad)


def test_the_eastern_area_reaches_past_every_new_england_resort_and_has_its_own_names():
    from app.blobstore import IMMUTABLE
    from app.resorts import RESORTS
    s, w, n, e = R.EAST.bounds
    east = [r for r in RESORTS if r["region"] == "northeast"]
    assert east and all(s + 1 < r["lat"] < n - 1 and w + 1 < r["lon"] < e - 1 for r in east)
    run = datetime(2026, 11, 16, 12, tzinfo=UTC)
    name = R.frame_name("hrrr", run, 6, R.EAST)
    assert name.startswith("east_hrrr_") and R.FRAME_RE.match(name) and R.EAST.tag != R.WEST.tag
    for n_ in (name, R.frame_name("gfs", run, 6)):              # both are cached on the web machine's disk
        assert IMMUTABLE.match(n_)
    assert not IMMUTABLE.match("manifest_east.json")
    assert R._local_midnight_utc(run, R.EAST) == datetime(2026, 11, 16, 5, tzinfo=UTC)
