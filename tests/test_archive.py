"""Archive is write-once, ingest never refetches a stored run, history aligns runs by calendar date."""
import time
from datetime import date, datetime, timedelta, timezone

import numpy as np
import pytest

from app import geo
from app.archive import Archive
from app.fetch import ENSEMBLE_URL, META_URL, FetchError
from app.history import History
from app.ingest import MODELS, CHUNK, Ingestor
from app.resorts import LOCS, POINTS, RESORTS
from app.service import Service, assemble


def payload(start: date, storm: dict[date, float], members: int = 4, lat=39.75, lon=-105.75, hours=384):
    """Synthetic API payload: hourly from `start` 00:00; `storm[date]` inches of liquid at 12:00, 20F."""
    t0 = datetime(start.year, start.month, start.day)
    times = [(t0 + timedelta(hours=h)).strftime("%Y-%m-%dT%H:%M") for h in range(hours)]
    hourly = {"time": times}
    names = ["", *[f"_member{i:02d}" for i in range(1, members)]]
    for sfx in names:
        hourly["temperature_2m" + sfx] = [20.0] * hours
        p = [0.0] * hours
        for d, inch in storm.items():
            k = (datetime(d.year, d.month, d.day, 12) - t0) // timedelta(hours=1)
            if 0 <= k < hours:
                p[k] = inch
        hourly["precipitation" + sfx] = p
    return {"latitude": lat, "longitude": lon, "elevation": 3000.0, "hourly": hourly}


def all_points(start, storm, **kw):
    return {loc["id"]: payload(start, storm, **kw) for loc in LOCS}


# ---------- archive ----------
def test_archive_is_write_once(tmp_path):
    a = Archive(tmp_path / "a.db")
    p1 = payload(date(2026, 11, 16), {date(2026, 11, 20): 1.0})
    p2 = payload(date(2026, 11, 16), {date(2026, 11, 20): 9.0})
    assert a.put_points("m", "k1", 100, {"x": p1}) == 1
    assert a.put_points("m", "k1", 100, {"x": p2}) == 0           # second write ignored
    got = a.get_run("m", "k1")["x"]
    assert max(got["hourly"]["precipitation"]) == 1.0              # original kept
    assert a.stored_points("m", "k1") == {"x"}


# ---------- ingest ----------
class FakeClient:
    """Stands in for the network. `runs` = {meta model dir: init}. Counts forecast requests."""

    def __init__(self, archive, runs, change_after_forecast=None):
        self.archive, self.runs, self.forecast_calls, self.meta_calls = archive, dict(runs), 0, 0
        self.change_after_forecast = change_after_forecast
        self.start = date(2026, 11, 16)

    def cooldown_s(self):
        return 0

    def get_json(self, url, params, kind, label):
        if kind == "meta":
            self.meta_calls += 1
            model = url.split("/data/")[1].split("/")[0]
            return {"last_run_initialisation_time": self.runs[model]}
        self.forecast_calls += 1
        n = len(params["latitude"].split(","))
        out = [payload(self.start, {date(2026, 11, 20): 1.0}) for _ in range(n)]
        if self.change_after_forecast:                     # a newer run is published while we fetch
            self.runs.update(self.change_after_forecast)
            self.change_after_forecast = None
        return out if n > 1 else out[0]


RUNS = {"ecmwf_ifs025": 1000, "ncep_gefs025": 2000, "ncep_gefs05": 2000, "ecmwf_aifs025_ensemble": 1100, "cmc_gem_geps": 2100, "ncep_aigefs025": 2200, "google_weathernext2_ensemble": 1200}


def test_ingest_never_refetches_a_stored_run(tmp_path):
    a = Archive(tmp_path / "a.db")
    c = FakeClient(a, RUNS)
    ing = Ingestor(a, c, LOCS)
    rep = ing.check_once()
    assert rep["ecmwf_ifs025"]["status"] == "stored" and rep["ecmwf_ifs025"]["added"] == len(LOCS)
    first = c.forecast_calls
    import math
    per_model = math.ceil(len(LOCS) / CHUNK)
    assert first == len(MODELS) * per_model                    # locations / CHUNK per request, every model
    rep2 = ing.check_once()
    assert rep2["gfs_seamless"]["status"] == "have"
    assert c.forecast_calls == first                            # zero new forecast requests
    # a new ECMWF run appears: only ECMWF is fetched
    c.runs["ecmwf_ifs025"] = 1000 + 21600
    ing.check_once()
    assert c.forecast_calls == first + per_model
    assert [r["init_utc"] for r in a.runs("ecmwf_ifs025")] == [1000, 22600]
    assert len(a.runs("gfs_seamless")) == 1
    assert a.runs("gfs_seamless")[0]["run_key"] == "2000-2000"


def test_ingest_retries_when_run_changes_mid_fetch(tmp_path):
    a = Archive(tmp_path / "a.db")
    c = FakeClient(a, RUNS, change_after_forecast={"ecmwf_ifs025": 5000})
    Ingestor(a, c, LOCS).check_once()
    keys = [r["run_key"] for r in a.runs("ecmwf_ifs025")]
    assert keys == ["5000"]                                     # nothing filed under the stale run id


def test_ingest_fills_missing_points_only(tmp_path):
    a = Archive(tmp_path / "a.db")
    a.put_points("ecmwf_ifs025", "1000", 1000, {r["id"]: payload(date(2026, 11, 16), {}) for r in RESORTS})
    c = FakeClient(a, RUNS)
    Ingestor(a, c, LOCS).check_once()
    assert a.stored_points("ecmwf_ifs025", "1000") == {r["id"] for r in LOCS}
    # IFS only misses the non-resort points; every other model has nothing stored
    import math
    from app.resorts import RESORTS as _R
    assert c.forecast_calls == math.ceil((len(LOCS) - len(_R)) / CHUNK) + (len(MODELS) - 1) * math.ceil(len(LOCS) / CHUNK)


# ---------- history ----------
def test_runs_are_compared_on_calendar_dates_not_day_numbers(tmp_path):
    a = Archive(tmp_path / "a.db")
    storm = date(2026, 11, 22)
    day0 = date(2026, 11, 16)
    # yesterday's run: 1.0 in of liquid on the storm date; today's run (one day later): 2.0 in
    for init, start, inch, key in [(1000, day0 - timedelta(days=1), 1.0, "old"), (1000 + 86400, day0, 2.0, "new")]:
        a.put_points("ecmwf_ifs025", key, init, all_points(start, {storm: inch}))
    h = History(a)
    live = assemble({"ecmwf_ifs025": a.get_run("ecmwf_ifs025", "new")},
                    {"ecmwf_ifs025": {"key": "new", "init_utc": 1000 + 86400}}, full=False)
    # window = the storm day only
    i = live.dates.index(storm) + 1
    r = h.day_over_day(live, [RESORTS[0]["id"]], i, i, 0.1, 12, 1.0, "run")
    assert r["available"]
    assert r["window"] == [storm.isoformat(), storm.isoformat()]
    d = r["by_loc"][RESORTS[0]["id"]]
    assert d["now"]["p50"] == pytest.approx(2 * d["before"]["p50"], rel=1e-6)   # 20 in vs 10 in of snow at 20F, 2:1
    assert d["delta"]["p50"] == pytest.approx(d["before"]["p50"], rel=1e-6)
    # the old run numbers the storm as "day 7", the new run as "day 6": calendar alignment found it
    old = h.dataset_for({"ecmwf_ifs025": "old"})
    assert old.dates.index(storm) == live.dates.index(storm) + 1


def test_day_over_day_unavailable_without_earlier_run(tmp_path):
    a = Archive(tmp_path / "a.db")
    a.put_points("ecmwf_ifs025", "only", 5000, all_points(date(2026, 11, 16), {}))
    live = assemble({"ecmwf_ifs025": a.get_run("ecmwf_ifs025", "only")},
                    {"ecmwf_ifs025": {"key": "only", "init_utc": 5000}}, full=False)
    r = History(a).day_over_day(live, [RESORTS[0]["id"]], 1, 7, 3, 12, 1.0, "run")
    assert r["available"] is False


def test_series_returns_one_entry_per_stored_state(tmp_path):
    a = Archive(tmp_path / "a.db")
    for n in range(3):
        for mid in ("ecmwf_ifs025", "gfs_seamless"):          # both core models are needed for a state
            a.put_points(mid, f"{mid}-k{n}", 1000 + n * 21600, all_points(date(2026, 11, 16), {date(2026, 11, 20): 0.5 + n}))
        time.sleep(0.01)
    h = History(a)
    # force three separate events: stamp fetch times 1 hour apart
    with a._lock:
        for n in range(3):
            a._db.execute("UPDATE snapshots SET fetched_at=? WHERE run_key LIKE ?", (1_000_000 + n * 3600, f"%-k{n}"))
        a._db.commit()
    assert len(h.states()) == 3
    live = assemble({m: a.get_run(m, f"{m}-k2") for m in ("ecmwf_ifs025", "gfs_seamless")}, {}, full=False)
    s = h.series(live, RESORTS[0]["id"], 1, 7, 0.1, 12, 1.0, "run")
    p50 = [c["total"]["p50"] for c in s["cycles"]]
    assert len(p50) == 3 and p50[0] < p50[1] < p50[2]


def test_states_need_both_core_models(tmp_path):
    a = Archive(tmp_path / "a.db")
    a.put_points("ecmwf_ifs025", "k", 1000, all_points(date(2026, 11, 16), {}))
    a.put_points("ecmwf_aifs025", "k", 1000, all_points(date(2026, 11, 16), {}))
    assert History(a).states() == []                           # GFS (core) is missing
    a.put_points("gfs_seamless", "k", 1000, all_points(date(2026, 11, 16), {}))
    assert len(History(a).states()) == 1


# ---------- map ----------
def test_map_leaves_gaps_far_from_points():
    g = geo.idw_field([(39.75, -105.9, 10.0)])
    vals, dist = g["values"], g["dist_km"]
    assert any(v is None for v in vals) and any(v is not None for v in vals)
    for v, d in zip(vals, dist):
        if d is not None and d > geo.RADIUS_KM:
            assert v is None                                   # nothing drawn beyond the reach
        if d is not None and d <= geo.RADIUS_KM - geo.FEATHER_KM:
            assert v == pytest.approx(10.0)                    # a single point fills its own reach


def test_extra_points_sit_in_cells_no_resort_uses():
    cell = lambda r: (round(r["lat"] / 0.25), round(r["lon"] / 0.25))
    used = {cell(r) for r in RESORTS}
    cells = [cell(p) for p in POINTS]
    assert not (set(cells) & used)
    assert len(set(cells)) == len(cells)


def test_gfs_is_fetched_once_per_cycle_even_if_its_grids_publish_apart(tmp_path):
    a = Archive(tmp_path / "a.db")
    c = FakeClient(a, {**RUNS, "ncep_gefs05": 1500})            # the 0.5 degree grid still on the previous run
    ing = Ingestor(a, c, LOCS)
    rep = ing.check_once()
    assert rep["gfs_seamless"]["status"] == "waiting" and a.runs("gfs_seamless") == []
    calls = c.forecast_calls
    ing.check_once()
    assert c.forecast_calls == calls                              # nothing is requested while GFS waits
    c.runs["ncep_gefs05"] = 2000                                 # now both grids are on the same run
    assert ing.check_once()["gfs_seamless"]["status"] == "stored"
    assert len(a.runs("gfs_seamless")) == 1
    before = c.forecast_calls
    ing.check_once()
    assert c.forecast_calls == before                            # and never again


# ---------- a model whose data ends early (WeatherNext 2) ----------
def _truncate(p: dict, keep_hours: int) -> dict:
    h = p["hourly"]
    return {**p, "hourly": {k: (v if k == "time" else [x if i < keep_hours else None for i, x in enumerate(v)]) for k, v in h.items()}}


def test_a_model_that_ends_early_never_shortens_the_horizon():
    start = date(2026, 11, 16)
    storm = {date(2026, 11, 26): 1.0}
    full = all_points(start, storm)
    wn2 = {lid: _truncate(p, 192) for lid, p in all_points(start, storm).items()}   # 8 days of 16
    ds = assemble({"ecmwf_ifs025": full, "google_weathernext2_ensemble": wn2})
    base = assemble({"ecmwf_ifs025": full})
    assert ds.horizon == base.horizon > 8
    rid = RESORTS[0]["id"]
    rd = ds.locs[rid]
    wn2_idx = [k for k, m in enumerate(MODELS) if m["id"] == "google_weathernext2_ensemble"][0]
    assert (rd.model_idx == wn2_idx).sum() == 4
    from app import stats
    # a window past the end of its data leaves WN2 out (constant member set), it does not count it as 0
    s = stats.summarize(rd.snow1, rd.model_idx, ds.horizon, 8, ds.horizon, 0.1, 1.0, "run")
    assert s["n_members"] == 4
    # a window inside its data uses every member
    s2 = stats.summarize(rd.snow1, rd.model_idx, ds.horizon, 1, 6, 0.1, 1.0, "run")
    assert s2["n_members"] == 8
    # cumulative: members whose data ends early drop out instead of being held flat
    assert s["cum"]["p50"][-1] == pytest.approx(stats.summarize(assemble({"ecmwf_ifs025": full}).locs[rid].snow1,
                                                              base.locs[rid].model_idx, base.horizon, 1, base.horizon,
                                                              0.1, 1.0, "run")["cum"]["p50"][-1])
