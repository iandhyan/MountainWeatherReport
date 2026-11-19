"""Building a dataset from compressed (lazy) runs gives exactly the same numbers as from decoded ones, in much less memory."""
import tracemalloc
from datetime import date

import numpy as np
import pytest

from app.archive import Archive, LazyRun
from app.service import assemble
from tests.test_archive import all_points

MODELS = ("ecmwf_ifs025", "gfs_seamless")


@pytest.fixture
def arch(tmp_path):
    a = Archive(tmp_path / "a.db")
    for n, mid in enumerate(MODELS):
        a.put_points(mid, f"{mid}-k", 1000 + n, all_points(date(2026, 11, 16), {date(2026, 11, 20): 1.0 + n, date(2026, 11, 24): 0.5}, members=6))
    return a


def both(a):
    eager = {m: a.get_run(m, f"{m}-k") for m in MODELS}
    lazy = {m: a.get_run_lazy(m, f"{m}-k") for m in MODELS}
    return eager, lazy


def test_lazy_run_behaves_like_a_read_only_mapping(arch):
    lazy = arch.get_run_lazy("ecmwf_ifs025", "ecmwf_ifs025-k")
    eager = arch.get_run("ecmwf_ifs025", "ecmwf_ifs025-k")
    assert isinstance(lazy, LazyRun) and len(lazy) == len(eager) and set(lazy) == set(eager)
    pid = next(iter(eager))
    assert lazy[pid] == eager[pid] == lazy.get(pid)
    assert lazy.get("nope") is None and lazy.get("nope", 5) == 5 and "nope" not in lazy and pid in lazy
    with pytest.raises(KeyError):
        lazy["nope"]
    with pytest.raises(TypeError):
        lazy[pid] = {}                                                     # read-only
    assert dict(lazy.items()).keys() == eager.keys()


def test_nothing_is_cached_so_callers_cannot_corrupt_the_run(arch):
    lazy = arch.get_run_lazy("ecmwf_ifs025", "ecmwf_ifs025-k")
    pid = next(iter(lazy))
    lazy[pid]["hourly"]["time"].clear()                                    # mutate one decoded copy...
    assert len(lazy[pid]["hourly"]["time"]) > 0                            # ...the next access decodes afresh


def test_an_unknown_run_is_empty_not_an_error(arch):
    lazy = arch.get_run_lazy("ecmwf_ifs025", "no-such-run")
    assert len(lazy) == 0 and assemble({"ecmwf_ifs025": lazy}) is None


FULL_ONLY = ("precip_d", "snowline", "snowline_day", "times", "precip_h", "temp_h", "elig", "hi", "lo")


def test_the_dataset_is_identical_from_lazy_and_decoded_runs(arch):
    eager, lazy = both(arch)
    for full in (True, False):
        a, b = assemble(eager, {}, full=full), assemble(lazy, {}, full=full)
        assert a.dates == b.dates and a.horizon == b.horizon and set(a.locs) == set(b.locs) and len(a.locs) > 10
        fields = ("model_idx", "snow1") + (FULL_ONLY if full else ())
        for lid, la in a.locs.items():
            lb = b.locs[lid]
            assert la.grid == lb.grid
            for f in fields:
                x, y = getattr(la, f), getattr(lb, f)
                assert (x is None) == (y is None) and x is not None, f
                np.testing.assert_array_equal(x, y, err_msg=f"{lid}.{f}")
            assert la.snow_lv.keys() == lb.snow_lv.keys()
            for lv in la.snow_lv:
                np.testing.assert_array_equal(la.snow_lv[lv], lb.snow_lv[lv])
                if full:
                    np.testing.assert_array_equal(la.elig_lv[lv], lb.elig_lv[lv])


def _nbytes(ds):
    seen, total = set(), 0
    for rd in ds.locs.values():
        arrays = [getattr(rd, f) for f in ("model_idx", "snow1", "precip_d", "snowline", "snowline_day", "times", "precip_h", "temp_h", "elig", "hi", "lo")]
        arrays += list((rd.snow_lv or {}).values()) + list((rd.elig_lv or {}).values())
        for a in arrays:
            if a is not None and id(a) not in seen:
                seen.add(id(a))
                total += a.nbytes
    return total


def test_a_compact_dataset_keeps_only_the_snow_totals_and_is_a_fraction_of_the_size(arch):
    """History keeps one compact dataset per stored forecast state in memory, so each must stay small."""
    eager, _ = both(arch)
    full, compact = assemble(eager, {}, full=True), assemble(eager, {}, full=False)
    for rd in compact.locs.values():
        assert rd.snow1 is not None and rd.snow_lv and rd.model_idx is not None
        assert all(getattr(rd, f) is None for f in FULL_ONLY) and rd.elig_lv is None
    assert _nbytes(compact) < 0.15 * _nbytes(full)


def test_a_model_that_is_missing_or_empty_is_skipped_the_same_way(arch):
    eager, lazy = both(arch)
    lazy2 = {**lazy, "gem_global": arch.get_run_lazy("gem_global", "x")}
    a, b = assemble({MODELS[0]: eager[MODELS[0]]}), assemble({MODELS[0]: lazy[MODELS[0]], "gem_global": lazy2["gem_global"]})
    assert a.horizon == b.horizon
    for lid in a.locs:
        np.testing.assert_array_equal(a.locs[lid].snow1, b.locs[lid].snow1)


def test_lazy_assembly_peaks_at_a_fraction_of_the_decoded_memory(tmp_path):
    a = Archive(tmp_path / "big.db")
    for n, mid in enumerate(MODELS):
        a.put_points(mid, f"{mid}-k", 1000 + n, all_points(date(2026, 11, 16), {date(2026, 11, 20): 1.0}, members=8))

    def peak(load):
        tracemalloc.start()
        try:
            runs = {m: load(m, f"{m}-k") for m in MODELS}
            ds = assemble(runs, {}, full=True)
            assert ds is not None
            return tracemalloc.get_traced_memory()[1]
        finally:
            tracemalloc.stop()
    eager_peak, lazy_peak = peak(a.get_run), peak(a.get_run_lazy)
    assert lazy_peak < eager_peak * 0.7, f"lazy {lazy_peak / 1e6:.0f} MB vs decoded {eager_peak / 1e6:.0f} MB"


def test_history_datasets_come_from_lazy_runs_and_still_match(arch):
    from app.history import History
    ds = History(arch).dataset_for({m: f"{m}-k" for m in MODELS})
    direct = assemble({m: arch.get_run(m, f"{m}-k") for m in MODELS}, {}, full=False)
    assert ds.dates == direct.dates and ds.horizon == direct.horizon
    for lid in ds.locs:
        np.testing.assert_array_equal(ds.locs[lid].snow1, direct.locs[lid].snow1)
