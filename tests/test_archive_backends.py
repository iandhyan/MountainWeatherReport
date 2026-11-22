"""The archive behaves the same on SQLite and Postgres; prune and rollups keep what the app needs.

Postgres runs only when SNOW_TEST_PG_URL is set (a throwaway server; each test gets its own schema):
    SNOW_TEST_PG_URL=postgresql://postgres:@127.0.0.1:5432/postgres python -m pytest tests/test_archive_backends.py
"""
import os
import time
import uuid
from datetime import date

import pytest

from app import rollup
from app.archive import Archive, schema_sql
from app.history import History
from app.resorts import RESORTS
from tests.test_archive import all_points, payload

PG_URL = os.environ.get("SNOW_TEST_PG_URL", "")
DAY = 86400


@pytest.fixture(params=["sqlite", pytest.param("postgres", marks=pytest.mark.skipif(not PG_URL, reason="SNOW_TEST_PG_URL not set"))])
def arch(request, tmp_path):
    if request.param == "sqlite":
        yield Archive(tmp_path / "a.db")
        return
    import psycopg
    from app.archive_pg import PgArchive
    schema = "t_" + uuid.uuid4().hex[:10]
    a = PgArchive(PG_URL, schema=schema)
    yield a
    a.close()
    with psycopg.connect(PG_URL, autocommit=True) as c:
        c.execute(f'DROP SCHEMA "{schema}" CASCADE')


def p(start=date(2026, 11, 16), inches=1.0):
    return payload(start, {date(2026, 11, 20): inches})


# ---------- the shared contract ----------
def test_snapshots_write_once_and_roundtrip(arch):
    assert arch.put_points("m", "k1", 100, {"x": p(inches=1.0), "y": p()}) == 2
    assert arch.put_points("m", "k1", 100, {"x": p(inches=9.0)}) == 0
    assert max(arch.get_run("m", "k1")["x"]["hourly"]["precipitation"]) == 1.0
    assert arch.stored_points("m", "k1") == {"x", "y"}
    assert arch.stored_points("m", "nope") == set()


def test_runs_oldest_first_and_summary(arch):
    arch.put_points("m", "b", 200, {"x": p()})
    arch.put_points("m", "a", 100, {"x": p(), "y": p()})
    runs = arch.runs("m")
    assert [r["run_key"] for r in runs] == ["a", "b"] and [r["points"] for r in runs] == [2, 1]
    assert isinstance(runs[0]["init_utc"], int) and isinstance(runs[0]["fetched_at"], float)
    s = arch.summary()
    assert (s["rows"], s["first_init"], s["last_init"], s["runs"]) == (3, 100, 200, {"m": 2})
    assert s["bytes"] > 0 and s["file_bytes"] > 0 and isinstance(s["bytes"], int)


def test_request_log(arch):
    arch.log("forecast", "x", 200)
    arch.log("error", "y", 429, "z" * 500)
    arch.log("meta", "m")
    u = arch.usage()
    assert (u["forecast"], u["meta"], u["error"], u["total_forecast"]) == (1, 1, 1, 1)
    rec = arch.recent(2)
    assert [r["kind"] for r in rec] == ["meta", "error"] and len(rec[1]["detail"]) == 300 and rec[0]["status"] is None


def test_hrrr_write_once(arch):
    assert arch.hrrr_latest("a") is None and arch.hrrr_summary()["runs"] == 0
    assert arch.hrrr_put("r1", 100, {"a": {"v": 1}, "b": {"v": 2}}) == 2
    assert arch.hrrr_put("r1", 100, {"a": {"v": 99}}) == 0
    arch.hrrr_put("r2", 200, {"a": {"v": 3}})
    rk, init, fetched, pl = arch.hrrr_latest("a")
    assert (rk, init, pl) == ("r2", 200, {"v": 3}) and isinstance(fetched, float)
    assert arch.hrrr_points("r1") == {"a", "b"}
    assert arch.hrrr_summary() == {"runs": 2, "first_init": 100, "last_init": 200}


def test_obs_write_once(arch):
    assert arch.obs_put([("s1", "2026-11-01", "SNWD", 10), ("s1", "2026-11-02", "SNWD", 12), ("s1", "2026-11-02", "WTEQ", 3.5)]) == 3
    assert arch.obs_put([("s1", "2026-11-02", "SNWD", 999)]) == 0
    assert arch.obs_dates("s1") == {"2026-11-01", "2026-11-02"}
    assert arch.obs_series("s1", "2026-11-02") == {"2026-11-02": {"SNWD": 12.0, "WTEQ": 3.5}}
    assert arch.obs_summary() == {"rows": 3, "stations": 1, "first": "2026-11-01", "last": "2026-11-02"}


def test_kv(arch):
    assert arch.kv_get("a") is None
    arch.kv_set("a", {"n": 1})
    arch.kv_set("a", {"n": 2})
    assert arch.kv_get("a") == {"n": 2}
    arch.kv_put_once("b", 1)
    arch.kv_put_once("b", 2)
    assert arch.kv_get("b") == 1


def test_failed_transaction_rolls_back(arch):
    with pytest.raises(ValueError):
        with arch._tx() as run:
            run("INSERT INTO kv (key, value, ts) VALUES (?,?,?)", ("k", "1", 1.0))
            raise ValueError("boom")
    assert arch.kv_get("k") is None


# ---------- rollups ----------
def row(day, pid="winter-park", span="full", t=1.0, p50=5.0):
    return {"day": day, "point_id": pid, "span": span, "state_t": t, "init_utc": 10, "horizon": 14, "n_members": 100,
            "p10": 1.0, "p50": p50, "p90": 9.0, "mean": 5.5, "p_total_ge": None}


def test_rollup_upsert_series_and_state_times(arch):
    arch.rollup_put([row("2026-11-01"), row("2026-11-02", t=2.0), row("2026-11-02", span="d5", t=2.0)])
    arch.rollup_put([row("2026-11-02", t=3.0, p50=7.0)])                    # a later state replaces the day
    ser = arch.rollup_series("winter-park", "full")
    assert [r["day"] for r in ser] == ["2026-11-01", "2026-11-02"] and ser[1]["p50"] == 7.0 and ser[1]["p_total_ge"] is None
    assert len(arch.rollup_series("winter-park", "d5")) == 1
    assert [r["day"] for r in arch.rollup_series("winter-park", "full", since="2026-11-02")] == ["2026-11-02"]
    assert arch.rollup_state_times() == {"2026-11-01": 1.0, "2026-11-02": 3.0}


# ---------- prune ----------
def seed_runs(a, now, ages_days, models=("m1", "m2")):
    for mdl in models:
        for n, age in enumerate(ages_days):
            a.put_points(mdl, f"{mdl}-{n}", int(now - age * DAY), {"x": p()})


def test_prune_drops_old_runs_keeps_recent(arch):
    now = time.time()
    seed_runs(arch, now, [20, 10, 1])
    arch.hrrr_put("h-old", int(now - 30 * DAY), {"a": {"v": 1}})
    arch.hrrr_put("h-new", int(now - 1 * DAY), {"a": {"v": 2}})
    out = arch.prune(14, now=now)
    assert out["snapshots"] == 2 and out["hrrr"] == 1
    assert [len(arch.runs(m)) for m in ("m1", "m2")] == [2, 2]
    assert arch.hrrr_points("h-old") == set() and arch.hrrr_points("h-new") == {"a"}


def test_prune_keeps_the_newest_run_even_if_everything_is_old(arch):
    now = time.time()
    seed_runs(arch, now, [90, 60, 40], models=("m1",))
    arch.hrrr_put("h1", int(now - 80 * DAY), {"a": {"v": 1}})
    arch.hrrr_put("h2", int(now - 50 * DAY), {"a": {"v": 2}})
    arch.prune(14, now=now)
    assert [r["run_key"] for r in arch.runs("m1")] == ["m1-2"]          # the ingest job was down: still serve the newest
    assert arch.hrrr_latest("a")[0] == "h2"


def test_prune_retention_zero_keeps_everything_but_trims_the_log(arch):
    now = time.time()
    seed_runs(arch, now, [400, 200, 1], models=("m1",))
    arch.log("forecast", "x")
    with arch._tx() as run:
        run("UPDATE request_log SET ts=?", (now - 8 * DAY,))
    arch.log("forecast", "fresh")
    out = arch.prune(0, 0, now=now)
    assert out["snapshots"] == 0 and len(arch.runs("m1")) == 3 and out["request_log"] == 1
    assert [r["label"] for r in arch.recent(5)] == ["fresh"]


def test_prune_rollups_by_age(arch):
    now = time.time()
    arch.rollup_put([row("2000-01-01"), row("2999-01-01")])
    assert arch.prune(0, rollup_days=90, now=now)["rollup"] == 1
    assert [r["day"] for r in arch.rollup_series("winter-park")] == ["2999-01-01"]


# ---------- rollup.compute on real-shaped payloads ----------
def seed_states(a, n=3):
    """n forecast states a few hours apart on two different local days; storms grow with n."""
    base = 1_700_000_000
    for i in range(n):
        for mid in ("ecmwf_ifs025", "gfs_seamless"):
            a.put_points(mid, f"{mid}-k{i}", base + i * 21600, all_points(date(2026, 11, 16), {date(2026, 11, 20): 0.5 + i}))
    with a._tx() as run:                                              # distinct fetch times: states 0-1 one day, state 2 the next
        for i, hours in enumerate([3, 6, 30]):
            run("UPDATE snapshots SET fetched_at=? WHERE run_key LIKE ?", (base + hours * 3600, f"%-k{i}"))


def test_rollup_compute_one_row_per_day_resort_span_and_is_idempotent(arch):
    seed_states(arch)
    h = History(arch)
    assert len(h.states()) == 3
    n = rollup.compute(h)
    days = sorted(arch.rollup_state_times())
    assert len(days) == 2                                              # two local days, the last state of each
    assert n == len(days) * len(RESORTS) * 2
    pid = RESORTS[0]["id"]
    full = arch.rollup_series(pid, "full")
    assert len(full) == 2 and all(r["n_members"] > 0 and r["p10"] <= r["p50"] <= r["p90"] for r in full)
    assert full[1]["p50"] > full[0]["p50"]                             # day 1 summarised state 1 (1.5 in), day 2 state 2 (2.5 in)
    assert rollup.compute(h) == 0                                      # nothing new: nothing recomputed


def test_rollup_recomputes_a_day_when_a_newer_state_lands(arch):
    seed_states(arch, n=2)
    h = History(arch)
    rollup.compute(h)
    before = arch.rollup_series(RESORTS[0]["id"], "full")[-1]
    for mid in ("ecmwf_ifs025", "gfs_seamless"):
        arch.put_points(mid, f"{mid}-late", 1_700_000_000 + 4 * 21600, all_points(date(2026, 11, 16), {date(2026, 11, 20): 6.0}))
    with arch._tx() as run:
        run("UPDATE snapshots SET fetched_at=? WHERE run_key LIKE ?", (1_700_000_000 + 7 * 3600, "%-late"))
    assert rollup.compute(History(arch)) > 0
    after = arch.rollup_series(RESORTS[0]["id"], "full")[-1]
    assert after["day"] == before["day"] and after["p50"] > before["p50"] and after["state_t"] > before["state_t"]


def test_post_ingest_rolls_up_before_pruning(arch):
    seed_states(arch)                                                  # these runs are decades old relative to "now": all prunable
    out = rollup.post_ingest(arch, History(arch), retention_days=14)
    assert out["rolled"] > 0 and out["pruned"]["snapshots"] > 0
    assert len(arch.rollup_series(RESORTS[0]["id"], "full")) == 2      # the history survived the prune
    assert len(arch.runs("ecmwf_ifs025")) == 1                          # newest run per model kept


def test_schema_sql_is_dialect_specific():
    assert "AUTOINCREMENT" in schema_sql("sqlite") and "BYTEA" not in schema_sql("sqlite")
    assert "GENERATED ALWAYS AS IDENTITY" in schema_sql("postgres") and "BYTEA" in schema_sql("postgres")


# ---------- station forecast snapshots (model performance) ----------
def fcst(model="m", station="1:CO:SNTL", day="2026-11-20", lead=5, lead_h=120.0, mean=0.5, init=1):
    return {"model": model, "station": station, "target_day": day, "lead_d": lead, "init_utc": init, "lead_h": lead_h, "n_members": 10,
            "mean": mean, "p10": 0.0, "p50": mean, "p90": 1.0, "p_ge10": 0.9, "p_ge25": 0.7, "p_ge50": 0.4}


def test_fcst_snapshots_keep_the_run_closest_to_the_nominal_lead(arch):
    assert arch.fcst_put([fcst(lead_h=128.0, mean=1.0, init=10)]) == 1
    arch.fcst_put([fcst(lead_h=121.0, mean=2.0, init=20)])                        # closer to 120 h: replaces
    arch.fcst_put([fcst(lead_h=131.0, mean=3.0, init=30)])                        # farther: ignored
    arch.fcst_put([fcst(lead_h=121.0, mean=4.0, init=40)])                        # a tie with the stored one: kept as is
    rows = arch.fcst_since("2026-11-01")
    assert len(rows) == 1 and (rows[0]["mean"], rows[0]["init_utc"], rows[0]["lead_h"]) == (2.0, 20, 121.0)
    assert isinstance(rows[0]["lead_d"], int) and isinstance(rows[0]["n_members"], int)


def test_fcst_snapshots_are_keyed_by_model_station_day_and_lead(arch):
    arch.fcst_put([fcst(), fcst(lead=1, lead_h=24.0), fcst(model="n"), fcst(station="2:CO:SNTL"), fcst(day="2026-11-21", lead_h=144.0)])
    assert len(arch.fcst_since("2026-11-01")) == 5
    assert [r["target_day"] for r in arch.fcst_since("2026-11-21")] == ["2026-11-21"]


def test_fcst_prune_drops_old_days_only_and_zero_keeps_everything(arch):
    arch.fcst_put([fcst(day="2026-01-01"), fcst(day="2026-11-19")])
    now = time.mktime((2026, 11, 20, 12, 0, 0, 0, 0, 0))
    assert arch.fcst_prune(0, now) == 0 and len(arch.fcst_since("2000-01-01")) == 2
    assert arch.fcst_prune(30, now) == 1
    assert [r["target_day"] for r in arch.fcst_since("2000-01-01")] == ["2026-11-19"]


def test_prune_points_drops_only_the_prefixed_points_of_old_runs_and_never_a_models_newest_run(arch):
    now = 10 * DAY
    for key, init in (("old", 1 * DAY), ("mid", 7 * DAY), ("new", 9 * DAY + 3600)):
        arch.put_points("m", key, init, {"st-1-co": p(), "alta": p(), "stx": p()})
    arch.put_points("n", "only", 1 * DAY, {"st-2-co": p()})                       # the only run of its model, however old
    assert arch.prune_points("st-", 0, now) == 0                                  # 0 keeps everything
    assert arch.prune_points("st-", 2, now) == 2                                  # st-1-co of "old" and "mid"
    assert arch.stored_points("m", "old") == {"alta", "stx"} and arch.stored_points("m", "mid") == {"alta", "stx"}
    assert arch.stored_points("m", "new") == {"st-1-co", "alta", "stx"}           # newer than the cut
    assert arch.stored_points("n", "only") == {"st-2-co"}                         # a model's newest run is never pruned
    assert [r["points"] for r in arch.runs("m")] == [2, 2, 3]


# ---------- derived rows (app/derive.py): the same on both backends ----------
def test_derived_rows_write_once_read_back_and_prune(arch):
    from app import derive
    from app.resorts import LOC_BY_ID
    rows = {"vail": derive.pack(derive.derive_point(p(), LOC_BY_ID["vail"]))}
    assert arch.put_derived("m", "old", 100, rows) == 1 and arch.put_derived("m", "old", 100, rows) == 0
    arch.put_derived("m", "new", 200, rows)
    assert arch.derived_points("m", "old") == {"vail"} and arch.derived_have("m") == {"old": 1, "new": 1}
    snow, extra = arch.get_derived("m", "new", ["vail", "nowhere"])["vail"]
    back = derive.unpack(snow, extra)
    assert back.n_members == 4 and set(back.snow) == {"base", "mid", "top"} and "half.mid" in back.extra
    assert arch.get_derived("m", "new", ["vail"], extra=False)["vail"][1] is None
    out = arch.prune(retention_days=1, now=100 + 10 * DAY)
    assert out["run_daily"] == 1 and arch.derived_have("m") == {"new": 1}
