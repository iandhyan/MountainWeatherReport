"""HRRR: day totals from hourly accumulation, nearest-cell sampling, write-once storage, all-or-nothing runs."""
from datetime import date, datetime, timezone

import numpy as np
import pytest

from app import hrrr as H
from app.archive import Archive
from app.resorts import LOCS


def test_interp_cum_is_linear_between_hours_and_clamped():
    cum = [0.0, 1.0, 3.0]                                   # inches since the run started, hourly
    assert H.interp_cum(1000, cum, 1000 + 1800) == pytest.approx(0.5)
    assert H.interp_cum(1000, cum, 1000 + 5400) == pytest.approx(2.0)
    assert H.interp_cum(1000, cum, 0) == 0.0 and H.interp_cum(1000, cum, 10**9) == 3.0


def test_day_totals_only_for_days_the_run_covers_completely():
    # a run starting at local 06:00 on day 0; local midnights are every 24 h starting 18 h later
    init = 6 * 3600
    midnight = lambda d: (d.toordinal() - date(2026, 1, 1).toordinal()) * 86400.0
    cum = [0.5 * h for h in range(49)]                      # 0.5 in per hour for 48 hours
    days = [date(2026, 1, 1), date(2026, 1, 2), date(2026, 1, 3), date(2026, 1, 4)]
    got = H.day_totals(init, cum, days, midnight)
    assert [g["date"] for g in got] == ["2026-01-02"]       # Jan 1 started before the run; Jan 3 ends after it
    assert got[0]["snow_in"] == pytest.approx(12.0)         # 24 h x 0.5 in


def test_sampler_picks_the_nearest_cell():
    lat, lon = np.meshgrid(np.linspace(39.0, 40.0, 11), np.linspace(-107.0, -105.0, 21), indexing="ij")
    pts = [{"lat": 39.51, "lon": -105.99}, {"lat": 39.98, "lon": -105.02}]
    smp = H.Sampler(lat, lon, pts)
    field = lat * 100 + lon
    got = smp.sample(field)
    assert got[0] == pytest.approx(39.5 * 100 + -106.0) and got[1] == pytest.approx(40.0 * 100 + -105.0)
    assert (smp.km < 10).all()


def test_archive_hrrr_is_write_once(tmp_path):
    a = Archive(tmp_path / "a.db")
    assert a.hrrr_put("r1", 100, {"vail": {"cum_in": [0, 1]}}) == 1
    assert a.hrrr_put("r1", 100, {"vail": {"cum_in": [0, 99]}}) == 0
    assert a.hrrr_latest("vail")[3]["cum_in"] == [0, 1]
    a.hrrr_put("r2", 200, {"vail": {"cum_in": [0, 2]}})
    assert a.hrrr_latest("vail")[0] == "r2"                 # newest run wins
    assert a.hrrr_summary()["runs"] == 2


def test_run_is_stored_whole_or_not_at_all(tmp_path, monkeypatch):
    a = Archive(tmp_path / "a.db")
    h = H.Hrrr(a, LOCS)
    run = datetime(2026, 11, 16, 18, tzinfo=timezone.utc)
    monkeypatch.setattr(h, "latest_run", lambda now=None: run)

    def boom(run):
        raise RuntimeError("frame 30 failed")
    monkeypatch.setattr(h, "fetch_run", boom)
    assert h.check_once() == "error" and a.hrrr_summary()["runs"] == 0 and "frame 30" in h.last_error

    payload = {p["id"]: {"run": "x", "cum_in": [0.0] * 49, "terrain_m": 3000.0, "grid_km": 1.0} for p in LOCS}
    calls = []
    monkeypatch.setattr(h, "fetch_run", lambda r: calls.append(r) or payload)
    assert h.check_once() == "stored" and a.hrrr_summary()["runs"] == 1
    assert h.check_once() == "have" and len(calls) == 1     # a stored run is never downloaded again
