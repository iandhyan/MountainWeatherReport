"""Reading less from Supabase: runs are read once and shared, kept on disk across restarts, files are downloaded once and
served from the machine, the status poll makes no query, and a read budget pauses big reads."""
import re
from datetime import date
from pathlib import Path

import pytest

from app.archive import Archive, PayloadCache, RunMemo
from app.blobstore import CachedStore, LocalStore
from app.egress import EgressMeter, EgressPaused
from app.history import History
from app.radar import RadarService
from app.resorts import LOCS, RESORTS
from tests.test_archive import payload

ROOT = Path(__file__).resolve().parent.parent
CORE = ("ecmwf_ifs025", "gfs_seamless")
RIDS = [r["id"] for r in RESORTS]
DAY0, STORM = date(2026, 11, 16), date(2026, 11, 20)


class Counting(Archive):
    """Counts the queries that fetch payloads (the reads that would cross the network on Postgres)."""
    fetches = 0
    big_reads = 0

    def _q(self, sql, params=()):
        if "payload" in sql and sql.startswith("SELECT point_id, payload"):
            type(self).fetches += 1
        return super()._q(sql, params)

    def _before_big_read(self):
        type(self).big_reads += 1


def fill(a, runs=3):
    for n in range(runs):
        for mid in CORE:
            a.put_points(mid, f"{mid}-k{n}", 1000 + n * 21600,
                         {loc["id"]: payload(DAY0, {STORM: 0.5 + n + 0.1 * i}) for i, loc in enumerate(LOCS)})
    with a._lock:
        for n in range(runs):
            a._db.execute("UPDATE snapshots SET fetched_at=? WHERE run_key LIKE ?", (1_000_000 + n * 3600, f"%-k{n}"))
        a._db.commit()


@pytest.fixture
def arch(tmp_path):
    Counting.fetches = Counting.big_reads = 0
    a = Counting(tmp_path / "a.db")
    fill(a)
    Counting.fetches = Counting.big_reads = 0
    return a


# ---------- the run memo ----------
def test_a_run_read_twice_is_fetched_once(arch):
    first = arch.get_run_lazy(CORE[0], f"{CORE[0]}-k0", RIDS)
    again = arch.get_run_lazy(CORE[0], f"{CORE[0]}-k0", RIDS[:3])
    assert Counting.fetches == 1 and set(again) == set(RIDS[:3]) and first[RIDS[0]] == again[RIDS[0]]


def test_only_the_missing_points_are_fetched_when_more_are_asked_for(arch):
    arch.get_run_lazy(CORE[0], f"{CORE[0]}-k0", RIDS[:2])
    arch.get_run_lazy(CORE[0], f"{CORE[0]}-k0", RIDS[:5])
    assert Counting.fetches == 2
    arch.get_run_lazy(CORE[0], f"{CORE[0]}-k0", RIDS[:5])
    assert Counting.fetches == 2


def test_a_point_the_database_lacks_is_not_asked_for_again_at_once_but_is_later(arch):
    arch.ABSENT_S = 0.2
    arch.get_run_lazy(CORE[0], f"{CORE[0]}-k0", ["no-such-point"])
    arch.get_run_lazy(CORE[0], f"{CORE[0]}-k0", ["no-such-point"])
    assert Counting.fetches == 1
    import time
    time.sleep(0.25)
    arch.get_run_lazy(CORE[0], f"{CORE[0]}-k0", ["no-such-point"])
    assert Counting.fetches == 2


def test_history_states_that_share_runs_read_each_run_once(arch):
    h = History(arch)
    for n in range(3):
        h.dataset_for({m: f"{m}-k{n}" for m in CORE}, only=[RIDS[n]])
    assert Counting.fetches == 3 * len(CORE)                      # 3 runs x 2 models, not 3 states x 2 models x one read per resort
    for n in range(3):
        h.dataset_for({m: f"{m}-k{n}" for m in CORE}, only=[RIDS[7]], memoize=False)
    assert Counting.fetches == 3 * len(CORE)                      # a different resort: still no new read


def test_the_memo_is_bounded_by_bytes_and_drops_the_least_recently_used():
    m = RunMemo(250)
    m.add("a", "1", {"p": b"x" * 100}, [], 0.0)
    m.add("a", "2", {"p": b"x" * 100}, [], 0.0)
    m.peek("a", "1")                                              # 1 is now the most recent
    m.add("a", "3", {"p": b"x" * 100}, [], 0.0)
    assert m.size <= 250 and m.peek("a", "2") == ({}, {}) and m.peek("a", "1")[0] and m.peek("a", "3")[0]


def test_reads_of_everything_in_a_run_are_never_cached(arch):
    arch.get_run_lazy(CORE[0], f"{CORE[0]}-k0")
    arch.get_run_lazy(CORE[0], f"{CORE[0]}-k0")
    assert Counting.fetches == 2


# ---------- the disk cache ----------
def test_a_restarted_process_reads_from_the_disk_cache_not_the_database(tmp_path):
    cache = tmp_path / "vol" / "payloads.db"
    a = Counting(tmp_path / "a.db")
    fill(a)
    Counting.fetches = Counting.big_reads = 0
    a.payload_cache = PayloadCache(cache)
    want = a.get_run_lazy(CORE[0], f"{CORE[0]}-k1", RIDS)
    assert Counting.big_reads == 1 and a.payload_cache.size > 0
    b = Counting(tmp_path / "a.db")                               # a new process: empty memo, the same volume
    b.payload_cache = PayloadCache(cache)
    Counting.fetches = Counting.big_reads = 0
    got = b.get_run_lazy(CORE[0], f"{CORE[0]}-k1", RIDS)
    assert Counting.fetches == 0 and Counting.big_reads == 0
    assert {k: got[k] for k in got} == {k: want[k] for k in want}


def test_only_points_the_disk_does_not_hold_go_to_the_database(tmp_path):
    a = Counting(tmp_path / "a.db")
    fill(a)
    a.payload_cache = PayloadCache(tmp_path / "p.db")
    a.get_run_lazy(CORE[0], f"{CORE[0]}-k0", RIDS[:4])
    a.__dict__.pop("_run_memo", None)
    Counting.fetches = 0
    a.get_run_lazy(CORE[0], f"{CORE[0]}-k0", RIDS[:6])
    assert Counting.fetches == 1                                  # one query, for the two points the disk lacked


def test_the_disk_cache_drops_the_oldest_entries_when_over_its_cap(tmp_path):
    pc = PayloadCache(tmp_path / "p.db", max_mb=0.0005)           # 500 bytes
    for n in range(5):
        pc.put("m", f"r{n}", {"p": b"x" * 200})
    assert pc.size <= 500
    assert pc.get("m", "r4", ["p"]) and not pc.get("m", "r0", ["p"])


def test_the_dataset_path_asks_for_resort_points_only():
    src = (ROOT / "app" / "service.py").read_text(encoding="utf-8")
    assert "load_rows(self.archive, {m[\"id\"]: r[\"run_key\"]}, self._dataset_ids" in src      # derived rows of the dataset points, never the gauge points


# ---------- the read budget ----------
def test_the_meter_pauses_big_reads_when_the_month_is_spent(tmp_path):
    t = [1_800_000_000.0]
    m = EgressMeter(clock=lambda: t[0])
    m.configure(tmp_path / "e.json", budget_mb=10, day_fraction=1.0)
    m.add("db", 6_000_000)
    m.check()
    m.add("storage", 5_000_000)
    with pytest.raises(EgressPaused):
        m.check()
    t[0] += 40 * 86400                                            # a new month
    m.check()
    assert m.snapshot()["month_mb"] == 0


def test_a_single_day_cannot_use_the_whole_month(tmp_path):
    t = [1_800_000_000.0]
    m = EgressMeter(clock=lambda: t[0])
    m.configure(None, budget_mb=100, day_fraction=0.05)           # 5 MB a day
    m.add("db", 5_100_000)
    assert "daily" in m.paused()
    t[0] += 86400
    assert m.paused() is None


def test_the_counter_survives_a_restart(tmp_path):
    p = tmp_path / "e.json"
    m = EgressMeter()
    m.configure(p, budget_mb=100)
    m.add("db", 3_000_000)
    m.flush()
    again = EgressMeter()
    again.configure(p, budget_mb=100)
    assert again.snapshot()["month_mb"] == 3.0


def test_no_budget_means_no_limit():
    m = EgressMeter()
    m.add("db", 10 ** 12)
    assert m.paused() is None


# ---------- files: downloaded once, served from the machine ----------
class Remote(LocalStore):
    """A remote bucket: counts downloads."""
    gets = 0

    def get(self, name):
        type(self).gets += 1
        return super().get(name)


FRAME = "hrrr_20261122T12_f003_abcdef.png"
CYCLE = "gefs_2026112212.npz"


@pytest.fixture
def cached(tmp_path):
    Remote.gets = 0
    remote = Remote(tmp_path / "bucket")
    for name in (FRAME, CYCLE, "manifest.json"):
        remote.put(name, b"x" * 50)
    return CachedStore(remote, tmp_path / "vol"), remote


def test_an_immutable_object_is_downloaded_once(cached):
    store, _ = cached
    assert store.get(FRAME) == b"x" * 50 and store.get(FRAME) == b"x" * 50 and store.file_path(FRAME).is_file()
    assert Remote.gets == 1
    assert store.get(CYCLE) and store.get(CYCLE) and Remote.gets == 2


def test_a_pointer_file_always_goes_to_the_remote(cached):
    store, _ = cached
    store.get("manifest.json")
    store.get("manifest.json")
    assert Remote.gets == 2 and store.file_path("manifest.json") is None


def test_a_missing_object_is_none_and_names_are_checked(cached):
    store, _ = cached
    assert store.file_path("gfs_20261122T00_f004_aaaaaa.png") is None
    assert store.file_path("../secret.png") is None


def test_the_folder_stays_within_its_cap(tmp_path):
    remote = Remote(tmp_path / "b")
    names = [f"hrrr_20261122T12_f{n:03d}_abcdef.png" for n in range(6)]
    for n in names:
        remote.put(n, b"x" * 100)
    store = CachedStore(remote, tmp_path / "v", max_mb=0.00025)   # 250 bytes
    for n in names:
        assert store.file_path(n).is_file()
    left = list((tmp_path / "v").iterdir())
    assert sum(f.stat().st_size for f in left) <= 300 and (tmp_path / "v" / names[-1]).is_file()


def test_a_spent_budget_stops_new_downloads_but_not_files_already_held(cached, monkeypatch):
    store, _ = cached
    store.get(FRAME)
    import app.egress as E
    monkeypatch.setattr(E.METER, "budget_mb", 1.0)
    for field in ("_month_bytes", "_day_bytes"):                 # put back after the test, so the shared meter is left as it was
        monkeypatch.setattr(E.METER, field, E.METER.__dict__[field])
    E.METER.add("db", 10 ** 9)
    assert store.get(FRAME)                                       # held: served
    with pytest.raises(EgressPaused):
        store.get(CYCLE)                                          # not held: refused


def test_the_radar_manifest_points_browsers_at_this_app_not_the_bucket(cached):
    store, remote = cached
    import json
    remote.put("manifest.json", json.dumps({"frames": [{"url": f"https://x.supabase.co/storage/v1/object/public/b/radar/{FRAME}",
                                                        "model": "HRRR"}], "runs": {}}).encode())
    snap = RadarService(store=store, follow=True).snapshot()
    assert [f["url"] for f in snap["frames"]] == [f"/api/radar/frames/{FRAME}"]


# ---------- the pages ----------
def test_the_status_poll_makes_no_database_query_until_detail_is_asked_for():
    src = (ROOT / "app" / "main.py").read_text(encoding="utf-8")
    fn = src[src.index("def _status_payload("):src.index('@app.get("/api/resorts")')]
    assert "def _status_payload(detail: bool = True)" in fn
    lean, full = fn.split("if not detail:")
    assert "archive." not in lean and "hist." not in lean and "snotel.assignment" not in lean
    assert "archive.summary()" in full and "def status(detail: bool = False)" in src
    assert "detail: 1" in (ROOT / "static" / "js" / "method.js").read_text(encoding="utf-8")


def test_the_radar_loads_only_nearby_frames_until_play_or_the_slider_is_used():
    js = (ROOT / "static" / "js" / "radar.js").read_text(encoding="utf-8")
    assert re.search(r"const warm = \(\) =>.*m\.frames\.forEach", js)
    assert "oninput = (e) => { warm();" in js and "$('#r-play').onclick = () => {\n    warm();" in js
    tail = js[js.index("radarShow(m.now_index);\n  ["):]
    assert "m.now_index - 1" in tail and "m.frames.forEach" not in tail.split("}\n\nstart(")[0]


def test_unbilled_reads_are_shown_but_never_spend_the_budget():
    """Cloudflare R2 has no egress fee: its downloads show in the since-boot numbers (and the ingest summary) but never pause reads."""
    m = EgressMeter()
    m.configure(None, budget_mb=1)
    m.add("r2", 5_000_000, billed=False)
    snap = m.snapshot()
    assert snap["since_boot_mb"]["r2"] == 5.0 and snap["month_mb"] == snap["day_mb"] == 0 and m.paused() is None
    m.add("storage", 1_000_000)
    assert m.paused()


def test_a_run_cap_refuses_big_reads_after_n_billed_megabytes_whatever_the_month_says():
    """The data job's per-run cap (SNOW_EGRESS_PASS_CAP_MB): a single pass can never read more than this from Supabase. R2 bytes
    never count towards it."""
    m = EgressMeter()
    m.configure(None, budget_mb=0, pass_cap_mb=2)
    m.add("r2", 50_000_000, billed=False)
    m.add("db", 1_500_000)
    assert m.paused() is None
    m.check()
    m.add("db", 600_000)
    assert "this run's read cap of 2 MB" in m.paused()
    with pytest.raises(EgressPaused):
        m.check()
    snap = m.snapshot()
    assert snap["billed_since_boot_mb"] == 2.1 and snap["pass_cap_mb"] == 2


def test_the_data_job_gets_a_budget_and_a_saved_counter_too(tmp_path, monkeypatch):
    """open_archive used to configure the meter on the web tier only, so the data job read without any limit."""
    from app import archive as A
    from app import egress as E
    from app.config import Settings
    seen = {}
    monkeypatch.setattr(E.METER, "configure", lambda path=None, budget_mb=0.0, day_fraction=0.05, pass_cap_mb=0.0:
                        seen.update(path=path, budget=budget_mb, day=day_fraction, cap=pass_cap_mb))

    class FakePg:
        def __init__(self, *a, **kw):
            pass
    monkeypatch.setattr("app.archive_pg.PgArchive", FakePg, raising=False)
    s = Settings.from_env({"SNOW_ROLE": "ingest", "SNOW_DB_URL": "postgresql://example/db", "SNOW_CACHE_DIR": str(tmp_path),
                           "SNOW_EGRESS_BUDGET_MB": "1500", "SNOW_EGRESS_PASS_CAP_MB": "60"})
    try:
        A.open_archive(s)
    except Exception:
        pass                                                      # the fake backend may not satisfy every later setup step
    assert seen == {"path": tmp_path / "egress.json", "budget": 1500.0, "day": 0.05, "cap": 60.0}
