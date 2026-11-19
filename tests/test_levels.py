"""Rain/snow line, elevation levels, model filter, SNOTEL parsing."""
from datetime import date

import numpy as np
import pytest

from app import stats
from app.archive import Archive
from app.ingest import MODELS
from app.resorts import BY_ID, RESORTS
from app.service import assemble, pick
from app.snotel import Snotel, assign_stations, parse_data, parse_stations
from tests.test_archive import all_points, payload


def test_lapse_rate_matches_open_meteo():
    # verified live against the API: 640 m of elevation = 7.49 F, 760 m = 8.89 F
    assert stats.temp_at(30.0, 3140, 2500) - 30.0 == pytest.approx(7.49, abs=0.02)
    assert 30.0 - stats.temp_at(30.0, 3140, 3900) == pytest.approx(8.89, abs=0.02)


def test_snow_line_is_where_temperature_hits_the_cutoff():
    z = stats.snow_line_m(np.array([34.0, 30.0, 40.0]), 3000.0)
    assert z[0] == pytest.approx(3000.0)       # exactly at the cutoff here
    assert z[1] < 3000.0                       # 30F at 3000 m: warmer (rain) only further down
    assert z[2] > 3000.0                       # 40F at 3000 m: you must climb to reach the cutoff
    assert stats.temp_at(40.0, 3000.0, z[2]) == pytest.approx(stats.SNOW_MAX_TEMP_F)


def test_daily_snow_line_is_precipitation_weighted_and_blank_when_dry():
    times = np.arange(np.datetime64("2026-11-17T00"), np.datetime64("2026-11-19T00"))
    dates = [date(2026, 11, 17), date(2026, 11, 18)]
    didx = stats.day_index(times, dates, 0)
    precip = np.zeros((1, 48)); temp = np.full((1, 48), 30.0)
    precip[0, 3] = 0.2; temp[0, 3] = 24.0             # cold hour with most of the liquid
    precip[0, 5] = 0.1; temp[0, 5] = 36.0
    line = stats.daily_snow_line(precip, temp, 3000.0, didx, 2)
    expect = (0.2 * stats.snow_line_m(24.0, 3000.0) + 0.1 * stats.snow_line_m(36.0, 3000.0)) / 0.3
    assert line[0, 0] == pytest.approx(expect)
    assert np.isnan(line[0, 1])                        # no precipitation on day 2: no line to report


def _run(storm_temp):
    """One resort, one model with 3 members, all with 1 in of liquid on Nov 20."""
    p = payload(date(2026, 11, 16), {date(2026, 11, 20): 1.0}, members=3)
    for k in p["hourly"]:
        if k.startswith("temperature_2m"):
            p["hourly"][k] = [storm_temp] * len(p["hourly"][k])
    return {"ecmwf_ifs025": {r["id"]: p for r in RESORTS}}


def test_base_gets_less_snow_than_summit_when_the_line_is_between():
    r = BY_ID["vail"]
    # temperature chosen so the cutoff falls between base and summit
    t_mid = 34.0 - stats.LAPSE_F_PER_M * (r["elev_m"] - r["elev_m"]) + 0.0117 * 0   # at the cutoff at mid
    ds = assemble(_run(t_mid), {}, full=True)
    rd = ds.locs["vail"]
    j = ds.dates.index(date(2026, 11, 20))
    base, mid, top = (rd.snow_lv[k][:, j].mean() for k in ("base", "mid", "top"))
    assert base == 0.0 or base < mid                     # base is warmer than 34F: rain
    assert top > 0 and mid > 0
    assert rd.elig_lv["base"][:, j].mean() < rd.elig_lv["top"][:, j].mean()
    assert np.nanmax(rd.snowline) == pytest.approx(r["elev_m"], abs=1.0)


def test_pick_filters_models_and_falls_back_to_mid_for_points():
    p = payload(date(2026, 11, 16), {date(2026, 11, 20): 1.0}, members=2)
    runs = {"ecmwf_ifs025": {"vail": p, "pt-granby": p}, "gfs_seamless": {"vail": p, "pt-granby": p}}
    ds = assemble(runs, {}, full=False)
    rd = ds.locs["vail"]
    snow, idx = pick(rd, "mid", {0})
    assert set(idx) == {0} and snow.shape[0] == 2
    assert pick(rd, "mid", None)[0].shape[0] == 4
    pt = ds.locs["pt-granby"]
    assert set(pt.snow_lv) == {"mid"}                    # points only have mid-mountain data
    assert pick(pt, "base", None)[0] is pt.snow1         # asking for base falls back to mid


def test_models_registry_has_core_pair_and_unique_ids():
    ids = [m["id"] for m in MODELS]
    assert len(ids) == len(set(ids)) >= 4
    assert {m["id"] for m in MODELS if m["core"]} == {"ecmwf_ifs025", "gfs_seamless"}


# ---------- SNOTEL (format per NRCS AWDB REST documentation; NRCS was unreachable when this was written) ----------
STATIONS = [
    {"stationTriplet": "335:CO:SNTL", "name": "BERTHOUD SUMMIT", "latitude": 39.80, "longitude": -105.78, "elevation": 11300.0},
    {"stationTriplet": "842:CO:SNTL", "name": "VAIL MOUNTAIN", "latitude": 39.62, "longitude": -106.38, "elevation": 10300.0},
    {"stationTriplet": "999:CO:SNTL", "name": "FAR AWAY", "latitude": 37.0, "longitude": -107.0, "elevation": 9000.0},
]
DATA = [{"stationTriplet": "842:CO:SNTL", "data": [
    {"stationElement": {"elementCode": "PREC", "durationName": "DAILY"}, "values": [{"date": "2026-11-14", "value": 1.0}, {"date": "2026-11-15", "value": 1.6}]},
    {"stationElement": {"elementCode": "SNWD", "durationName": "DAILY"}, "values": [{"date": "2026-11-14", "value": 10.0}, {"date": "2026-11-15", "value": 14.0}]},
    {"stationElement": {"elementCode": "WTEQ", "durationName": "DAILY"}, "values": [{"date": "2026-11-14", "value": 2.0}, {"date": "2026-11-15", "value": None}]}]}]


def test_snotel_parsing_and_station_choice():
    st = parse_stations(STATIONS + [{"junk": 1}])
    assert [s["triplet"] for s in st] == ["335:CO:SNTL", "842:CO:SNTL", "999:CO:SNTL"]
    a = assign_stations(st)
    assert a["vail"]["triplet"] == "842:CO:SNTL" and a["vail"]["km"] < 10
    assert a["winter-park"]["triplet"] == "335:CO:SNTL"
    got = parse_data(DATA)["842:CO:SNTL"]
    assert got["2026-11-15"] == {"PREC": 1.6, "SNWD": 14.0} and "WTEQ" not in got["2026-11-15"]   # null values dropped


class FakeSnotelClient:
    def __init__(self, fail=False):
        self.calls, self.fail = [], fail

    def get_json(self, url, params, kind, label):
        from app.fetch import FetchError
        self.calls.append(url)
        if self.fail:
            raise FetchError("HTTP 502")
        if url.endswith("/stations"):
            return STATIONS
        return [x for x in DATA if x["stationTriplet"] == params["stationTriplets"]]   # empty for stations with no data


def test_snotel_stores_each_day_once(tmp_path):
    a = Archive(tmp_path / "a.db")
    c = FakeSnotelClient()
    s = Snotel(a, c)
    added = s.update(today=date(2026, 11, 16))
    assert added == 5                                          # PREC x2, SNWD x2, WTEQ x1 (the null is dropped)
    n_calls = len(c.calls)
    assert s.update(today=date(2026, 11, 16)) == 0
    assert len(c.calls) == n_calls                             # nothing requested twice, even for the station with no data
    s.update(today=date(2026, 11, 17))
    assert len(c.calls) == n_calls + 2                         # a new completed day: one request per station
    assert a.obs_put([("842:CO:SNTL", "2026-11-14", "PREC", 99.0)]) == 0       # stored days are never overwritten
    assert a.obs_series("842:CO:SNTL")["2026-11-14"]["PREC"] == 1.0
    obs = s.observed("vail", days=30, today=date(2026, 11, 16))
    assert obs["station"]["triplet"] == "842:CO:SNTL"
    day = next(r for r in obs["days"] if r["date"] == "2026-11-15")
    assert day["prec_day"] == pytest.approx(0.6) and day["depth_day"] == pytest.approx(4.0)


def test_snotel_failure_is_reported_not_raised(tmp_path):
    a = Archive(tmp_path / "a.db")
    s = Snotel(a, FakeSnotelClient(fail=True))
    s.check_once()
    assert s.last_error and "502" in s.last_error and s.last_ok is None
    assert s.observed("vail")["station"] is None


def test_daily_mean_snow_line_exists_on_dry_days():
    times = np.arange(np.datetime64("2026-11-17T00"), np.datetime64("2026-11-19T00"))
    dates = [date(2026, 11, 17), date(2026, 11, 18)]
    didx = stats.day_index(times, dates, 0)
    temp = np.full((2, 48), 34.0)
    temp[1, :] = 40.0                                   # second member is warmer all day
    line = stats.daily_mean_snow_line(temp, 3000.0, didx, 2)
    assert not np.isnan(line).any()                     # no precipitation anywhere, still a value every day
    assert line[0, 0] == pytest.approx(3000.0) and line[1, 1] > 3000.0
    short = stats.daily_mean_snow_line(temp[:, :30], 3000.0, didx[:30], 2)
    assert np.isnan(short[:, 1]).all()                  # a partly covered day is blank, not an average of a few hours
