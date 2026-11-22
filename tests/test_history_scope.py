"""A history view of one resort reads and builds only that resort, and gives the same numbers as the all-resorts build."""
from datetime import date

import pytest

from app.archive import Archive
from app.history import History
from app.resorts import LOCS, RESORTS
from app.service import assemble
from tests.test_archive import payload

CORE = ("ecmwf_ifs025", "gfs_seamless")
RIDS = [r["id"] for r in RESORTS]
DAY0, STORM = date(2026, 11, 16), date(2026, 11, 20)


def points(inches: float) -> dict:
    """Every point stored, each with a different storm size so a resort mixed up with another shows in the numbers."""
    return {loc["id"]: payload(DAY0, {STORM: inches + 0.1 * i}) for i, loc in enumerate(LOCS)}


class Counting(Archive):
    """Counts which points get_run_lazy was asked to read."""
    asked: list

    def get_run_lazy(self, model, run_key, point_ids=None):
        self.asked = getattr(self, "asked", [])
        self.asked.append(None if point_ids is None else set(point_ids))
        return super().get_run_lazy(model, run_key, point_ids)


@pytest.fixture
def arch(tmp_path):
    a = Counting(tmp_path / "a.db")
    for n in range(3):                                           # three stored states, fetched an hour apart
        for mid in CORE:
            a.put_points(mid, f"{mid}-k{n}", 1000 + n * 21600, points(0.5 + n))
    with a._lock:
        for n in range(3):
            a._db.execute("UPDATE snapshots SET fetched_at=? WHERE run_key LIKE ?", (1_000_000 + n * 3600, f"%-k{n}"))
        a._db.commit()
    return a


def models(n: int) -> dict:
    return {m: f"{m}-k{n}" for m in CORE}


def test_get_run_lazy_reads_only_the_points_asked_for(arch):
    everything = arch.get_run_lazy(CORE[0], f"{CORE[0]}-k0")
    some = arch.get_run_lazy(CORE[0], f"{CORE[0]}-k0", [RIDS[0], RIDS[1]])
    assert set(some) == {RIDS[0], RIDS[1]} and len(everything) == len(LOCS)
    assert some[RIDS[0]] == everything[RIDS[0]]
    assert len(arch.get_run_lazy(CORE[0], f"{CORE[0]}-k0", [])) == 0
    assert len(arch.get_run_lazy(CORE[0], f"{CORE[0]}-k0", ["no-such-point"])) == 0


def test_one_resort_dataset_holds_only_that_resort_and_reads_resorts_never_gauge_or_map_points(arch):
    ds = History(arch).dataset_for(models(0), only=[RIDS[3]])
    assert set(ds.locs) == {RIDS[3]}                                      # decoded and built: just that resort
    # read: every resort of the run (once; the archive keeps it compressed for the next caller), never the gauge or map points
    assert arch.asked and all(a == set(RIDS) for a in arch.asked)


def test_a_resorts_numbers_are_the_same_alone_or_with_the_others(arch):
    h = History(arch)
    alone = h.dataset_for(models(1), memoize=False, only=[RIDS[5]]).locs[RIDS[5]]
    together = h.dataset_for(models(1), memoize=False).locs[RIDS[5]]
    assert alone.snow_lv.keys() == together.snow_lv.keys()
    for lv in alone.snow_lv:
        assert alone.snow_lv[lv].tolist() == together.snow_lv[lv].tolist()
    assert alone.model_idx.tolist() == together.model_idx.tolist()


def test_the_default_still_builds_every_resort(arch):
    assert set(History(arch).dataset_for(models(0)).locs) == set(RIDS)


def test_a_full_dataset_in_memory_answers_a_single_resort_without_reading_the_archive(arch):
    h = History(arch)
    full = h.dataset_for(models(0))
    arch.asked = []
    assert h.dataset_for(models(0), only=[RIDS[2]]) is full
    assert arch.asked == []


def test_naming_every_resort_is_the_same_as_naming_none(arch):
    h = History(arch)
    a = h.dataset_for(models(0), only=RIDS)
    assert h.dataset_for(models(0)) is a and len(h._memo) == 1


def test_series_for_one_resort_matches_the_all_resorts_series(arch):
    live = assemble({m: arch.get_run(m, f"{m}-k2") for m in CORE}, {}, full=False)
    rid = RIDS[4]
    alone = History(arch).series(live, rid, 1, 7, 0.1, 12, 1.0, "run")
    together = History(arch).series(live, rid, 1, 7, 0.1, 12, 1.0, "run", only=RIDS)
    assert len(alone["cycles"]) == 3
    assert alone == together


def test_day_over_day_for_one_resort_matches_the_all_resorts_answer(arch):
    live = assemble({m: arch.get_run(m, f"{m}-k2") for m in CORE}, {m: {"key": f"{m}-k2", "init_utc": 1000 + 2 * 21600} for m in CORE}, full=False)
    one = History(arch).day_over_day(live, [RIDS[1]], 1, 7, 0.1, 12, 1.0, "run", hours=6)
    every = History(arch).day_over_day(live, RIDS, 1, 7, 0.1, 12, 1.0, "run", hours=6)
    assert one["available"] and every["available"]
    assert one["by_loc"][RIDS[1]] == every["by_loc"][RIDS[1]]


def test_the_memo_is_bounded_and_drops_the_least_recently_used(arch):
    h = History(arch)
    h.MEMO_MAX_LOCS = 3                                          # room for three single resorts
    for rid in RIDS[:3]:
        h.dataset_for(models(0), only=[rid])
    h.dataset_for(models(0), only=[RIDS[0]])                    # touch the oldest so it is no longer the one to go
    h.dataset_for(models(0), only=[RIDS[3]])
    kept = {k[1] for k in h._memo}
    assert kept == {frozenset([RIDS[0]]), frozenset([RIDS[2]]), frozenset([RIDS[3]])}


def test_memo_never_exceeds_what_the_all_resorts_memo_could_hold(arch):
    assert History.MEMO_MAX_LOCS == 40 * len(RIDS)               # the old worst case: 40 states x every resort
