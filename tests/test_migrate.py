"""python -m app.migrate: the right rows, copied verbatim, safe to repeat, verified, and the source is never touched."""
import os
import sqlite3
import time
from datetime import date

import pytest

from app import migrate as M
from app import db_schema as D
from app.archive import Archive
from tests.test_archive import payload
from tests.test_archive_backends import row, seed_states
from tests.test_db_schema import db, needs_pg  # noqa: F401  (fixture)

DAY = 86400
NOW = 1_800_000_000.0


def light(inches=1.0):
    return payload(date(2026, 11, 16), {date(2026, 11, 20): inches}, members=2, hours=48)


def build_source(path, now=NOW):
    """Two models x runs 20, 10 and 1 days old; HRRR runs 30 and 1 days old; obs, kv, one rollup row."""
    NOW = now
    a = Archive(path)
    for mdl in ("m1", "m2"):
        for tag, age in (("old", 20), ("mid", 10), ("new", 1)):
            a.put_points(mdl, f"{mdl}-{tag}", int(NOW - age * DAY), {"x": light(), "y": light(2.0)})
    a.hrrr_put("h-old", int(NOW - 30 * DAY), {"x": {"v": 1}})
    a.hrrr_put("h-new", int(NOW - 1 * DAY), {"x": {"v": 2}, "y": {"v": 3}})
    a.obs_put([("s1", f"2026-11-{d:02d}", "SNWD", d) for d in range(1, 10)])
    a.kv_set("snotel_assign", {"winter-park": "x"})
    a.kv_set("deterministic_check", {"ratio": 1.1})
    a.rollup_put([row("2026-11-01")])
    with a._tx() as run:                                              # distinct, recognisable fetch times
        run("UPDATE snapshots SET fetched_at = init_utc + 123.456")
    return a


@pytest.fixture
def src_path(tmp_path):
    build_source(tmp_path / "src.db")
    return tmp_path / "src.db"


def runs_of(a, model):
    return [r["run_key"] for r in a.runs(model)]


# ---------- what is copied ----------
def test_dry_run_counts_and_writes_nothing(src_path, tmp_path):
    dst = Archive(tmp_path / "dst.db")
    rep = M.migrate(Archive(src_path, readonly=True), dst, days=14, now=NOW, dry_run=True, progress=lambda m: None)
    assert rep["dry_run"] and rep["copied"] == {}
    assert rep["plan"]["snapshots"]["rows"] == 8 and rep["plan"]["snapshots"]["bytes"] > 0         # mid + new for 2 models x 2 points
    assert rep["plan"]["hrrr"]["rows"] == 2 and rep["plan"]["obs"]["rows"] == 9 and rep["plan"]["kv"]["rows"] == 2
    assert dst.summary()["rows"] == 0 and dst.obs_summary()["rows"] == 0


def test_recent_runs_are_copied_and_old_ones_left_behind(src_path, tmp_path):
    dst = Archive(tmp_path / "dst.db")
    rep = M.migrate(Archive(src_path, readonly=True), dst, days=14, now=NOW, rollups=False, progress=lambda m: None)
    assert [runs_of(dst, m) for m in ("m1", "m2")] == [["m1-mid", "m1-new"], ["m2-mid", "m2-new"]]
    assert dst.hrrr_points("h-old") == set() and dst.hrrr_points("h-new") == {"x", "y"}
    assert rep["copied"]["snapshots"] == 8 and rep["problems"] == []


def test_the_newest_run_of_a_model_is_copied_however_old(tmp_path):
    a = Archive(tmp_path / "s.db")
    a.put_points("m", "ancient", int(NOW - 400 * DAY), {"x": light()})
    a.put_points("m", "old", int(NOW - 90 * DAY), {"x": light()})
    a.hrrr_put("h", int(NOW - 300 * DAY), {"x": {"v": 1}})
    dst = Archive(tmp_path / "d.db")
    M.migrate(Archive(tmp_path / "s.db", readonly=True), dst, days=14, now=NOW, rollups=False, progress=lambda m: None)
    assert runs_of(dst, "m") == ["old"] and dst.hrrr_points("h") == {"x"}             # the dataset the site serves is never empty


def test_days_zero_copies_everything(src_path, tmp_path):
    dst = Archive(tmp_path / "dst.db")
    M.migrate(Archive(src_path, readonly=True), dst, days=0, now=NOW, rollups=False, progress=lambda m: None)
    assert runs_of(dst, "m1") == ["m1-old", "m1-mid", "m1-new"] and dst.hrrr_points("h-old") == {"x"}


def test_everything_small_is_copied_whole_including_across_batch_boundaries(tmp_path):
    a = Archive(tmp_path / "s.db")
    a.obs_put([("s", f"d{n:04d}", "e", n) for n in range(M.BATCH * 2 + 57)])
    dst = Archive(tmp_path / "d.db")
    rep = M.migrate(Archive(tmp_path / "s.db", readonly=True), dst, days=14, now=NOW, rollups=False, progress=lambda m: None)
    assert rep["copied"]["obs"] == M.BATCH * 2 + 57 and dst.obs_summary()["rows"] == M.BATCH * 2 + 57
    assert dst.obs_series("s")["d0456"]["e"] == 456


def test_rows_are_copied_verbatim_so_history_lines_up(src_path, tmp_path):
    src, dst = Archive(src_path, readonly=True), Archive(tmp_path / "dst.db")
    M.migrate(src, dst, days=14, now=NOW, rollups=False, progress=lambda m: None)
    q = "SELECT model, run_key, point_id, init_utc, fetched_at, elevation, grid_lat, grid_lon, payload FROM snapshots WHERE run_key LIKE '%-new' ORDER BY 1,2,3"
    assert [tuple(r) for r in dst._q(q)] == [tuple(r) for r in src._q(q)]                      # including fetched_at and the exact compressed bytes
    assert dst.runs("m1")[1]["fetched_at"] == pytest.approx(NOW - DAY + 123.456)
    assert dst.kv_get("snotel_assign") == {"winter-park": "x"} and dst.obs_dates("s1") == {f"2026-11-{d:02d}" for d in range(1, 10)}
    assert dst.rollup_series("winter-park")[0]["p50"] == 5.0


# ---------- repeating and resuming ----------
def test_a_second_migration_changes_nothing(src_path, tmp_path):
    src, dst = Archive(src_path, readonly=True), Archive(tmp_path / "dst.db")
    M.migrate(src, dst, days=14, now=NOW, rollups=False, progress=lambda m: None)
    rep = M.migrate(src, dst, days=14, now=NOW, rollups=False, progress=lambda m: None)
    assert set(rep["copied"].values()) == {0} and rep["problems"] == []
    assert dst.summary()["rows"] == 8


def test_existing_destination_rows_are_never_overwritten(src_path, tmp_path):
    src, dst = Archive(src_path, readonly=True), Archive(tmp_path / "dst.db")
    dst.kv_set("snotel_assign", {"mine": 1})                                       # the live site already wrote its own value
    dst.obs_put([("s1", "2026-11-01", "SNWD", 999)])
    M.migrate(src, dst, days=14, now=NOW, rollups=False, progress=lambda m: None)
    assert dst.kv_get("snotel_assign") == {"mine": 1} and dst.obs_series("s1")["2026-11-01"]["SNWD"] == 999.0


def test_a_half_finished_copy_is_completed(src_path, tmp_path):
    src, dst = Archive(src_path, readonly=True), Archive(tmp_path / "dst.db")
    dst.put_points("m1", "m1-mid", int(NOW - 10 * DAY), {"x": light()})            # only one of the two points made it
    rep = M.migrate(src, dst, days=14, now=NOW, rollups=False, progress=lambda m: None)
    assert dst.stored_points("m1", "m1-mid") == {"x", "y"} and rep["problems"] == []


# ---------- verification ----------
def test_verify_finds_missing_points_missing_runs_and_changed_payloads(src_path, tmp_path):
    src, dst = Archive(src_path, readonly=True), Archive(tmp_path / "dst.db")
    M.migrate(src, dst, days=14, now=NOW, rollups=False, progress=lambda m: None)
    cutoff = int(NOW - 14 * DAY)
    assert M.verify(src, dst, cutoff) == []
    with dst._tx() as run:
        run("DELETE FROM snapshots WHERE run_key='m1-new' AND point_id='y'")
        run("DELETE FROM snapshots WHERE run_key='m2-mid'")
        run("DELETE FROM hrrr WHERE point_id='y'")
    probs = M.verify(src, dst, cutoff)
    assert any("m1 run m1-new: 1 of 2" in p for p in probs) and any("m2 run m2-mid: missing" in p for p in probs)
    assert any("hrrr run h-new: 1 of 2" in p for p in probs)


def test_verify_catches_a_payload_that_differs_even_when_counts_match(src_path, tmp_path):
    import random
    import zlib
    src, dst = Archive(src_path, readonly=True), Archive(tmp_path / "dst.db")
    M.migrate(src, dst, days=14, now=NOW, rollups=False, progress=lambda m: None)
    with dst._tx() as run:
        run("UPDATE snapshots SET payload=?", (zlib.compress(b'{"hourly": {}}'),))
    probs = M.verify(src, dst, int(NOW - 14 * DAY), spot=50, rng=random.Random(1))
    assert probs and all("payload differs" in p for p in probs)


# ---------- rollups: history outlives the runs that are not copied ----------
def test_old_runs_become_rollups_in_the_destination(tmp_path):
    from app.resorts import RESORTS
    a = Archive(tmp_path / "s.db")
    seed_states(a)                                                                   # three states on two local days, decades ago
    dst = Archive(tmp_path / "d.db")
    rep = M.migrate(Archive(tmp_path / "s.db", readonly=True), dst, days=14, rollups=True, progress=lambda m: None)
    assert len(dst.runs("ecmwf_ifs025")) == 1                                        # only the newest full run came over...
    days = sorted(dst.rollup_state_times())
    assert len(days) == 2 and rep["rollups"] == 2 * len(RESORTS) * 2                 # ...but both days are summarised
    assert rep["problems"] == []


def test_rollups_already_in_the_source_are_carried_and_not_recomputed(src_path, tmp_path):
    dst = Archive(tmp_path / "dst.db")
    rep = M.migrate(Archive(src_path, readonly=True), dst, days=14, now=NOW, rollups=True, progress=lambda m: None)
    assert [r["day"] for r in dst.rollup_series("winter-park")] == ["2026-11-01"] and rep["rollups"] == 0


# ---------- the source is only read ----------
def test_the_source_file_is_never_modified(src_path, tmp_path):
    before = (src_path.stat().st_size, src_path.stat().st_mtime_ns, src_path.read_bytes())
    M.migrate(Archive(src_path, readonly=True), Archive(tmp_path / "dst.db"), days=14, now=NOW, progress=lambda m: None)
    assert (src_path.stat().st_size, src_path.stat().st_mtime_ns, src_path.read_bytes()) == before


def test_an_old_source_without_newer_tables_is_still_readable(tmp_path):
    p = tmp_path / "old.db"
    c = sqlite3.connect(p)
    c.executescript("""CREATE TABLE snapshots (model TEXT NOT NULL, run_key TEXT NOT NULL, point_id TEXT NOT NULL, init_utc INTEGER NOT NULL,
        fetched_at REAL NOT NULL, elevation REAL, grid_lat REAL, grid_lon REAL, payload BLOB NOT NULL, PRIMARY KEY (model, run_key, point_id));
        CREATE TABLE hrrr (run_key TEXT NOT NULL, point_id TEXT NOT NULL, init_utc INTEGER NOT NULL, fetched_at REAL NOT NULL, payload BLOB NOT NULL,
        PRIMARY KEY (run_key, point_id));""")
    c.commit()
    c.close()
    dst = Archive(tmp_path / "d.db")
    rep = M.migrate(Archive(p, readonly=True), dst, days=14, now=NOW, rollups=False, progress=lambda m: None)
    assert rep["plan"]["obs"]["rows"] == 0 and rep["plan"]["rollup_daily"]["rows"] == 0 and rep["problems"] == []
    names = {r[0] for r in sqlite3.connect(p).execute("SELECT name FROM sqlite_master WHERE type='table'")}
    assert names == {"snapshots", "hrrr"}                                            # reading it added no table (rollup_daily, kv...)


def test_readonly_archive_cannot_write_and_a_missing_file_is_an_error(src_path, tmp_path):
    a = Archive(src_path, readonly=True)
    with pytest.raises(sqlite3.OperationalError):
        a.kv_set("x", 1)
    with pytest.raises(FileNotFoundError):
        Archive(tmp_path / "nope.db", readonly=True)
    assert not (tmp_path / "nope.db").exists()


def test_the_free_tier_warning(tmp_path, monkeypatch):
    a = Archive(tmp_path / "s.db")
    a.put_points("m", "k", int(NOW), {"x": light()})
    msgs = []
    monkeypatch.setattr(M, "FREE_TIER_DB_MB", 0.00001)
    M.migrate(Archive(tmp_path / "s.db", readonly=True), Archive(tmp_path / "d.db"), days=14, now=NOW, dry_run=True, progress=msgs.append)
    assert any("WARNING" in m for m in msgs)


# ---------- the command line ----------
def test_cli_exit_codes_for_bad_input(tmp_path, capsys, monkeypatch):
    import psycopg

    def refused(*a, **k):                                                    # what a wrong host or port does, without waiting on the OS timeout
        raise psycopg.OperationalError("connection refused")
    monkeypatch.setattr(psycopg, "connect", refused)
    assert M.main(["--from", str(tmp_path / "missing.db"), "--to", "postgresql://x@127.0.0.1:1/x"]) == 2
    assert "cannot open the source" in capsys.readouterr().err
    build_source(tmp_path / "s.db")
    assert M.main(["--from", str(tmp_path / "s.db"), "--to", ""]) == 2 and "no destination" in capsys.readouterr().err
    assert M.main(["--from", str(tmp_path / "s.db"), "--to", "postgresql://u:p@127.0.0.1:1/x"]) == 2
    assert "cannot use the destination" in capsys.readouterr().err
    with pytest.raises(SystemExit):
        M.main(["--from", "x", "--days", "-3"])


@needs_pg
def test_cli_end_to_end_into_postgres_with_the_least_privileged_role(db, tmp_path, capsys):
    """The real thing: schema applied by an admin, migration run as snow_ingest, the web role reads it, a repeat copies nothing."""
    from app.archive_pg import PgArchive
    url, _ = db
    urls = D.apply(url, set_passwords=True)
    t0 = time.time()
    build_source(tmp_path / "src.db", now=t0)                                         # the CLI uses the real clock
    # a destination that never had the schema applied is refused with a pointer to the fix
    assert M.main(["--from", str(tmp_path / "src.db"), "--to", url, "--schema", "nosuch"]) == 2
    assert "apply the schema first" in capsys.readouterr().err
    args = ["--from", str(tmp_path / "src.db"), "--to", urls[D.INGEST_ROLE], "--schema", "snow", "--days", "14"]
    assert M.main(args + ["--dry-run"]) == 0 and "nothing written" in capsys.readouterr().out
    assert M.main(args) == 0
    out = capsys.readouterr().out
    assert "snapshots 8" in out and "verified" in out
    web = PgArchive(urls[D.WEB_ROLE], create_schema=False, schema="snow")
    try:
        assert [r["run_key"] for r in web.runs("m1")] == ["m1-mid", "m1-new"]
        assert web.runs("m1")[1]["fetched_at"] == pytest.approx(t0 - DAY + 123.456, abs=1)
        assert web.kv_get("deterministic_check") == {"ratio": 1.1} and web.obs_summary()["rows"] == 9
        assert web.rollup_series("winter-park")[0]["day"] == "2026-11-01"
    finally:
        web.close()
    assert M.main(args) == 0 and "snapshots 0" in capsys.readouterr().out            # repeat: nothing new


def test_spot_checks_read_one_point_each_never_a_whole_run(src_path, tmp_path):
    """Each spot check used to read a whole run back (about 2 MB of Supabase egress); it needs one point."""
    import random
    src, dst = Archive(src_path, readonly=True), Archive(tmp_path / "dst.db")
    M.migrate(src, dst, days=14, now=NOW, rollups=False, progress=lambda m: None, spot=0)
    asked = []
    real = dst.get_run_lazy
    dst.get_run_lazy = lambda m, rk, ids=None: (asked.append(ids), real(m, rk, ids))[1]
    dst.get_run = lambda *a: (_ for _ in ()).throw(AssertionError("read a whole run"))
    assert M.verify(src, dst, int(NOW - 14 * DAY), spot=2, rng=random.Random(1)) == []
    assert len(asked) == 2 and all(ids is not None and len(ids) == 1 for ids in asked)
    assert M.verify(src, dst, int(NOW - 14 * DAY), spot=0) == [] and len(asked) == 2
