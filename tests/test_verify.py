"""Model performance (app/verify.py): station snapshots at fixed leads, and the scores built from them."""
from datetime import date, timedelta
from types import SimpleNamespace

import numpy as np
import pytest

from app import verify as V
from app.archive import Archive
from app.snotel import local_midnight_ts
from app.stations import station_points
from tests.test_archive import payload

D0 = date(2026, 11, 1)
STATIONS = station_points(1)[:2]
TRIPS = {s["id"]: s["triplet"] for s in STATIONS}


def init_for(day: date, lead_h: float) -> int:
    """The run time that is `lead_h` hours before local midnight starting `day`."""
    return int(local_midnight_ts(day) - lead_h * 3600)


# ---------------------------------------------------------------- recording
def test_leads_are_picked_within_twelve_hours_and_nothing_else():
    assert V._lead_for(24) == 1 and V._lead_for(12) == 1 and V._lead_for(35.9) == 1
    assert V._lead_for(36) is None and V._lead_for(11.9) is None
    assert V._lead_for(120) == 5 and V._lead_for(240) == 10 and V._lead_for(360) == 15
    assert V._lead_for(72) is None


def test_a_run_yields_one_row_per_lead_with_the_ensemble_numbers():
    start = date(2026, 11, 16)
    p = payload(start, {date(2026, 11, 20): 1.0}, members=5)
    rows = V.snapshot_rows("m", init_for(start, 24), p, "415:CO:SNTL")
    assert {r["lead_d"] for r in rows} == {1, 5, 10, 15} and len(rows) == 4
    five = next(r for r in rows if r["lead_d"] == 5)
    assert five["target_day"] == "2026-11-20" and five["mean"] == pytest.approx(1.0) and five["n_members"] == 5
    assert five["p_ge10"] == five["p_ge25"] == five["p_ge50"] == 1.0 and five["p10"] == five["p90"] == pytest.approx(1.0)
    one = next(r for r in rows if r["lead_d"] == 1)
    assert one["mean"] == 0.0 and one["p_ge10"] == 0.0 and one["lead_h"] == pytest.approx(24.0)


def test_probabilities_count_members_and_negatives_are_clamped():
    start = date(2026, 11, 16)
    p = payload(start, {date(2026, 11, 17): 0.3}, members=4)
    h = p["hourly"]
    k = h["precipitation_member01"].index(0.3)
    h["precipitation_member01"][k] = 0.0                           # one of four members has no storm
    h["precipitation_member02"][k] = -0.2                          # rounding noise below zero must not pull the mean down
    rows = V.snapshot_rows("m", init_for(start, 24 + 24), p, "x")     # day 17 is 48 h out: no lead row; use lead 1 day = 16th
    assert rows == [] or all(r["lead_d"] != 1 or r["target_day"] != "2026-11-17" for r in rows)
    rows = V.snapshot_rows("m", init_for(date(2026, 11, 17), 24), p, "x")
    one = next(r for r in rows if r["lead_d"] == 1)
    assert one["target_day"] == "2026-11-17" and one["n_members"] == 4
    assert one["p_ge25"] == pytest.approx(0.5) and one["p_ge10"] == pytest.approx(0.5)      # members 0 and 3 have it; 1 has none, 2 is clamped to 0
    assert one["mean"] == pytest.approx(0.15)


def test_the_run_closest_to_the_nominal_lead_wins_whatever_order_they_arrive_in(tmp_path):
    for order in ("far-first", "near-first"):
        a = Archive(tmp_path / f"{order}.db")
        start = date(2026, 11, 16)
        pid = next(iter(TRIPS))
        for key, lead_h, inches in (("far", 128, 1.0), ("near", 121, 2.0)) if order == "far-first" else (("near", 121, 2.0), ("far", 128, 1.0)):
            a.put_points("m", key, init_for(date(2026, 11, 20), lead_h), {pid: payload(start, {date(2026, 11, 20): inches})})
            V.record_run(a, "m", key, init_for(date(2026, 11, 20), lead_h), TRIPS)
        rows = [r for r in a.fcst_since("2026-11-01") if r["lead_d"] == 5 and r["target_day"] == "2026-11-20"]
        assert len(rows) == 1 and rows[0]["mean"] == pytest.approx(2.0) and rows[0]["lead_h"] == pytest.approx(121.0)


def test_record_new_runs_is_repeatable_and_waits_for_missing_stations(tmp_path):
    a = Archive(tmp_path / "a.db")
    start = date(2026, 11, 16)
    ids = list(TRIPS)
    init = init_for(start, 24)
    a.put_points("m", "r1", init, {ids[0]: payload(start, {date(2026, 11, 20): 1.0})})             # one of two stations: incomplete
    now = init + 86400
    assert V.record_new_runs(a, ["m"], TRIPS, now) == 4
    assert a.kv_get("verify_done:m") == {"r1": 1}                                                   # one station recorded, one still to come
    assert V.record_new_runs(a, ["m"], TRIPS, now) == 0                                             # nothing new in the run: nothing is decoded again
    a.put_points("m", "r1", init, {ids[1]: payload(start, {date(2026, 11, 20): 1.0})})
    assert V.record_new_runs(a, ["m"], TRIPS, now) == 8                                             # both stations now; the first is rewritten identically
    assert a.kv_get("verify_done:m") == {"r1": 2}
    assert V.record_new_runs(a, ["m"], TRIPS, now) == 0                                             # complete: never looked at again
    assert len(a.fcst_since("2026-11-01")) == 8
    assert V.record_new_runs(a, ["m"], {"st-nowhere": "0:XX:SNTL"}, now) == 0                       # a run with none of the stations is skipped, not an error


def test_recording_reads_only_the_station_points_never_the_whole_run(tmp_path):
    """Reading a whole run (point_ids=None) skips the caches and, on Postgres, pulls every point of it over the network: about 1 GB
    a month of Supabase egress for nothing. Recording must ask for the station points only."""
    a = Archive(tmp_path / "a.db")
    start = date(2026, 11, 16)
    init = init_for(start, 24)
    a.put_points("m", "r1", init, {**{pid: payload(start, {date(2026, 11, 20): 1.0}) for pid in TRIPS},
                                   "vail": payload(start, {date(2026, 11, 20): 9.0})})
    asked = []
    real = a.get_run_lazy

    def spy(model, run_key, point_ids=None):
        assert point_ids is not None, "read the whole run"
        asked.append(sorted(point_ids))
        return real(model, run_key, point_ids)

    a.get_run_lazy = spy
    written, present = V.record_run(a, "m", "r1", init, TRIPS)
    assert present == 2 and written == 8 and asked == [sorted(TRIPS)]


def test_old_runs_are_not_considered(tmp_path):
    a = Archive(tmp_path / "a.db")
    start = date(2026, 11, 16)
    a.put_points("m", "r1", init_for(start, 24), {next(iter(TRIPS)): payload(start, {})})
    assert V.record_new_runs(a, ["m"], TRIPS, init_for(start, 24) + 40 * 86400) == 0


# ---------------------------------------------------------------- observations
def test_observed_increments_clamp_dips_and_skip_gaps(tmp_path):
    a = Archive(tmp_path / "a.db")
    rows = [("s", "2026-11-01", "PREC", 1.0), ("s", "2026-11-02", "PREC", 1.6), ("s", "2026-11-03", "PREC", 1.5),
            ("s", "2026-11-05", "PREC", 2.0)]
    a.obs_put(rows)
    inc = V.observed_increments(a, "s", date(2026, 11, 1))
    assert inc == {date(2026, 11, 2): 0.6, date(2026, 11, 3): 0.0}                                   # 11-05 follows a gap: no increment


# ---------------------------------------------------------------- scoring
STORMS = [D0 + timedelta(days=i) for i in (3, 9, 15, 21)]


def build(tmp_path, models, days=25, stamp_offset=0, shift=0, leads=(1, 5), name="s.db"):
    """models: {id: fn(day) -> forecast mean}. The observed storms are 0.6 in on STORMS, stamped `stamp_offset` days late."""
    a = Archive(tmp_path / name)
    for s in STATIONS:
        trip, cum, rows = s["triplet"], 0.0, []
        for i in range(-1, days + 3):
            d = D0 + timedelta(days=i)
            cum += 0.6 if (d - timedelta(days=stamp_offset)) in STORMS else 0.0
            rows.append((trip, d.isoformat(), "PREC", round(cum, 2)))
        a.obs_put(rows)
        fc = []
        for mid, fn in models.items():
            for i in range(days):
                d = D0 + timedelta(days=i)
                m = fn(d)
                for lead in leads:
                    fc.append({"model": mid, "station": trip, "target_day": d.isoformat(), "lead_d": lead, "init_utc": 1, "lead_h": lead * 24.0,
                               "n_members": 10, "mean": m, "p10": m, "p50": m, "p90": m,
                               "p_ge10": float(m >= 0.1), "p_ge25": float(m >= 0.25), "p_ge50": float(m >= 0.5)})
        a.fcst_put(fc)
    summary = V.build_summary(a, [{"id": m} for m in models], STATIONS, shift, D0 + timedelta(days=days + 3), 1000.0)
    return a, summary


GOOD = lambda d: 0.6 if d in STORMS else 0.0
MISSED = lambda d: 0.3 if (d - timedelta(days=3)) in STORMS else 0.0      # never sees a storm; sees one three days after each (outside the storm's window)
LATE = lambda d: 0.6 if (d - timedelta(days=1)) in STORMS else 0.0


def test_the_accurate_model_scores_best_and_gets_the_largest_weight(tmp_path):
    _, s = build(tmp_path, {"good": GOOD, "bad": MISSED})
    cell = s["scores"]["30d"]["all"]["1"]
    good, bad = cell["models"]["good"], cell["models"]["bad"]
    assert cell["n"] == 50 and cell["ranked"] == ["good", "bad"]
    assert good["mae"] == 0.0 and bad["mae"] > 0.1
    assert good["brier"] == 0.0 and bad["brier"] > 0.25
    assert good["pod"] == 1.0 and bad["pod"] == 0.0 and good["csi"] == 1.0 and bad["far"] == 1.0
    assert good["weight"] > bad["weight"] and good["weight"] + bad["weight"] == pytest.approx(1.0, abs=0.01)
    assert cell["pairs"]["good|bad"] >= 0.95 and cell["pairs"]["bad|good"] <= 0.05


def test_timing_separates_a_late_model_from_an_on_time_one_and_counts_misses(tmp_path):
    _, s = build(tmp_path, {"good": GOOD, "late": LATE, "bad": MISSED})
    models = s["scores"]["30d"]["all"]["5"]["models"]
    assert models["good"]["timing"]["median_abs"] == 0.0 and models["good"]["timing"]["within1"] == 1.0
    assert models["late"]["timing"]["mean_err"] == pytest.approx(1.0, abs=0.01)          # positive = the forecast storm came late
    assert models["late"]["timing"]["within1"] == 1.0
    assert models["bad"]["timing"]["missed"] == models["bad"]["timing"]["events"] == 8      # 4 storms at each of 2 stations
    assert models["bad"]["timing"]["median_abs"] is None


def test_events_list_has_each_models_view_of_the_recent_storms(tmp_path):
    _, s = build(tmp_path, {"good": GOOD, "bad": MISSED})
    ev = s["events"][0]
    assert ev["total"] == 0.6 and ev["end"] == STORMS[-1].isoformat()
    assert ev["leads"]["5"]["good"] == {"obs_total": 0.6, "fc_total": 0.6, "err_days": 0.0}
    assert ev["leads"]["5"]["bad"]["err_days"] is None


def test_the_day_shift_setting_decides_which_forecast_day_an_observation_belongs_to(tmp_path):
    _, plain = build(tmp_path, {"good": GOOD, "bad": MISSED}, stamp_offset=1, shift=0, name="a.db")
    _, shifted = build(tmp_path, {"good": GOOD, "bad": MISSED}, stamp_offset=1, shift=-1, name="b.db")
    assert plain["scores"]["30d"]["all"]["1"]["models"]["good"]["mae"] > 0.05
    assert shifted["scores"]["30d"]["all"]["1"]["models"]["good"]["mae"] == 0.0 and shifted["shift"] == -1
    # the check of the shift itself: observations stamped a day late fit the forecast best one day earlier
    al = plain["alignment"]
    assert al["-1"]["corr"] > 0.8 and al["-1"]["corr"] > al["0"]["corr"] + 0.3 and al["-1"]["corr"] > al["1"]["corr"]


def test_regions_are_scored_separately(tmp_path):
    a, s = build(tmp_path, {"good": GOOD, "bad": MISSED})
    regions = [r["id"] for r in s["regions"]]
    assert regions[0] == "all" and STATIONS[0]["region"] in regions
    only = s["scores"]["30d"][STATIONS[0]["region"]]["1"]
    assert only["models"]["good"]["mae"] == 0.0 and "pairs" not in only


def test_a_small_sample_reports_a_count_but_no_ranking(tmp_path):
    _, s = build(tmp_path, {"good": GOOD, "bad": MISSED}, days=8)
    cell = s["scores"]["30d"]["all"]["1"]
    assert cell["n"] == 16 and cell["models"] == {} and "ranked" not in cell


def test_leads_without_snapshots_are_empty_not_missing(tmp_path):
    _, s = build(tmp_path, {"good": GOOD, "bad": MISSED}, leads=(1,))
    assert s["scores"]["30d"]["all"]["10"] == {"n": 0, "models": {}}
    assert set(s["scores"]["30d"]["all"]) == {"1", "5", "10", "15"}


def test_a_model_with_far_less_data_does_not_shrink_everyone_elses_sample(tmp_path):
    a, s = build(tmp_path, {"good": GOOD, "bad": MISSED, "new": GOOD})
    a._w("DELETE FROM fcst_station_daily WHERE model='new' AND target_day>?", ((D0 + timedelta(days=3)).isoformat(),))
    s = V.build_summary(a, [{"id": m} for m in ("good", "bad", "new")], STATIONS, 0, D0 + timedelta(days=28), 1000.0)
    cell = s["scores"]["30d"]["all"]["1"]
    assert cell["n"] == 50 and set(cell["models"]) == {"good", "bad"} and cell["excluded"] == ["new"]


def test_the_summary_is_json_friendly_and_small(tmp_path):
    import json
    _, s = build(tmp_path, {"good": GOOD, "bad": MISSED, "late": LATE})
    assert len(json.dumps(s)) < 150_000


# ---------------------------------------------------------------- weights
def parts(maes, briers, n_eff):
    return {i: {"_mae_w": m, "_brier_w": b, "_n_eff": n_eff} for i, (m, b) in enumerate(zip(maes, briers))}


def test_equal_models_get_equal_weights():
    w = V.suggested_weights(parts([0.1, 0.1, 0.1], [0.05, 0.05, 0.05], 500))
    assert [round(x[1], 6) for x in w.values()] == [round(1 / 3, 6)] * 3


def test_weights_follow_skill_and_sum_to_one():
    w = V.suggested_weights(parts([0.08, 0.10, 0.14], [0.04, 0.05, 0.08], 800))
    assert w[0][1] > w[1][1] > w[2][1] and sum(x[1] for x in w.values()) == pytest.approx(1.0)
    assert w[0][0] < w[1][0] < w[2][0]


def test_thin_evidence_keeps_weights_near_equal():
    thin = V.suggested_weights(parts([0.05, 0.20], [0.02, 0.10], 15))
    rich = V.suggested_weights(parts([0.05, 0.20], [0.02, 0.10], 1500))
    assert abs(thin[0][1] - 0.5) < abs(rich[0][1] - 0.5)
    assert abs(thin[0][1] - 0.5) < 0.05


# ---------------------------------------------------------------- storms and timing
def test_storm_events_merge_one_dry_day_and_drop_light_ones():
    obs = {D0 + timedelta(days=i): v for i, v in {1: 0.3, 3: 0.4, 10: 0.2, 20: 0.5, 21: 0.1}.items()}
    ev = V.storm_events(obs)
    assert ev == [(D0 + timedelta(days=1), D0 + timedelta(days=3), 0.7), (D0 + timedelta(days=20), D0 + timedelta(days=21), 0.6)]


def test_timing_error_is_signed_and_a_missed_storm_has_none():
    first = last = D0 + timedelta(days=10)
    span = [D0 + timedelta(days=i) for i in range(8, 13)]
    obs = {d: (1.0 if d == first else 0.0) for d in span}
    late = {d: (1.0 if d == first + timedelta(days=1) else 0.0) for d in span}
    early = {d: (1.0 if d == first - timedelta(days=2) else 0.0) for d in span}
    assert V.timing_for_event(obs, late, first, last)["err_days"] == pytest.approx(1.0)
    assert V.timing_for_event(obs, early, first, last)["err_days"] == pytest.approx(-2.0)
    assert V.timing_for_event(obs, {d: 0.0 for d in span}, first, last)["err_days"] is None
    assert V.timing_for_event(obs, {first: 1.0}, first, last) is None                    # too few forecast days to judge


# ---------------------------------------------------------------- the ingest step
def settings(**kw):
    return SimpleNamespace(**{"verify_stations": 3, "verify_days": 0, "obs_day_shift": 0, "station_keep_days": 2.0, **kw})


def test_update_records_runs_and_rebuilds_the_summary_only_when_something_changed(tmp_path):
    a = Archive(tmp_path / "a.db")
    start = date(2026, 11, 16)
    pid = next(iter(TRIPS))
    init = init_for(start, 24)
    a.put_points("m", "r1", init, {pid: payload(start, {date(2026, 11, 20): 1.0})})
    now = init + 86400.0
    first = V.update(a, settings(), [{"id": "m"}], now=now)
    assert first == {"written": 4, "summary": True}
    assert a.kv_get(V.SUMMARY_KEY)["generated"] == now
    again = V.update(a, settings(), [{"id": "m"}], now=now + 60)
    assert again == {"written": 0, "summary": False}                         # the run has nothing new, so nothing is decoded and the summary stands
    assert len(a.fcst_since("2026-11-01")) == 4
    # a new run changes the picture
    a.put_points("m", "r2", init + 3600, {pid: payload(start, {date(2026, 11, 20): 1.0})})
    assert V.update(a, settings(), [{"id": "m"}], now=now + 120)["summary"] is True
    # six hours on, the summary is rebuilt anyway (new observations arrive without any new run)
    assert V.update(a, settings(), [{"id": "m"}], now=now + 7 * 3600)["summary"] is True


def test_update_is_off_without_stations(tmp_path):
    a = Archive(tmp_path / "a.db")
    assert V.update(a, settings(verify_stations=0), [{"id": "m"}]) == {"written": 0, "summary": False, "off": True}
    assert a.kv_get(V.SUMMARY_KEY) is None


def test_update_prunes_old_snapshots(tmp_path):
    a = Archive(tmp_path / "a.db")
    a.fcst_put([{"model": "m", "station": "x", "target_day": "2026-01-01", "lead_d": 1, "init_utc": 1, "lead_h": 24.0, "n_members": 1,
                 "mean": 0.0, "p10": 0.0, "p50": 0.0, "p90": 0.0, "p_ge10": 0.0, "p_ge25": 0.0, "p_ge50": 0.0}])
    V.update(a, settings(verify_days=30), [{"id": "m"}], now=local_midnight_ts(date(2026, 11, 20)))
    assert a.fcst_since("2025-01-01") == []


def test_building_the_summary_scales_to_a_full_season(tmp_path):
    """A season of data for every station and six models builds in a couple of seconds and stays small."""
    import json
    import time
    a = Archive(tmp_path / "big.db")
    stations = station_points(3)
    ids = [f"m{i}" for i in range(6)]
    rng = np.random.default_rng(1)
    fc, ob = [], []
    for s in stations:
        cum = 0.0
        for i in range(120):
            d = D0 + timedelta(days=i)
            inc = float(rng.choice([0, 0, 0, 0.1, 0.3, 0.8]))
            cum += inc
            ob.append((s["triplet"], d.isoformat(), "PREC", round(cum, 2)))
            for mid in ids:
                m = max(0.0, inc + float(rng.normal(0, 0.15)))
                for lead in V.LEADS:
                    fc.append({"model": mid, "station": s["triplet"], "target_day": d.isoformat(), "lead_d": lead, "init_utc": 1,
                               "lead_h": lead * 24.0, "n_members": 30, "mean": m, "p10": m, "p50": m, "p90": m,
                               "p_ge10": float(m >= .1), "p_ge25": float(m >= .25), "p_ge50": float(m >= .5)})
    a.obs_put(ob)
    a.fcst_put(fc)
    t = time.time()
    s = V.build_summary(a, [{"id": m} for m in ids], stations, 0, D0 + timedelta(days=125), 1.0)
    assert time.time() - t < 30
    assert len(json.dumps(s)) < 400_000 and 0.98 * len(fc) < s["pairs"] <= len(fc)          # the first day of each series has no increment


# ---------------------------------------------------------------- what the website serves
def test_the_view_serves_one_window_and_region_without_the_other_cells(tmp_path):
    _, s = build(tmp_path, {"good": GOOD, "bad": MISSED})
    v = V.view(s, "30d", "all", 12)
    assert v["ready"] is True and v["window"] == "30d" and v["region"] == "all" and "scores" not in v
    assert set(v["cells"]) == {"1", "5", "10", "15"} and v["cells"]["1"]["ranked"] == ["good", "bad"]
    assert {"events", "series", "alignment", "regions", "models", "through", "shift", "params"} <= set(v)
    other = V.view(s, "14d", STATIONS[0]["region"])
    assert other["region"] == STATIONS[0]["region"] and other["cells"] != v["cells"]


def test_the_view_says_so_when_nothing_is_scored_and_rejects_an_unknown_region(tmp_path):
    assert V.view(None, "30d", "all", 7) == {"ready": False, "stations": 7}
    _, s = build(tmp_path, {"good": GOOD})
    assert V.view(s, "30d", "atlantis") is None and V.view(s, "forever", "all") is None


def test_the_summary_names_the_models_for_the_page(tmp_path):
    s = V.build_summary(Archive(tmp_path / "e.db"), [{"id": "a", "name": "Model A", "short": "A", "ai": True}, {"id": "b"}], STATIONS, 0, D0, 1.0)
    assert s["models"] == [{"id": "a", "name": "Model A", "short": "A", "ai": True}, {"id": "b", "name": "b", "short": "b", "ai": False}]
    assert s["pairs"] == 0 and all(c["n"] == 0 for c in s["scores"]["30d"]["all"].values())


def test_the_page_the_route_and_the_nav_exist():
    from pathlib import Path
    root = Path(__file__).resolve().parent.parent
    main = (root / "app" / "main.py").read_text(encoding="utf-8")
    assert '@app.get("/api/performance")' in main and '@app.get("/performance"' in main
    seg = main.split('@app.get("/api/performance")')[1].split("@app.get(")[0]
    assert "kv_get" in seg and "client" not in seg and "svc" not in seg and "snotel" not in seg          # the website only reads the stored document
    assert (root / "static" / "pages" / "performance.html").is_file() and (root / "static" / "js" / "performance.js").is_file()
    assert "['performance', '/performance', 'Model accuracy']" in (root / "static" / "js" / "shell.js").read_text(encoding="utf-8")


# ---------------------------------------------------------------- the ingest step as a pass runs it
def test_the_verify_step_reports_what_it_did(tmp_path):
    from app import ingest_once as I
    from app.config import Settings
    a = Archive(tmp_path / "a.db")
    start = date(2026, 11, 16)
    pid = next(iter(TRIPS))
    a.put_points("ecmwf_ifs025", "r1", init_for(start, 24), {pid: payload(start, {date(2026, 11, 20): 1.0})})
    parts = I.Parts(Settings.from_env({"SNOW_ROLE": "ingest"}))
    parts._made["archive"] = a
    from unittest import mock
    with mock.patch("time.time", return_value=init_for(start, 24) + 86400.0):
        status, detail = I.step_verify(parts)
    assert status == "stored" and "snapshot rows" in detail and "summary rebuilt" in detail
    assert a.kv_get(V.SUMMARY_KEY) is not None
    off = I.Parts(Settings.from_env({"SNOW_ROLE": "ingest", "SNOW_VERIFY_STATIONS_PER_RESORT": "0"}))
    off._made["archive"] = a
    assert I.step_verify(off) == ("ok", "off (SNOW_VERIFY_STATIONS_PER_RESORT=0)")


def test_the_pass_fetches_station_points_and_downloads_their_observations(tmp_path):
    from app import ingest_once as I
    from app.config import Settings
    from app.resorts import LOCS
    parts = I.Parts(Settings.from_env({"SNOW_ROLE": "ingest"}))
    parts._made.update(archive=Archive(tmp_path / "a.db"), client=object())
    ids = [r["id"] for r in parts.ingestor.locs]
    stations = station_points(3)
    assert ids == [loc["id"] for loc in LOCS] + [s["id"] for s in stations]
    assert parts.snotel.extra == sorted({s["triplet"] for s in stations})
    assert I.STEPS.index("verify") > I.STEPS.index("snotel") and I.STEPS.index("verify") < I.STEPS.index("housekeeping")
    assert "verify" in I.FAST and I.step_verify.__name__ == "step_verify" and "verify" not in I.CRITICAL


def test_update_drops_the_station_payloads_only_after_their_snapshots_are_kept(tmp_path):
    a = Archive(tmp_path / "a.db")
    start = date(2026, 11, 16)
    pid = next(iter(TRIPS))
    old_init, new_init = init_for(start, 24), init_for(start, 24) + 5 * 86400
    for key, init in (("r_old", old_init), ("r_new", new_init)):
        a.put_points("m", key, init, {pid: payload(start, {date(2026, 11, 20): 1.0}), "alta": payload(start, {})})
    now = new_init + 3600.0
    out = V.update(a, settings(), [{"id": "m"}], now=now)
    assert out["written"] > 4 and a.kv_get("verify_done:m") == {"r_old": 1, "r_new": 1}      # both runs were recorded before anything was dropped
    assert a.stored_points("m", "r_old") == {"alta"} and a.stored_points("m", "r_new") == {pid, "alta"}
    assert len(a.fcst_since("2026-11-01")) >= 4                                     # the compact snapshots remain
    kept = V.update(a, settings(station_keep_days=0), [{"id": "m"}], now=now + 10)
    assert a.stored_points("m", "r_new") == {pid, "alta"} and kept["written"] == 0
