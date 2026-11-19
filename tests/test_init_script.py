"""scripts/init.py: the logic that sets up a fresh machine, with the slow parts (venv, pip, Supabase) replaced by fakes."""
import importlib.util
import json
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
spec = importlib.util.spec_from_file_location("init_script", ROOT / "scripts" / "init.py")
I = importlib.util.module_from_spec(spec)
spec.loader.exec_module(I)


def done(code=0, out=""):
    return subprocess.CompletedProcess([], code, stdout=out)


@pytest.fixture
def proj(tmp_path):
    """A minimal project folder."""
    (tmp_path / "requirements.txt").write_text("-r requirements-web.txt\nxarray\n")
    (tmp_path / "requirements-web.txt").write_text("numpy\n")
    (tmp_path / "requirements-dev.txt").write_text("-r requirements.txt\npytest\n")
    (tmp_path / ".env.example").write_text("# comment\nSNOW_ROLE=all\n# SNOW_DB_URL=postgresql://x\n# SNOW_STORAGE=supabase\n")
    return tmp_path


class FakeRun:
    """Stands in for init.run: records every command and creates the venv python when asked to make a venv."""

    def __init__(self, results=None):
        self.calls, self.results = [], list(results or [])

    def __call__(self, cmd, cwd=None, env=None, quiet=False):
        cmd = [str(c) for c in cmd]
        self.calls.append({"cmd": cmd, "env": env or {}, "cwd": cwd})
        if cmd[1:3] == ["-m", "venv"]:
            vpy = I.venv_python(Path(cmd[3]).parent)
            vpy.parent.mkdir(parents=True, exist_ok=True)
            vpy.write_text("")
            return done()
        return self.results.pop(0) if self.results else done()


# ---------- small pieces ----------
def test_python_version_gate():
    assert I.python_ok((3, 12, 1)) and I.python_ok((3, 11, 0)) and I.python_ok((3, 13))
    assert not I.python_ok((3, 10, 9)) and not I.python_ok((2, 7))


def test_venv_python_location(tmp_path):
    p = I.venv_python(tmp_path)
    assert p.parent.parent == tmp_path / ".venv" and p.name in ("python.exe", "python")


def test_requirements_hash_tracks_content(proj):
    a = I.requirements_hash(proj, ["requirements.txt", "requirements-web.txt"])
    assert a == I.requirements_hash(proj, ["requirements.txt", "requirements-web.txt"])
    (proj / "requirements-web.txt").write_text("numpy\nscipy\n")
    assert I.requirements_hash(proj, ["requirements.txt", "requirements-web.txt"]) != a


# ---------- .env editing ----------
def test_set_env_values_replaces_uncomments_and_appends_without_touching_the_rest(tmp_path):
    f = tmp_path / ".env"
    f.write_text("# keep me\nSNOW_ROLE=all\n\n# SNOW_DB_URL=postgresql://example\nSNOW_CONTACT = me@example.com\nOTHER=1\n")
    I.set_env_values(f, {"SNOW_ROLE": "ingest", "SNOW_DB_URL": "postgresql://u:p@h/db?x=1&y=a=b", "SNOW_CONTACT": "you@example.com", "NEW": "v"})
    assert f.read_text().splitlines() == ["# keep me", "SNOW_ROLE=ingest", "", "SNOW_DB_URL=postgresql://u:p@h/db?x=1&y=a=b",
                                          "SNOW_CONTACT=you@example.com", "OTHER=1", "NEW=v"]


def test_set_env_values_is_idempotent_and_creates_a_missing_file(tmp_path):
    f = tmp_path / "sub.env"
    I.set_env_values(f, {"A": "1", "B": "2"})
    first = f.read_text()
    I.set_env_values(f, {"A": "1", "B": "2"})
    assert f.read_text() == first == "A=1\nB=2\n"


def test_set_env_values_does_not_confuse_prefix_keys(tmp_path):
    f = tmp_path / ".env"
    f.write_text("SNOW_DB_URL_OLD=keep\n")
    I.set_env_values(f, {"SNOW_DB_URL": "new"})
    assert f.read_text() == "SNOW_DB_URL_OLD=keep\nSNOW_DB_URL=new\n"


def test_read_env_value(tmp_path):
    f = tmp_path / ".env"
    f.write_text("A='quoted'\nB = spaced \n# C=commented\n")
    assert (I.read_env_value(f, "A"), I.read_env_value(f, "B"), I.read_env_value(f, "C"), I.read_env_value(f, "Z")) == ("quoted", "spaced", "", "")
    assert I.read_env_value(tmp_path / "nope", "A") == ""


def test_ensure_env_file_creates_from_the_example_and_never_overwrites(proj):
    env = I.ensure_env_file(proj)
    assert env.read_text() == (proj / ".env.example").read_text()
    env.write_text("SNOW_ROLE=web\nMY_SECRET=keep\n")
    I.ensure_env_file(proj)
    assert env.read_text() == "SNOW_ROLE=web\nMY_SECRET=keep\n"


# ---------- virtual environment ----------
def test_venv_is_created_and_packages_installed_once(proj, monkeypatch):
    run = FakeRun()
    monkeypatch.setattr(I, "run", run)
    vpy = I.ensure_venv(proj, install=True, dev=False)
    assert vpy.exists()
    pip = [c["cmd"] for c in run.calls if "pip" in c["cmd"]]
    assert len(pip) == 1 and pip[0][-2:] == ["-r", "requirements.txt"]
    I.ensure_venv(proj, install=True, dev=False)                           # nothing changed: no second install, no new venv
    assert len([c for c in run.calls if "pip" in c["cmd"]]) == 1 and len([c for c in run.calls if "venv" in c["cmd"]]) == 1


def test_changed_requirements_reinstall_and_dev_uses_the_dev_file(proj, monkeypatch):
    run = FakeRun()
    monkeypatch.setattr(I, "run", run)
    I.ensure_venv(proj, install=True, dev=False)
    (proj / "requirements-web.txt").write_text("numpy\nscipy\n")
    I.ensure_venv(proj, install=True, dev=False)
    assert len([c for c in run.calls if "pip" in c["cmd"]]) == 2
    I.ensure_venv(proj, install=True, dev=True)                            # a different set of requirements: installs again
    last = [c["cmd"] for c in run.calls if "pip" in c["cmd"]][-1]
    assert last[-1] == "requirements-dev.txt"


def test_skip_install_leaves_the_packages_alone(proj, monkeypatch):
    run = FakeRun()
    monkeypatch.setattr(I, "run", run)
    I.ensure_venv(proj, install=False, dev=False)
    assert not [c for c in run.calls if "pip" in c["cmd"]]


def test_failures_stop_with_a_clear_message_and_do_not_record_a_stamp(proj, monkeypatch):
    monkeypatch.setattr(I, "run", lambda cmd, **k: done(1))                # even `python -m venv` fails
    with pytest.raises(SystemExit, match="virtual environment"):
        I.ensure_venv(proj, install=True, dev=False)
    run = FakeRun([done(1)])                                              # venv fine, pip fails
    monkeypatch.setattr(I, "run", run)
    with pytest.raises(SystemExit, match="pip install failed"):
        I.ensure_venv(proj, install=True, dev=False)
    assert not (proj / ".venv" / I.STAMP).exists()                         # so the next run tries again


# ---------- Supabase ----------
ENV_IN = {"SNOW_INIT_ADMIN_URL": "postgresql://postgres.ref:ADMINPW@pooler:5432/postgres", "SNOW_INIT_SUPABASE_URL": "https://abc.supabase.co/",
          "SNOW_INIT_SERVICE_KEY": "SERVICEKEY"}


def supabase(proj, monkeypatch, results, env=ENV_IN):
    for k, v in env.items():
        monkeypatch.setenv(k, v)
    run = FakeRun(results)
    monkeypatch.setattr(I, "run", run)
    envf = proj / ".env"
    envf.write_text((proj / ".env.example").read_text())
    return I.setup_supabase(proj, Path("py"), envf, yes=True), run, envf


def test_supabase_setup_writes_the_ingest_role_and_the_storage_settings(proj, monkeypatch):
    ok, run, envf = supabase(proj, monkeypatch, [done(0, 'noise line\n{"snow_ingest": "postgresql://snow_ingest.ref:ROLEPW@pooler/db", "web_ro": "postgresql://web_ro.ref:WEBPW@pooler/db"}\n')])
    assert ok
    text = envf.read_text()
    assert "SNOW_DB_URL=postgresql://snow_ingest.ref:ROLEPW@pooler/db" in text and "SNOW_DB_SCHEMA=snow" in text
    assert "SNOW_STORAGE=supabase" in text and "SNOW_SUPABASE_URL=https://abc.supabase.co\n" in text and "SNOW_SUPABASE_KEY=SERVICEKEY" in text
    assert "WEBPW" not in text and "ADMINPW" not in text                    # the web role's password is not needed here; the admin URL is never stored
    assert text.count("SNOW_DB_URL=") == 1 and "# SNOW_DB_URL" not in text  # the commented example line was switched on, not duplicated


def test_the_admin_url_never_appears_on_a_command_line(proj, monkeypatch):
    ok, run, _ = supabase(proj, monkeypatch, [done(0, '{"snow_ingest": "postgresql://a:b@h/d", "web_ro": "x"}')])
    call = run.calls[0]
    assert "ADMINPW" not in " ".join(call["cmd"]) and call["env"]["SNOW_ADMIN_DB_URL"] == ENV_IN["SNOW_INIT_ADMIN_URL"]
    assert call["cmd"][-4:] == ["--apply", "-", "--set-passwords", "--json"]


def test_supabase_setup_needs_all_three_values_and_touches_nothing_otherwise(proj, monkeypatch):
    for missing in ENV_IN:
        env = {k: v for k, v in ENV_IN.items() if k != missing}
        for k in ENV_IN:
            monkeypatch.delenv(k, raising=False)
        before = (proj / ".env.example").read_text()
        ok, run, envf = supabase(proj, monkeypatch, [], env=env)
        assert not ok and envf.read_text() == before and run.calls == []


def test_supabase_failure_modes_leave_env_untouched(proj, monkeypatch):
    before = (proj / ".env.example").read_text()
    ok, _, envf = supabase(proj, monkeypatch, [done(1, "psycopg.OperationalError: password authentication failed")])
    assert not ok and envf.read_text() == before
    ok, _, envf = supabase(proj, monkeypatch, [done(0, "not json at all")])
    assert not ok and envf.read_text() == before


def test_existing_local_history_is_offered_for_migration(proj, monkeypatch):
    (proj / "data").mkdir()
    (proj / "data" / "archive.db").write_text("x")
    ok, run, _ = supabase(proj, monkeypatch, [done(0, '{"snow_ingest": "postgresql://a:b@h/d", "web_ro": "x"}')])
    mig = [c for c in run.calls if "app.migrate" in c["cmd"]]
    assert ok and len(mig) == 1 and mig[0]["env"]["SNOW_DB_URL"] == "postgresql://a:b@h/d" and mig[0]["cmd"][-2:] == ["--schema", "snow"]


# ---------- the whole script ----------
def run_main(monkeypatch, tmp_path, argv, version=(3, 12, 0)):
    (tmp_path / "scripts").mkdir(exist_ok=True)
    for n in ("requirements.txt", "requirements-web.txt", "requirements-dev.txt", ".env.example"):
        (tmp_path / n).write_text("numpy\n" if "requirements" in n else "SNOW_ROLE=all\n")
    fake = FakeRun()
    monkeypatch.setattr(I, "run", fake)
    monkeypatch.setattr(I, "ROOT", tmp_path)
    monkeypatch.setattr(I.sys, "version_info", version)
    return I.main(argv), fake


def test_main_default_run_sets_everything_up_and_fetches_data(monkeypatch, tmp_path, capsys):
    code, fake = run_main(monkeypatch, tmp_path, ["--yes"])
    out = capsys.readouterr().out
    assert code == 0 and (tmp_path / ".env").exists() and "[4/4]" in out and "http://localhost:8000" in out
    ing = [c["cmd"] for c in fake.calls if "app.ingest_once" in c["cmd"]]
    assert len(ing) == 1 and "--lenient" in ing[0]


def test_main_no_ingest_skips_the_first_fetch(monkeypatch, tmp_path, capsys):
    code, fake = run_main(monkeypatch, tmp_path, ["--yes", "--no-ingest"])
    assert code == 0 and not [c for c in fake.calls if "app.ingest_once" in c["cmd"]] and "skipped (--no-ingest)" in capsys.readouterr().out


def test_main_start_launches_the_app(monkeypatch, tmp_path):
    code, fake = run_main(monkeypatch, tmp_path, ["--yes", "--no-ingest", "--start"])
    assert [c["cmd"][-5:] for c in fake.calls if "uvicorn" in c["cmd"]] == [["-m", "uvicorn", "app.main:app", "--port", "8000"]] and code == 0


def test_main_refuses_an_old_python_with_a_friendly_message(monkeypatch, tmp_path, capsys):
    code, fake = run_main(monkeypatch, tmp_path, ["--yes"], version=(3, 9, 7))
    out = capsys.readouterr().out
    assert code == 1 and "3.11 or newer" in out and "python.org" in out and fake.calls == []


def test_a_problem_in_the_first_fetch_is_reported_but_does_not_fail_the_setup(monkeypatch, tmp_path, capsys):
    (tmp_path / "scripts").mkdir()
    for n in ("requirements.txt", "requirements-web.txt", ".env.example"):
        (tmp_path / n).write_text("numpy\n")
    fake = FakeRun([done(0), done(1)])                                     # pip ok, then ingest_once exits 1
    monkeypatch.setattr(I, "run", fake)
    monkeypatch.setattr(I, "ROOT", tmp_path)
    assert I.main(["--yes"]) == 0 and "finished with problems" in capsys.readouterr().out


def test_prompts_are_skipped_with_yes(monkeypatch):
    monkeypatch.setattr("builtins.input", lambda *a: pytest.fail("must not prompt"))
    assert I.ask("q", "dflt", yes=True) == "dflt" and I.ask_yes_no("q", True, yes=True) is True and I.ask_yes_no("q", False, yes=True) is False


def test_prompt_answers(monkeypatch):
    monkeypatch.setattr("builtins.input", lambda *a: "")
    assert I.ask("q", "dflt") == "dflt" and I.ask_yes_no("q", True, False) is True and I.ask_yes_no("q", False, False) is False
    monkeypatch.setattr("builtins.input", lambda *a: "y")
    assert I.ask_yes_no("q", False, False) is True
    monkeypatch.setattr("builtins.input", lambda *a: "No")
    assert I.ask_yes_no("q", True, False) is False


def test_the_wrappers_exist_and_hand_over_to_the_same_script():
    sh = (ROOT / "scripts" / "init.sh").read_text()
    ps = (ROOT / "scripts" / "init.ps1").read_text()
    assert 'scripts/init.py "$@"' in sh and "sys.version_info >= (3, 11)" in sh and sh.startswith("#!/usr/bin/env bash")
    assert "scripts\\init.py @args" in ps and "3, 11" in ps
