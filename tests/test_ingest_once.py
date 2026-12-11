"""python -m app.ingest_once: one pass, failures isolated, honest exit codes, a cooldown that survives the process."""
import time

import pytest

from app import ingest_once as I
from app.archive import Archive
from app.config import Settings
from tests.test_archive import RUNS, FakeClient
from tests.test_archive_backends import seed_states

ALL = Settings.from_env({"SNOW_ROLE": "ingest"})


class FakeParts(I.Parts):
    """Parts with the pieces a test wants to control already built."""

    def __init__(self, settings=ALL, **made):
        super().__init__(settings)
        self._made.update(made)


def ok(status="ok", detail=""):
    return lambda p, force=False: (status, detail)


def boom(p, force=False):
    raise RuntimeError("disk on fire")


# ---------- the pass ----------
def test_every_step_runs_in_order_and_a_failure_does_not_skip_the_rest():
    ran = []

    def rec(name, status="ok"):
        def h(p, force=False):
            ran.append(name)
            return status, name
        return h
    handlers = {"forecast": rec("forecast", "stored"), "hrrr": boom, "snotel": rec("snotel"), "derive": rec("derive"),
                "aggregate": rec("aggregate"), "verify": rec("verify"), "terrain": rec("terrain"), "radar": rec("radar", "have"),
                "pattern": rec("pattern"), "housekeeping": rec("housekeeping")}
    res = I.run(I.STEPS, FakeParts(), handlers)
    assert [r["step"] for r in res] == list(I.STEPS)
    assert ran == ["forecast", "snotel", "derive", "aggregate", "verify", "terrain", "radar", "pattern", "housekeeping"]
    bad = res[1]
    assert bad["status"] == "error" and "RuntimeError: disk on fire" in bad["detail"] and bad["secs"] >= 0


def test_force_flag_reaches_the_radar_step_only_through_the_run_call():
    seen = []
    handlers = {s: ok() for s in I.STEPS}
    handlers["radar"] = lambda p, force=False: (seen.append(force) or ("ok", ""))
    I.run(["radar"], FakeParts(), handlers, force_radar=True)
    I.run(["radar"], FakeParts(), handlers)
    assert seen == [True, False]


def res(**kw):
    return [{"step": s, "status": st, "detail": "", "secs": 0} for s, st in kw.items()]


def test_exit_codes():
    assert I.exit_code(res(forecast="stored", hrrr="have", radar="ok")) == 0
    assert I.exit_code(res(forecast="limited")) == 0                                  # rate limited is not a failure
    assert I.exit_code(res(forecast="have", radar="error")) == 1
    assert I.exit_code(res(forecast="have", radar="error"), lenient=True) == 0        # a flaky side feed only warns
    assert I.exit_code(res(forecast="error", radar="have"), lenient=True) == 1        # ...but the forecast never does
    assert I.exit_code(res(forecast="have", housekeeping="error"), lenient=True) == 1


def test_step_selection():
    class A:
        def __init__(self, fast=False, only=None):
            self.fast, self.only = fast, only
    assert I.parse_steps(A()) == I.STEPS
    assert I.parse_steps(A(fast=True)) == I.FAST and "pattern" not in I.FAST
    assert "terrain" not in I.FAST and "terrain" in I.STEPS                  # terrain has its own schedule (terrain.yml)
    assert I.parse_steps(A(only="terrain")) == ("terrain",)
    assert I.parse_steps(A(only="pattern")) == ("pattern",)
    assert I.parse_steps(A(only="housekeeping, forecast")) == ("forecast", "housekeeping")      # canonical order, not typed order
    with pytest.raises(SystemExit, match="unknown step"):
        I.parse_steps(A(only="forecast,nope"))


def test_main_refuses_to_run_as_a_web_tier_or_offline(capsys):
    for env in ({"SNOW_ROLE": "web"}, {"SNOW_OFFLINE": "1"}):
        assert I.main([], settings=Settings.from_env(env), parts=FakeParts()) == 2
    assert "refusing" in capsys.readouterr().err


def test_main_prints_a_summary_and_returns_the_exit_code(monkeypatch, capsys):
    monkeypatch.setattr(I, "HANDLERS", {**{s: ok("have") for s in I.STEPS}, "radar": boom})
    assert I.main(["--fast"], settings=ALL, parts=FakeParts()) == 1
    out = capsys.readouterr().out
    assert "forecast" in out and "radar" in out and "RuntimeError" in out and "pattern" not in out and "exit 1" in out
    assert I.main(["--fast", "--lenient"], settings=ALL, parts=FakeParts()) == 0


def test_main_closes_the_archive_even_when_a_step_blows_up(monkeypatch):
    closed = []

    class A:
        def close(self):
            closed.append(1)
    monkeypatch.setattr(I, "HANDLERS", {s: boom for s in I.STEPS})
    I.main(["--only", "forecast"], settings=ALL, parts=FakeParts(archive=A()))
    assert closed == [1]


# ---------- step results ----------
class FakeIngestor:
    def __init__(self, report):
        self.report = report

    def check_once(self):
        return self.report


def rep(**kw):
    base = {m: {"run_key": "k", "added": 0, "status": "have"} for m in
            ("ecmwf_ifs025", "gfs_seamless", "ecmwf_aifs025", "gem_global", "ncep_aigefs025", "google_weathernext2_ensemble")}
    for m, (added, status) in kw.items():
        base[m] = {"run_key": "k", "added": added, "status": status}
    return base


def test_forecast_step_classification():
    f = lambda r: I.step_forecast(FakeParts(ingestor=FakeIngestor(r)))
    assert f(rep()) == ("have", "no new runs")
    s, d = f(rep(ecmwf_ifs025=(45, "stored")))
    assert s == "stored" and "IFS" in d
    s, d = f(rep(gfs_seamless=(0, "error: GFS: HTTP 500")))
    assert s == "error" and "GFS: HTTP 500" in d
    s, d = f(rep(gfs_seamless=(0, "error: GFS: rate-limit cooldown 600s left")))
    assert s == "limited" and "GFS" in d
    s, d = f(rep(gfs_seamless=(0, "waiting")))
    assert s == "have" and "second feed" in d
    assert f(rep(ecmwf_ifs025=(0, "error: IFS: boom"), gfs_seamless=(3, "stored")))[0] == "error"      # an error outranks a store
    assert f({})[0] == "ok"                                                                              # another check was running


def test_other_steps_map_their_results():
    class H:
        last_error = None

        def __init__(self, r):
            self.r = r

        def check_once(self):
            return self.r
    assert I.step_hrrr(FakeParts(hrrr=H("stored")))[0] == "stored"
    assert I.step_hrrr(FakeParts(hrrr=H("have")))[0] == "have"
    h = H("error")
    h.last_error = "RuntimeError: no run"
    assert I.step_hrrr(FakeParts(hrrr=h)) == ("error", "RuntimeError: no run")

    class P:
        error = None

        def __init__(self, r):
            self.r = r

        def check_once(self):
            return self.r
    assert I.step_pattern(FakeParts(pattern=P("stored")))[0] == "stored"
    assert I.step_pattern(FakeParts(pattern=P("have")))[0] == "have"
    assert I.step_pattern(FakeParts(pattern=P("no complete cycle")))[0] == "ok"
    p = P("error")
    p.error = "LookupError: z500 missing"
    assert I.step_pattern(FakeParts(pattern=p)) == ("error", "LookupError: z500 missing")

    class Sn:
        last_error = None

        def check_once(self):
            pass
    assert I.step_snotel(FakeParts(snotel=Sn()))[0] == "ok"
    sn = Sn()
    sn.last_error = "FetchError: HTTP 502"
    assert I.step_snotel(FakeParts(snotel=sn)) == ("error", "FetchError: HTTP 502")

    class R:
        error = None
        manifest = {"frames": [1, 2, 3]}

        def __init__(self, r):
            self.r = r

        def run_once(self, force=False):
            self.forced = force
            return self.r

        def snapshot(self):
            return self.manifest
    assert I.step_radar(FakeParts(radar=R("have"))) == ("have", "current")
    assert I.step_radar(FakeParts(radar=R("built"))) == ("stored", "3 frames")
    rr = R("error")
    rr.error = "RuntimeError: only 3/120 frames"
    assert I.step_radar(FakeParts(radar=rr), True) == ("error", "RuntimeError: only 3/120 frames") and rr.forced is True


# ---------- real archive, real ingestor, fake network ----------
def test_a_real_forecast_pass_stores_once_and_a_second_pass_does_nothing(tmp_path):
    from app.ingest import Ingestor
    from app.resorts import LOCS
    a = Archive(tmp_path / "a.db")
    parts = FakeParts(archive=a, client=FakeClient(a, RUNS))
    parts._made["ingestor"] = Ingestor(a, parts.client, LOCS)
    first = I.run(["forecast"], parts, {"forecast": I.step_forecast})[0]
    assert first["status"] == "stored" and a.summary()["rows"] > 0
    calls = parts.client.forecast_calls
    second = I.run(["forecast"], parts, {"forecast": I.step_forecast})[0]
    assert second["status"] == "have" and parts.client.forecast_calls == calls


def test_housekeeping_rolls_up_then_prunes(tmp_path):
    from app.history import History
    a = Archive(tmp_path / "a.db")
    seed_states(a)                                                      # decades-old runs: all prunable
    s = Settings.from_env({"SNOW_ROLE": "ingest", "SNOW_RETENTION_DAYS": "14"})
    parts = FakeParts(s, archive=a, history=History(a))
    status, detail = I.step_housekeeping(parts)
    assert status == "ok" and "rollup rows" in detail and "pruned" in detail
    assert a.rollup_state_times() and len(a.runs("ecmwf_ifs025")) == 1


# ---------- the rate-limit cooldown survives the process ----------
class CoolingClient:
    """Stands in for Client: remembers the cooldown it is told about, and 'hits' a rate limit when a step asks it to."""

    def __init__(self, hit_for=0.0):
        self.blocked_until, self.hit_for = 0.0, hit_for


def test_a_cooldown_is_saved_and_a_fresh_process_honours_it(tmp_path):
    a = Archive(tmp_path / "a.db")
    c1 = CoolingClient()

    def limited(p, force=False):
        p.client.blocked_until = time.time() + 600                        # the service said: wait ten minutes
        return "limited", "rate limited"
    I.run(["forecast"], FakeParts(archive=a, client=c1), {"forecast": limited})
    saved = a.kv_get(I.COOLDOWN_KEY)
    assert saved == pytest.approx(time.time() + 600, abs=5)
    c2 = CoolingClient()                                                  # the next cron run: a new process, a new client
    seen = []
    I.run(["forecast"], FakeParts(archive=a, client=c2), {"forecast": lambda p, force=False: (seen.append(p.client.blocked_until) or ("ok", ""))})
    assert seen == [pytest.approx(saved)]


def test_no_cooldown_means_nothing_is_written_and_an_expired_one_is_ignored(tmp_path):
    a = Archive(tmp_path / "a.db")
    I.run(["forecast"], FakeParts(archive=a, client=CoolingClient()), {"forecast": ok()})
    assert a.kv_get(I.COOLDOWN_KEY) is None
    a.kv_set(I.COOLDOWN_KEY, time.time() - 5)
    c = CoolingClient()
    I.run(["forecast"], FakeParts(archive=a, client=c), {"forecast": ok()})
    assert c.blocked_until == 0.0


def test_the_cooldown_is_not_touched_by_steps_that_do_not_use_the_forecast_service(tmp_path):
    a = Archive(tmp_path / "a.db")
    a.kv_set(I.COOLDOWN_KEY, time.time() + 900)
    c = CoolingClient()
    I.run(["radar", "pattern"], FakeParts(archive=a, client=c), {"radar": ok(), "pattern": ok()})
    assert c.blocked_until == 0.0


def test_a_broken_cooldown_record_never_blocks_the_pass(tmp_path):
    a = Archive(tmp_path / "a.db")
    a.kv_set(I.COOLDOWN_KEY, "garbage")
    c = CoolingClient()
    r = I.run(["forecast"], FakeParts(archive=a, client=c), {"forecast": ok("have")})
    assert r[0]["status"] == "have" and c.blocked_until == 0.0


# ---------- the markdown summary ----------
def test_summary_file_is_appended_and_escapes_table_breaking_characters(monkeypatch, tmp_path):
    monkeypatch.setattr(I, "HANDLERS", {**{s: ok("have", "fine") for s in I.STEPS}, "radar": lambda p, force=False: ("error", "bad | pipe")})
    out = tmp_path / "summary.md"
    out.write_text("earlier content\n")
    assert I.main(["--fast", "--summary", str(out)], settings=ALL, parts=FakeParts()) == 1
    text = out.read_text()
    assert text.startswith("earlier content\n") and "### Ingest: failed" in text
    assert "| radar |" in text and "bad / pipe" in text and text.count("\n| forecast |") == 1
    assert I.main(["--fast", "--lenient", "--summary", str(out)], settings=ALL, parts=FakeParts()) == 0
    assert "### Ingest: ok" in out.read_text()


def test_an_unwritable_summary_path_does_not_fail_the_job(monkeypatch, tmp_path, capsys):
    monkeypatch.setattr(I, "HANDLERS", {s: ok("have") for s in I.STEPS})
    assert I.main(["--fast", "--summary", str(tmp_path / "no" / "dir" / "s.md")], settings=ALL, parts=FakeParts()) == 0
    assert "could not write the summary" in capsys.readouterr().err


def test_the_summary_shows_this_runs_reads_against_its_cap_and_the_month(monkeypatch, tmp_path):
    from app import egress as E
    meter = E.EgressMeter()
    meter.configure(None, budget_mb=1500, pass_cap_mb=60)
    meter.add("db", 2_500_000)
    meter.add("r2", 9_000_000, billed=False)
    monkeypatch.setattr(E, "METER", meter)
    monkeypatch.setattr(I, "HANDLERS", {s: ok("have") for s in I.STEPS})
    out = tmp_path / "s.md"
    assert I.main(["--fast", "--summary", str(out)], settings=ALL, parts=FakeParts()) == 0
    text = out.read_text()
    assert "Read from Supabase: 2.5 MB database, 0.0 MB storage (from R2, not billed: 9.0 MB)" in text
    assert "this run 2.5 of 60 MB" in text and "this month 2 of 1500 MB" in text


def test_the_terrain_step_polls_every_resort_unless_due_is_given(monkeypatch):
    from app import terrain
    calls = []
    monkeypatch.setattr(terrain, "update_all", lambda archive, client: calls.append("all") or ("have", ""))
    monkeypatch.setattr(terrain, "update_due", lambda archive, client, now=None: calls.append("due") or ("ok", "nothing due"))
    both = {"archive": object(), "terrain_client": object()}
    I.step_terrain(FakeParts(**both))
    p = FakeParts(**both)
    p.terrain_due = True
    I.step_terrain(p)
    assert calls == ["all", "due"]


def test_main_passes_due_to_the_parts(monkeypatch):
    seen = []
    monkeypatch.setattr(I, "HANDLERS", {**{s: ok("have") for s in I.STEPS}, "terrain": lambda p, force=False: seen.append(p.terrain_due) or ("ok", "")})
    assert I.main(["--only", "terrain", "--due"], settings=ALL, parts=FakeParts()) == 0
    assert I.main(["--only", "terrain"], settings=ALL, parts=FakeParts()) == 0
    assert seen == [True, False]
