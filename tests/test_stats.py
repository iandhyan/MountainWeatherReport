import numpy as np
import pytest

from app import stats


def fri_sat_set(n=100, storm=6.0, days=6, fri=2, sat=3):
    """Half the members put the whole storm on Friday (day idx 2), half on Saturday."""
    snow = np.zeros((n, days))
    snow[: n // 2, fri] = storm
    snow[n // 2:, sat] = storm
    return snow, np.zeros(n, dtype=int)


def run(snow, model_idx, **kw):
    args = dict(horizon=snow.shape[1], start=1, end=snow.shape[1], threshold=1.0, orographic=1.0,
                weight_mode="run")
    args.update(kw)
    return stats.summarize(snow, model_idx, **args)


def test_fri_sat_marginals_vanish_but_total_survives():
    snow, mi = fri_sat_set()
    r = run(snow, mi)
    # per-day medians are ~0 on both days: the storm "disappears" in the marginals ...
    assert r["daily"]["median"][2] == 0 and r["daily"]["median"][3] == 0
    assert r["naive"]["sum_daily_median"] == 0
    # ... but every member got 6", so the joint total is intact
    assert r["total"]["p50"] == 6.0 and r["total"]["p10"] == 6.0 and r["total"]["p90"] == 6.0


def test_means_are_additive_medians_are_not():
    snow, mi = fri_sat_set()
    r = run(snow, mi)
    assert r["naive"]["sum_daily_mean"] == pytest.approx(r["naive"]["mean_total"])
    assert r["naive"]["sum_daily_median"] != pytest.approx(r["naive"]["median_total"])


def test_first_day_pmf_is_exclusive_and_sums_to_one():
    snow, mi = fri_sat_set()
    r = run(snow, mi)
    pmf = r["timing"]["pmf"]
    assert pmf[2] == 0.5 and pmf[3] == 0.5
    assert sum(pmf) + r["timing"]["p_none"] == pytest.approx(1.0)
    assert r["timing"]["started_by"][-1] == pytest.approx(1.0)
    # P(any day) is 100%, while each day alone is 50%
    assert r["p_any_ge"] == 1.0
    assert r["daily"]["p_ge"][2] == 0.5 and r["daily"]["p_ge"][3] == 0.5


def test_summing_daily_chances_overcounts_when_storm_spans_both_days():
    # 50 members Fri only, 50 members Fri AND Sat (storm lingers)
    snow = np.zeros((100, 6))
    snow[:, 2] = 3.0
    snow[50:, 3] = 3.0
    r = run(snow, np.zeros(100, dtype=int))
    assert r["naive"]["sum_daily_p"] == pytest.approx(1.5)   # naive "150% chance"
    assert r["p_any_ge"] == 1.0                              # truth
    assert r["timing"]["pmf"][2] == 1.0                      # all started Friday; Sat is not a new storm


def test_window_prob_dominates_any_single_day_prob():
    rng = np.random.default_rng(0)
    snow = rng.gamma(0.4, 1.5, size=(80, 10))
    r = run(snow, np.zeros(80, dtype=int), threshold=2.0)
    assert r["p_any_ge"] >= max(p for p in r["daily"]["p_ge"] if p is not None) - 1e-9


def test_window_is_clamped_to_common_horizon():
    snow = np.ones((10, 8))
    r = run(snow, np.zeros(10, dtype=int), horizon=5, end=15)
    assert r["end"] == 5 and r["total"]["p50"] == 5.0


def test_common_horizon_stops_at_first_incomplete_day():
    snow = np.ones((4, 7))
    snow[1, 5] = np.nan
    assert stats.common_horizon(snow) == 5
    snow[0, 2] = np.nan
    assert stats.common_horizon(snow) == 2


def test_model_weighting_equalises_models():
    mi = np.array([0] * 51 + [1] * 31)
    w = stats.weights(mi, "model")
    assert w[mi == 0].sum() == pytest.approx(w[mi == 1].sum())
    assert stats.weights(mi, "run").sum() == 82


def test_wquantile_inverse_cdf():
    x = np.array([1.0, 2.0, 3.0, 4.0])
    w = np.ones(4)
    assert stats.wquantile(x, w, 0.5) == 2.0
    assert stats.wquantile(x, w, 0.9) == 4.0
    assert stats.wquantile(x, np.array([1, 1, 1, 100.0]), 0.5) == 4.0


def test_orographic_scales_linearly():
    snow, mi = fri_sat_set()
    a, b = run(snow, mi), run(snow, mi, orographic=1.5)
    assert b["total"]["p50"] == pytest.approx(a["total"]["p50"] * 1.5)


def test_ratio_and_temperature_gate():
    assert stats.snow_ratio(np.array([34.0]))[0] == 9.0
    assert stats.snow_ratio(np.array([20.0]))[0] == 16.0
    assert stats.snow_ratio(np.array([-20.0]))[0] == 20.0
    assert stats.snow_ratio(np.array([40.0]))[0] == 8.0
    snow = stats.hourly_snow(np.array([0.1, 0.1]), np.array([34.0, 35.0]))
    assert snow[0] == pytest.approx(0.9) and snow[1] == 0.0


def test_midnight_hour_belongs_to_previous_day():
    times = np.array(["2026-11-17T00:00", "2026-11-17T01:00", "2026-11-17T23:00", "2026-11-18T00:00"],
                     dtype="datetime64[h]")
    dates = [np.datetime64("2026-11-17").astype(object), np.datetime64("2026-11-18").astype(object)]
    assert list(stats.day_index(times, dates, 1)) == [-1, 0, 0, 0]
    assert list(stats.day_index(times, dates, 0)) == [0, 0, 0, 1]


def test_partial_day_is_nan_not_undercounted():
    times = np.array([f"2026-11-17T{h:02d}:00" for h in range(1, 24)] + ["2026-11-18T00:00"],
                     dtype="datetime64[h]")
    dates = [np.datetime64("2026-11-17").astype(object)]
    didx = stats.day_index(times, dates, 1)
    hourly = np.ones((2, 24))
    hourly[1, 20:] = np.nan                      # member 1 truncated mid-day
    out = stats.daily_sum(hourly, didx, 1, min_hours=23)
    assert out[0, 0] == 24 and np.isnan(out[1, 0])


def test_member_strip_sorts_by_first_snow_day():
    snow, mi = fri_sat_set(n=10)
    rows = stats.member_strip(snow, mi, 6, 1, 6, 1.0, 1.0)
    assert [r["first"] for r in rows] == [2] * 5 + [3] * 5


def test_half_day_slots_split_at_noon_and_follow_the_preceding_hour():
    """Precipitation stamped 12:00 covers 11-12, so it is morning; stamped 00:00 it belongs to the previous evening."""
    from datetime import date
    dates = [date(2026, 1, 1), date(2026, 1, 2)]
    times = np.array(["2026-01-01T01:00", "2026-01-01T12:00", "2026-01-01T13:00", "2026-01-02T00:00", "2026-01-02T01:00"], dtype="datetime64[h]")
    assert list(stats.half_day_index(times, dates)) == [0, 0, 1, 1, 2]


def test_half_day_slots_sum_to_the_day():
    from datetime import date, timedelta
    dates = [date(2026, 1, 1) + timedelta(days=i) for i in range(2)]
    times = np.arange(np.datetime64("2026-01-01T01:00"), np.datetime64("2026-01-03T01:00"), np.timedelta64(1, "h"))
    x = np.random.default_rng(1).random((3, len(times)))
    halves = stats.slot_sum(x, stats.half_day_index(times, dates), 4, 12)
    days = stats.daily_sum(x, stats.day_index(times, dates, 1), 2, 24)
    assert np.allclose(halves[:, 0::2] + halves[:, 1::2], days)


def test_negative_precipitation_never_becomes_negative_snow():
    p, t = np.array([[-0.01, 0.2, np.nan]]), np.array([[20.0, 20.0, 20.0]])
    out = stats.hourly_snow(p, t)
    assert out[0, 0] == 0 and out[0, 1] > 0 and np.isnan(out[0, 2])


def test_rain_is_summed_within_a_member_before_it_is_ranked():
    # half the members get the rain on day 1 and half on day 2: each day's median is 0, the window median is the whole storm
    rain = np.array([[1.0, 0.0]] * 5 + [[0.0, 1.0]] * 5)
    s = stats.rain_summary(rain, np.zeros(10, dtype=int), 2, 1, 2, "run")
    assert s["daily"]["median"] == [0.0, 0.0] and s["daily"]["p_ge"] == [0.5, 0.5]
    assert s["total"]["p50"] == 1.0 and s["p_any"] == 1.0 and s["min_in"] == stats.RAIN_MIN_IN


def test_rain_leaves_out_members_without_the_whole_window_and_can_skip_the_days():
    rain = np.array([[0.2, 0.2], [0.0, np.nan]])
    s = stats.rain_summary(rain, np.zeros(2, dtype=int), 2, 1, 2, "run", daily=False)
    assert s["total"]["p50"] == 0.4 and s["p_any"] == 1.0 and "daily" not in s
