from datetime import date, datetime, timezone

import numpy as np
import pytest

from app import hourly, stats

NOV, JUL = date(2026, 11, 18), date(2026, 7, 1)         # Mountain standard time (UTC-7) and daylight time (UTC-6)


def grid(today=NOV, days=8):
    return np.datetime64(datetime(today.year, today.month, today.day), "h") + np.arange(days * 24 + 1)


def run(times, precip, temp, w=None, today=NOV, **kw):
    w = np.ones(precip.shape[0]) if w is None else w
    return hourly.profile(times, precip, temp, w, today=today, **kw)


def test_none_when_the_data_does_not_cover_the_window():
    t = grid()
    assert run(t[:100], np.zeros((2, 100)), np.zeros((2, 100))) is None
    assert run(t, np.zeros((2, len(t))), np.zeros((2, len(t))), today=date(2026, 11, 10)) is None


def test_window_is_five_local_days_and_blocks_end_where_model_blocks_end():
    t = grid()
    p, c = np.zeros((2, len(t))), np.full((2, len(t)), 20.0)
    r = run(t, p, c)
    assert r["n"] == 120 and len(r["hours"]["t"]) == 120
    bins = r["bins"]
    assert [b["i0"] for b in bins[1:]] == [b["i1"] for b in bins[:-1]] and bins[0]["i0"] == 0 and bins[-1]["i1"] == 120   # no gaps, no overlap
    assert all(b["i1"] - b["i0"] == 3 for b in bins[1:-1])
    assert all(b["t1"] % (3 * 3600) == 0 for b in bins[:-1])                    # every block ends on a UTC multiple of 3 h
    assert bins[0]["i1"] - bins[0]["i0"] == 2                                            # November: stamps 00:00 and 01:00 fill the first 2 h of the window
    ts = grid(JUL)
    summer = run(ts, np.zeros((2, len(ts))), np.full((2, len(ts)), 50.0), today=JUL)
    assert summer["bins"][0]["i1"] == 3                                                  # July: the offset is 6 h, so the first block is whole


def test_block_amounts_add_up_to_the_hourly_snow():
    t = grid()
    rng = np.random.default_rng(1)
    p = np.repeat(rng.random((4, len(t) // 3 + 1)) * 0.03, 3, axis=1)[:, :len(t)]
    c = np.full(p.shape, 22.0)
    r = run(t, p, c)
    want = stats.hourly_snow(p[:, 1:121], c[:, 1:121]).sum(axis=1).mean()                # precipitation stamped 01:00 .. 24:00 of each day
    assert sum(b["snow"]["mean"] for b in r["bins"]) == pytest.approx(want, abs=1e-3)
    assert r["cum"]["mean"][-1] == pytest.approx(want, abs=1e-3)


def test_accumulation_is_per_member_then_quantile():
    t = grid()
    p, c = np.zeros((4, len(t))), np.full((4, len(t)), 20.0)
    for m, hr in enumerate((10, 30, 60, 100)):                                           # the same storm, a different hour for every member
        p[m, hr] = 0.1
    r = run(t, p, c)
    total = 0.1 * stats.snow_ratio(20.0)
    assert r["cum"]["p10"][-1] == r["cum"]["p50"][-1] == r["cum"]["p90"][-1] == pytest.approx(total, abs=1e-3)
    assert r["cum"]["mean"][-1] == pytest.approx(total, abs=1e-3)
    assert all(a <= b for a, b in zip(r["cum"]["p50"], r["cum"]["p50"][1:]))             # never decreases
    assert all(b["snow"]["p50"] == 0 for b in r["bins"])                                 # each block's median misses the storm; the joint total keeps it


def test_chance_of_precipitation_is_the_weighted_share_of_members():
    t = grid()
    p, c = np.zeros((4, len(t))), np.full((4, len(t)), 20.0)
    p[0, 6] = p[1, 6] = 0.01                                                              # hour index 5 (stamp 06:00): two of four members
    p[2, 6] = 0.0005                                                                      # below the wet-hour threshold
    r = run(t, p, c)
    assert r["hours"]["p_precip"][5] == pytest.approx(0.5)
    assert r["hours"]["p_precip"][4] == 0.0
    r2 = run(t, p, c, w=np.array([3.0, 1.0, 1.0, 1.0]))                                   # a heavier first member
    assert r2["hours"]["p_precip"][5] == pytest.approx(4 / 6, abs=1e-4)           # values are rounded to 4 places
    assert all(0 <= v <= 1 for v in r["hours"]["p_precip"])


def test_mix_shares_split_snow_mix_rain_by_each_members_temperature():
    t = grid()
    p, c = np.zeros((4, len(t))), np.full((4, len(t)), 20.0)
    p[:, 6] = 0.02
    c[:, 6] = (30.0, 33.0, 36.0, 28.0)
    r = run(t, p, c)
    m = {k: v[5] for k, v in r["hours"]["mix"].items()}
    assert m == {"snow": pytest.approx(0.5), "mix": pytest.approx(0.25), "rain": pytest.approx(0.25)}
    assert sum(m.values()) == pytest.approx(1.0)
    assert r["hours"]["mix"]["snow"][0] is None                                           # nothing falling: no split to report


def test_temperature_quantiles_and_now_marker():
    t = grid()
    p = np.zeros((5, len(t)))
    c = np.tile(np.arange(10.0, 15.0)[:, None], (1, len(t)))
    r = run(t, p, c, now=datetime.fromtimestamp(1794985200 + 5.5 * 3600, timezone.utc))
    assert r["hours"]["temp"]["p10"][0] == 10.0 and r["hours"]["temp"]["p50"][0] == 12.0 and r["hours"]["temp"]["p90"][0] == 14.0
    assert r["now_index"] == 5 and r["now_temp"] == 12.0
    assert run(t, p, c, now=datetime(2030, 1, 1, tzinfo=timezone.utc))["now_index"] is None


def test_orographic_multiplier_scales_snow_not_liquid():
    t = grid()
    p, c = np.zeros((2, len(t))), np.full((2, len(t)), 20.0)
    p[:, 20] = 0.1
    a, b = run(t, p, c, orog=1.0), run(t, p, c, orog=1.5)
    assert b["cum"]["p50"][-1] == pytest.approx(a["cum"]["p50"][-1] * 1.5, abs=1e-3)
    assert sum(x["liquid"]["mean"] for x in b["bins"]) == pytest.approx(sum(x["liquid"]["mean"] for x in a["bins"]))


def test_next_24_hours_is_summed_within_each_member():
    t = grid()
    p, c = np.zeros((4, len(t))), np.full((4, len(t)), 20.0)
    for m, hr in enumerate((6, 8, 20, 40)):                         # three members have their storm inside the 24 h from hour 5, one after it
        p[m, hr] = 0.1
    r = run(t, p, c, now=datetime.fromtimestamp(1794985200 + 5.5 * 3600, timezone.utc), threshold=1.0)
    one = 0.1 * stats.snow_ratio(20.0)
    assert r["next24"]["hours"] == 24 and r["next24"]["p_ge"] == pytest.approx(0.75)
    assert r["next24"]["mean"] == pytest.approx(0.75 * one, abs=1e-3) and r["next24"]["p10"] == 0.0
    assert run(t, p, c)["next24"] is None                          # without a clock there is no "now"
