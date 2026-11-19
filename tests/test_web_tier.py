"""A web-only process serves what another process ingests: it notices new runs, survives a flaky archive, and does not
re-query the run list on every request."""
import time
from datetime import date

import pytest

from app.archive import Archive, open_archive
from app.config import Settings
from app.service import Service
from tests.test_archive import all_points


def put_run(a, tag, init, storm=1.0):
    for mid in ("ecmwf_ifs025", "gfs_seamless"):
        a.put_points(mid, f"{mid}-{tag}", init, all_points(date(2026, 11, 16), {date(2026, 11, 20): storm}, members=3))


def wait_for(cond, timeout=20.0):
    end = time.time() + timeout
    while time.time() < end:
        if cond():
            return True
        time.sleep(0.05)
    return False


def keys(svc):
    return {m: i["key"] for m, i in svc.dataset.runs.items()}


# ---------- the watcher ----------
def test_the_watcher_picks_up_a_run_added_by_another_process(tmp_path):
    a = Archive(tmp_path / "a.db")
    put_run(a, "k1", 1000)
    svc = Service(a, offline=True, poll=False, watch_s=0.05)
    svc.start()
    try:
        assert keys(svc) == {"ecmwf_ifs025": "ecmwf_ifs025-k1", "gfs_seamless": "gfs_seamless-k1"}
        before = svc.dataset
        put_run(a, "k2", 2000, storm=4.0)                                # the ingest job stored a newer run
        # each model's run lands in its own transaction, so the watcher may legitimately reload once in between: wait for the end state
        assert wait_for(lambda: svc.dataset is not before and keys(svc) == {"ecmwf_ifs025": "ecmwf_ifs025-k2", "gfs_seamless": "gfs_seamless-k2"})
    finally:
        svc.stop()


def test_the_watcher_does_not_rebuild_the_dataset_when_nothing_changed(tmp_path):
    a = Archive(tmp_path / "a.db")
    put_run(a, "k1", 1000)
    svc = Service(a, offline=True, poll=False, watch_s=0.05)
    svc.start()
    try:
        before = svc.dataset
        time.sleep(0.5)                                                  # ~10 watch ticks
        assert svc.dataset is before and svc.error is None
    finally:
        svc.stop()


def test_newer_run_stored_logic(tmp_path):
    a = Archive(tmp_path / "a.db")
    svc = Service(a, offline=True, poll=False)
    assert svc.newer_run_stored() is False                               # empty archive, no dataset: nothing to load
    put_run(a, "k1", 1000)
    assert svc.newer_run_stored() is True                                # data exists but nothing is loaded yet
    svc.reload()
    assert svc.newer_run_stored() is False
    put_run(a, "k2", 2000)
    assert svc.newer_run_stored() is True
    svc.reload()
    assert svc.newer_run_stored() is False
    a.put_points("ecmwf_ifs025", "ecmwf_ifs025-old", 500, all_points(date(2026, 11, 16), {}, members=3))   # an OLDER run arriving late
    assert svc.newer_run_stored() is False


def test_the_watcher_loads_data_that_arrives_after_an_empty_start(tmp_path):
    a = Archive(tmp_path / "a.db")
    svc = Service(a, offline=True, poll=False, watch_s=0.05)
    svc.start()
    try:
        assert svc.dataset is None
        put_run(a, "k1", 1000)
        assert wait_for(lambda: svc.dataset is not None)
    finally:
        svc.stop()


class FlakyArchive(Archive):
    """An archive whose reads fail while `down` is set (e.g. the database restarts)."""
    down = False

    def _q(self, sql, params=()):
        if self.down:
            raise ConnectionError("database unreachable")
        return super()._q(sql, params)


def test_a_database_outage_at_startup_does_not_crash_and_recovers(tmp_path):
    a = FlakyArchive(tmp_path / "a.db")
    put_run(a, "k1", 1000)
    a.down = True
    svc = Service(a, offline=True, poll=False, watch_s=0.05)
    svc.start()                                                          # must not raise
    try:
        assert svc.dataset is None and "ConnectionError" in svc.error
        a.down = False
        assert wait_for(lambda: svc.dataset is not None)
        assert wait_for(lambda: svc.error is None)
    finally:
        svc.stop()


def test_a_database_outage_later_keeps_serving_the_loaded_data(tmp_path):
    a = FlakyArchive(tmp_path / "a.db")
    put_run(a, "k1", 1000)
    svc = Service(a, offline=True, poll=False, watch_s=0.05)
    svc.start()
    try:
        loaded = svc.dataset
        a.down = True
        assert wait_for(lambda: svc.error is not None)
        assert svc.dataset is loaded                                     # still answering from memory
    finally:
        svc.stop()


def test_a_web_service_has_no_watcher_unless_asked(tmp_path):
    a = Archive(tmp_path / "a.db")
    import threading
    before = threading.active_count()
    svc = Service(a, offline=True, poll=False)                           # watch_s = 0: the all-in-one app learns of runs from its own ingestor
    svc.start()
    assert threading.active_count() == before


# ---------- the runs() cache ----------
class Counting(Archive):
    queries = 0

    def _q(self, sql, params=()):
        if "GROUP BY run_key" in sql:
            self.queries += 1
        return super()._q(sql, params)


def test_runs_are_not_cached_by_default(tmp_path):
    a = Counting(tmp_path / "a.db")
    put_run(a, "k1", 1000)
    a.runs("ecmwf_ifs025")
    a.runs("ecmwf_ifs025")
    assert a.queries == 2


def test_runs_cache_serves_repeat_calls_expires_and_is_invalidated_by_local_writes(tmp_path):
    a = Counting(tmp_path / "a.db")
    a.runs_ttl = 0.3
    put_run(a, "k1", 1000)
    first = a.runs("ecmwf_ifs025")
    a.runs("ecmwf_ifs025")
    assert a.queries == 1
    first[0]["run_key"] = "mutated"                                      # callers get copies, so this cannot poison the cache
    assert a.runs("ecmwf_ifs025")[0]["run_key"] == "ecmwf_ifs025-k1"
    put_run(a, "k2", 2000)                                               # this process wrote: the cache is dropped at once
    assert len(a.runs("ecmwf_ifs025")) == 2 and a.queries == 2
    time.sleep(0.35)
    a.runs("ecmwf_ifs025")
    assert a.queries == 3                                                # expired: asks again (another process may have written)


def test_prune_invalidates_the_runs_cache(tmp_path):
    a = Counting(tmp_path / "a.db")
    a.runs_ttl = 60
    put_run(a, "old", 1000)
    put_run(a, "new", 2000)
    assert len(a.runs("ecmwf_ifs025")) == 2
    a.prune(14)
    assert len(a.runs("ecmwf_ifs025")) == 1


def test_only_the_web_role_turns_the_cache_on(tmp_path):
    arch = lambda **env: open_archive(Settings.from_env({"SNOW_ARCHIVE": str(tmp_path / "x.db"), **env}))
    assert arch().runs_ttl == 0 and arch(SNOW_ROLE="ingest").runs_ttl == 0
    assert arch(SNOW_ROLE="web").runs_ttl == 60
