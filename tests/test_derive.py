"""Derived arrays: computed once per run (app/derive.py), stored in `run_daily`, stitched into a dataset without decoding payloads.

The promise: a dataset stitched from derived rows is the dataset `assemble` builds from the payloads (the reference implementation),
and a website that finds rows reads no payload at all.
"""
from datetime import date

import numpy as np
import pytest

from app import derive
from app.archive import Archive
from app.history import History
from app.ingest import MODELS
from app.resorts import LOC_BY_ID, LOCS
from app.service import Service, assemble, stitch
from tests.test_archive import payload

CORE = ("ecmwf_ifs025", "gfs_seamless")
DAY0, STORM = date(2026, 11, 16), date(2026, 11, 20)


def points(day0, inches, members=3):
    return {loc["id"]: payload(day0, {STORM: inches + 0.05 * i}, members=members) for i, loc in enumerate(LOCS)}


def rows_of(runs):
    """What the data job stores and the website reads back, for {model: {point: payload}}."""
    out = {}
    for mid, by in runs.items():
        out[mid] = {}
        for pid, p in by.items():
            parts = derive.pack(derive.derive_point(p, LOC_BY_ID[pid]))
            out[mid][pid] = derive.unpack(parts["snow"], parts["extra"])
    return out


def same(a, b, horizon):
    assert a.dates == b.dates and a.locs.keys() == b.locs.keys()
    for lid, x in a.locs.items():
        y = b.locs[lid]
        assert (x.model_idx == y.model_idx).all() and x.grid == y.grid
        for f in ("snow1", "precip_d", "snowline", "snowline_day", "elig", "hi", "lo"):
            u, v = getattr(x, f), getattr(y, f)
            assert u.shape == v.shape, (lid, f)
            assert (np.isnan(u[:, :horizon]) == np.isnan(v[:, :horizon])).all(), (lid, f)
            np.testing.assert_allclose(u[:, :horizon], v[:, :horizon], atol=1e-3, equal_nan=True, err_msg=f"{lid} {f}")
        for lv in x.snow_lv:
            np.testing.assert_allclose(x.snow_lv[lv][:, :horizon], y.snow_lv[lv][:, :horizon], atol=1e-3, equal_nan=True)
            np.testing.assert_allclose(x.elig_lv[lv][:, :horizon], y.elig_lv[lv][:, :horizon], atol=1e-3, equal_nan=True)


def test_a_stitched_dataset_is_the_one_assemble_builds():
    runs = {"ecmwf_ifs025": points(DAY0, 0.5), "gfs_seamless": points(DAY0, 0.8, members=2)}
    ref, new = assemble(runs, {}, full=True), stitch(rows_of(runs), {}, full=True)
    assert ref.horizon > 0 and new.horizon == ref.horizon
    same(ref, new, ref.horizon)


def test_models_that_start_on_different_days_line_up_on_the_same_dates():
    runs = {"ecmwf_ifs025": points(DAY0, 0.5), "gfs_seamless": points(date(2026, 11, 17), 0.8)}    # one run is a day newer
    ref, new = assemble(runs, {}, full=True), stitch(rows_of(runs), {}, full=True)
    assert new.dates[0] == date(2026, 11, 17)
    # One difference, on purpose: a day that has 23 of its 24 hours (the last day of a run, whose closing 00:00 stamp does not exist)
    # counts as complete for that run alone. `assemble` padded it with the hours of the other models, so it went blank whenever another
    # run reached further, and the horizon of a mixed-start set could end a day sooner. Below that day everything is identical.
    assert new.horizon in (ref.horizon, ref.horizon + 1)
    same(ref, new, ref.horizon)


def test_compact_stitch_needs_only_the_snow_arrays():
    runs = {"ecmwf_ifs025": points(DAY0, 0.5), "gfs_seamless": points(DAY0, 0.8)}
    snow_only = {}
    for mid, by in runs.items():
        snow_only[mid] = {pid: derive.unpack(derive.pack(derive.derive_point(p, LOC_BY_ID[pid]))["snow"]) for pid, p in by.items()}
    ref, new = assemble(runs, {}, full=False), stitch(snow_only, {}, full=False)
    assert new.locs["vail"].precip_d is None and new.locs["vail"].half_lv is None
    for lid in ref.locs:
        np.testing.assert_allclose(ref.locs[lid].snow1, new.locs[lid].snow1, atol=1e-3, equal_nan=True)


def test_the_half_day_totals_are_what_the_map_would_sum_from_the_hours():
    from app import stats
    p = payload(DAY0, {STORM: 1.0}, members=3)
    row = derive.derive_point(p, LOC_BY_ID["vail"])
    times, precip, temp = derive.parse_members(p)
    dates = [DAY0 + (date(2026, 11, 17) - DAY0) * i for i in range(16)]
    want = stats.slot_sum(stats.hourly_snow(precip, temp, 1.0), stats.half_day_index(times, dates), 32, 11)
    np.testing.assert_allclose(row.extra["half.mid"], want, atol=1e-4, equal_nan=True)


def test_packing_round_trips_and_a_part_is_readable_alone():
    row = derive.derive_point(payload(DAY0, {STORM: 1.0}, members=3), LOC_BY_ID["vail"])
    parts = derive.pack(row)
    back = derive.unpack(parts["snow"], parts["extra"])
    assert back.d0 == row.d0 and back.grid == row.grid and back.n_members == 3
    np.testing.assert_allclose(back.snow["top"], row.snow["top"], atol=1e-4, equal_nan=True)
    assert derive.unpack(parts["snow"]).extra is None
    assert len(parts["snow"]) < len(parts["extra"])                      # the history reads the small part
    with pytest.raises(ValueError):                                      # another layout is never mistaken for this one
        monkey = derive.FORMAT
        try:
            derive.FORMAT = monkey + 1
            derive.unpack(parts["snow"])
        finally:
            derive.FORMAT = monkey


# ---------------------------------------------------------------- the archive
@pytest.fixture
def arch(tmp_path):
    return Archive(tmp_path / "a.db")


def test_derived_rows_are_stored_once_and_read_back(arch):
    runs = {"ecmwf_ifs025": points(DAY0, 0.5)}
    rows = {pid: derive.pack(derive.derive_point(p, LOC_BY_ID[pid])) for pid, p in runs["ecmwf_ifs025"].items()}
    assert arch.put_derived("ecmwf_ifs025", "k1", 1000, rows) == len(rows)
    assert arch.put_derived("ecmwf_ifs025", "k1", 1000, rows) == 0       # write-once
    assert arch.derived_have("ecmwf_ifs025") == {"k1": len(rows)}
    got = arch.get_derived("ecmwf_ifs025", "k1", ["vail", "nope"])
    assert set(got) == {"vail"} and got["vail"][1] is not None
    assert arch.get_derived("ecmwf_ifs025", "k1", ["vail"], extra=False)["vail"][1] is None


def test_pruning_drops_old_rows_but_never_the_newest_run(arch):
    rows = {"vail": derive.pack(derive.derive_point(payload(DAY0, {}, members=2), LOC_BY_ID["vail"]))}
    arch.put_derived("gfs_seamless", "old", 1000, rows)
    arch.put_derived("gfs_seamless", "new", 2000, rows)
    out = arch.prune(retention_days=1, now=1000 + 10 * 86400)
    assert out["run_daily"] == 1 and set(arch.derived_have("gfs_seamless")) == {"new"}
    assert arch.prune(retention_days=1, now=1000 + 99 * 86400)["run_daily"] == 0        # the newest run stays however old


def test_the_data_job_derives_what_is_stored_and_only_what_is_missing(arch):
    pts = points(DAY0, 0.5)
    arch.put_points("ecmwf_ifs025", "k1", 1000, pts)                     # stored before derived rows existed
    done = derive.fill_missing(arch, ["ecmwf_ifs025", "gfs_seamless"])
    assert done == {"runs": 1, "rows": len(LOCS)}                         # one row per dataset point; none for anything else
    assert derive.fill_missing(arch, ["ecmwf_ifs025"]) == {"runs": 0, "rows": 0}


def test_gauge_points_get_no_derived_row(arch):
    pts = {**points(DAY0, 0.5), "st-1-CO": payload(DAY0, {STORM: 1.0})}
    arch.put_points("ecmwf_ifs025", "k1", 1000, pts)
    derive.fill_missing(arch, ["ecmwf_ifs025"])
    assert "st-1-CO" not in arch.derived_points("ecmwf_ifs025", "k1")


# ---------------------------------------------------------------- the website
class Counting(Archive):
    """Records every payload read (get_run_lazy) and every derived read."""

    def __init__(self, *a, **k):
        super().__init__(*a, **k)
        self.payload_reads, self.derived_reads = [], []

    def get_run_lazy(self, model, run_key, point_ids=None):
        self.payload_reads.append((model, run_key, None if point_ids is None else len(set(point_ids))))
        return super().get_run_lazy(model, run_key, point_ids)

    def get_derived(self, model, run_key, point_ids, extra=True):
        self.derived_reads.append((model, run_key, extra))
        return super().get_derived(model, run_key, point_ids, extra)


@pytest.fixture
def stored(tmp_path):
    a = Counting(tmp_path / "c.db")
    for mid in ("ecmwf_ifs025", "gfs_seamless"):
        a.put_points(mid, f"{mid}-k", 1000, points(DAY0, 0.5))
    return a


def test_the_site_reads_no_payload_when_rows_exist(stored):
    derive.fill_missing(stored, [m["id"] for m in MODELS])
    stored.payload_reads.clear()
    svc = Service(stored, offline=True, poll=False)
    svc.reload()
    assert svc.dataset is not None and svc.dataset.horizon > 0
    assert stored.payload_reads == []                                    # nothing decoded, nothing read from the payload table
    assert {r[0] for r in stored.derived_reads} == {"ecmwf_ifs025", "gfs_seamless"}


def test_a_run_without_rows_still_loads_from_its_payloads(stored):
    svc = Service(stored, offline=True, poll=False)
    svc.reload()
    ref = assemble({m: stored.get_run(m, f"{m}-k") for m in CORE}, {}, full=True)
    same(ref, svc.dataset, ref.horizon)
    assert stored.payload_reads                                          # the fallback is the old path, resort points only
    assert all(n == len(LOCS) for _, _, n in stored.payload_reads)


def test_history_reads_only_the_snow_arrays(stored):
    derive.fill_missing(stored, [m["id"] for m in MODELS])
    stored.payload_reads.clear(); stored.derived_reads.clear()
    ds = History(stored).dataset_for({m: f"{m}-k" for m in CORE}, only=["vail"])
    assert ds is not None and "vail" in ds.locs and ds.locs["vail"].precip_d is None
    assert stored.payload_reads == [] and all(extra is False for *_, extra in stored.derived_reads)


def test_hourly_detail_comes_from_the_stored_payload_of_one_point(stored):
    derive.fill_missing(stored, [m["id"] for m in MODELS])
    svc = Service(stored, offline=True, poll=False)
    svc.reload()
    assert svc.dataset.locs["vail"].times is None                         # the stitched dataset holds no hourly arrays
    stored.payload_reads.clear()
    rd = svc.hourly_detail("vail")
    assert rd.times is not None and rd.precip_h.shape == rd.temp_h.shape and len(rd.model_idx) == rd.precip_h.shape[0]
    assert stored.payload_reads and all(n == 1 for _, _, n in stored.payload_reads)
    n = len(stored.payload_reads)
    svc.hourly_detail("vail")
    assert len(stored.payload_reads) == n                                  # a second ask is served from the small memo
    assert svc.hourly_detail("nowhere") is None


# ---------------------------------------------------------------- the data job
def test_a_run_fetched_by_the_job_gets_its_derived_rows_in_the_same_pass(tmp_path):
    from app.ingest import Ingestor
    from tests.test_archive import RUNS, FakeClient
    a = Archive(tmp_path / "j.db")
    Ingestor(a, FakeClient(a, RUNS), LOCS).check_once()
    for m in MODELS:
        run = a.runs(m["id"])[0]["run_key"]
        assert a.derived_points(m["id"], run) == {loc["id"] for loc in LOCS}
    assert derive.fill_missing(a, MODELS) == {"runs": 0, "rows": 0}        # the separate step has nothing left to do


def test_a_failed_derivation_never_loses_the_stored_run(tmp_path, monkeypatch):
    from app.ingest import Ingestor
    from tests.test_archive import RUNS, FakeClient
    a = Archive(tmp_path / "j.db")
    monkeypatch.setattr(derive, "store_run", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("boom")))
    ing = Ingestor(a, FakeClient(a, RUNS), LOCS)
    rep = ing.check_once()
    assert rep["ecmwf_ifs025"]["status"] == "stored" and a.stored_points("ecmwf_ifs025", "1000")
    assert "boom" in ing.derive_error
    monkeypatch.undo()
    assert derive.fill_missing(a, MODELS)["rows"] > 0                      # the next pass repairs it from the stored payloads


def test_rows_can_be_built_from_another_archive_without_reading_the_destination_payloads(tmp_path):
    src, dst = Archive(tmp_path / "src.db"), Counting(tmp_path / "dst.db")
    src.put_points("ecmwf_ifs025", "old", 1000, points(DAY0, 0.5))
    src.put_points("ecmwf_ifs025", "new", 10_000_000, points(DAY0, 0.6))
    out = derive.fill_missing(dst, ["ecmwf_ifs025"], source=src, days=14, now=10_000_000 + 3600)
    assert out == {"runs": 1, "rows": len(LOCS)}                          # the old run is outside the window; the newest is always taken
    assert dst.derived_have("ecmwf_ifs025") == {"new": len(LOCS)}
    assert dst.payload_reads == []                                        # the payloads came from the source
    assert derive.fill_missing(dst, ["ecmwf_ifs025"], source=src, days=14, now=10_000_000 + 3600) == {"runs": 0, "rows": 0}


def test_a_snow_only_derivation_is_the_snow_part_of_the_full_one():
    p = payload(DAY0, {STORM: 1.0}, members=3)
    full, lean = derive.derive_point(p, LOC_BY_ID["vail"]), derive.derive_point(p, LOC_BY_ID["vail"], full=False)
    assert lean.extra is None and lean.d0 == full.d0 and lean.grid == full.grid
    for lv in full.snow:
        np.testing.assert_array_equal(lean.snow[lv], full.snow[lv])


def test_history_without_rows_derives_only_the_snow_arrays(stored):
    ds = History(stored).dataset_for({m: f"{m}-k" for m in CORE}, only=["vail"])
    assert ds is not None and ds.locs["vail"].snow1.shape[0] == 6


def test_a_database_without_the_derived_table_still_serves_from_payloads(stored, monkeypatch):
    def no_table(*a, **k):
        raise RuntimeError('relation "snow.run_daily" does not exist')
    monkeypatch.setattr(stored, "get_derived", no_table)
    svc = Service(stored, offline=True, poll=False)
    svc.reload()
    assert svc.dataset is not None and svc.dataset.horizon > 0            # the website works before the schema is applied
