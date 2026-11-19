#!/usr/bin/env python3
"""Set the app up on this machine: a virtual environment, the dependencies, a .env, and (optionally) the first data.

    scripts/init.sh                (macOS / Linux)         scripts\\init.ps1               (Windows PowerShell)
    python scripts/init.py         (anywhere, Python 3.11+)

Options:
    --dev               also install the test tools (pytest)
    --no-ingest         do not fetch the first data now (the app fetches it itself when it starts)
    --yes               never ask; take the defaults (fetch the first data, no Supabase)
    --supabase          keep the data in a Supabase project instead of local files (asks for the details; see supabase/README.md)
    --start             start the app when done
    --skip-install      do not touch the virtual environment's packages

Standard library only: it has to run before anything is installed. Running it again is safe: it keeps an existing .env and
skips the install when the requirements have not changed.
"""
from __future__ import annotations

import argparse
import getpass
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
MIN_PYTHON = (3, 11)
STAMP = ".snow-requirements"


def say(msg: str = "") -> None:
    print(msg, flush=True)


def step(n: int, total: int, msg: str) -> None:
    say(f"\n[{n}/{total}] {msg}")


# ---------------------------------------------------------------- pieces (small, so they can be tested)
def python_ok(version=None) -> bool:
    return tuple((version or sys.version_info)[:2]) >= MIN_PYTHON


def venv_python(root: Path = ROOT) -> Path:
    return root / ".venv" / ("Scripts/python.exe" if os.name == "nt" else "bin/python")


def requirements_hash(root: Path, names: list[str]) -> str:
    h = hashlib.sha256()
    for n in names:
        h.update((root / n).read_bytes())
    return h.hexdigest()


def set_env_values(path: Path, values: dict[str, str]) -> None:
    """Set KEY=value lines in a .env file: replace an active line, else switch on a commented-out `# KEY=` line, else append.
    Everything else (comments, other keys, order) is left exactly as it is."""
    lines = path.read_text(encoding="utf-8").splitlines() if path.exists() else []
    for key, value in values.items():
        new = f"{key}={value}"
        active = re.compile(rf"^\s*{re.escape(key)}\s*=")
        commented = re.compile(rf"^\s*#\s*{re.escape(key)}\s*=")
        for pattern in (active, commented):
            hit = next((i for i, ln in enumerate(lines) if pattern.match(ln)), None)
            if hit is not None:
                lines[hit] = new
                break
        else:
            lines.append(new)
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    if os.name != "nt":
        path.chmod(0o600)                                  # it may hold database and storage secrets


def read_env_value(path: Path, key: str) -> str:
    if not path.exists():
        return ""
    for ln in path.read_text(encoding="utf-8").splitlines():
        m = re.match(rf"^\s*{re.escape(key)}\s*=\s*(.*)$", ln)
        if m:
            return m.group(1).strip().strip("'\"")
    return ""


def run(cmd: list, cwd: Path = ROOT, env: dict | None = None, quiet: bool = False) -> subprocess.CompletedProcess:
    full_env = {**os.environ, **(env or {})}
    return subprocess.run([str(c) for c in cmd], cwd=cwd, env=full_env, text=True,
                          stdout=subprocess.PIPE if quiet else None, stderr=subprocess.STDOUT if quiet else None)


def ask(question: str, default: str = "", secret: bool = False, yes: bool = False) -> str:
    if yes:
        return default
    prompt = f"{question}{f' [{default}]' if default else ''}: "
    got = (getpass.getpass(prompt) if secret else input(prompt)).strip()
    return got or default


def ask_yes_no(question: str, default: bool, yes: bool) -> bool:
    if yes:
        return default
    got = input(f"{question} [{'Y/n' if default else 'y/N'}]: ").strip().lower()
    return default if not got else got.startswith("y")


# ---------------------------------------------------------------- the steps
def ensure_venv(root: Path, install: bool, dev: bool) -> Path:
    vpy = venv_python(root)
    if not vpy.exists():
        say("  creating .venv ...")
        if run([sys.executable, "-m", "venv", root / ".venv"], cwd=root).returncode != 0:
            raise SystemExit("could not create a virtual environment (on Debian/Ubuntu: sudo apt install python3-venv)")
    names = ["requirements-dev.txt" if dev else "requirements.txt", "requirements-web.txt"]
    digest = requirements_hash(root, names)
    stamp = root / ".venv" / STAMP
    if not install:
        say("  skipping the install (--skip-install)")
    elif stamp.exists() and stamp.read_text().strip() == digest:
        say("  packages already installed and up to date")
    else:
        say("  installing packages (a few minutes the first time: numpy, scipy, GRIB tools) ...")
        r = run([vpy, "-m", "pip", "install", "--disable-pip-version-check", "-r", names[0]], cwd=root)
        if r.returncode != 0:
            raise SystemExit("pip install failed; see the messages above")
        stamp.write_text(digest)
    return vpy


def ensure_env_file(root: Path) -> Path:
    env, example = root / ".env", root / ".env.example"
    if env.exists():
        say("  keeping your existing .env")
    else:
        shutil.copyfile(example, env)
        if os.name != "nt":
            env.chmod(0o600)
        say("  created .env from .env.example (everything in it is optional)")
    return env


def setup_supabase(root: Path, vpy: Path, env_file: Path, yes: bool) -> bool:
    """Create the tables, roles and bucket in a Supabase project and point .env at it. -> True when done."""
    say("  Supabase keeps the forecast archive in Postgres and radar/pattern files in a Storage bucket.")
    say("  You need the project's admin connection string (use the pooler one), its URL and its service_role key; see supabase/README.md.")
    admin = os.environ.get("SNOW_INIT_ADMIN_URL") or ask("  admin connection string (postgresql://postgres....)", secret=True, yes=yes)
    url = os.environ.get("SNOW_INIT_SUPABASE_URL") or ask("  project URL (https://<ref>.supabase.co)", yes=yes)
    key = os.environ.get("SNOW_INIT_SERVICE_KEY") or ask("  service_role key", secret=True, yes=yes)
    if not (admin and url and key):
        say("  skipped: a Supabase setup needs all three. Run again with --supabase when you have them.")
        return False
    r = run([vpy, "-m", "app.db_schema", "--apply", "-", "--set-passwords", "--json"], cwd=root, env={"SNOW_ADMIN_DB_URL": admin}, quiet=True)
    if r.returncode != 0:
        say("  could not apply the schema:\n    " + "\n    ".join((r.stdout or "").strip().splitlines()[-4:]))
        return False
    try:
        db_url = json.loads((r.stdout or "").strip().splitlines()[-1])["snow_ingest"]
    except (ValueError, KeyError, IndexError):
        say("  the schema was applied but its output could not be read; nothing was written to .env")
        return False
    set_env_values(env_file, {"SNOW_DB_URL": db_url, "SNOW_DB_SCHEMA": "snow", "SNOW_STORAGE": "supabase",
                              "SNOW_SUPABASE_URL": url.rstrip("/"), "SNOW_SUPABASE_KEY": key})
    say("  schema applied; .env now points at your project (it holds secrets: do not commit or share it)")
    local = root / "data" / "archive.db"
    if local.exists() and ask_yes_no("  copy your existing local history (data/archive.db) into Supabase?", True, yes):
        run([vpy, "-m", "app.migrate", "--from", local, "--schema", "snow"], cwd=root, env={"SNOW_DB_URL": db_url})
    return True


def first_ingest(root: Path, vpy: Path) -> int:
    say("  fetching forecasts, HRRR, SNOTEL, radar and the pressure pattern. The forecast service is rate limited, so the first")
    say("  run takes about 5 minutes (and downloads a 256 MB climatology file once). You can stop it; the app fetches the rest itself.")
    r = run([vpy, "-m", "app.ingest_once", "--lenient"], cwd=root)
    return r.returncode


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="init", description=__doc__.split("\n\n")[0])
    ap.add_argument("--dev", action="store_true")
    ap.add_argument("--no-ingest", action="store_true")
    ap.add_argument("--yes", action="store_true")
    ap.add_argument("--supabase", action="store_true")
    ap.add_argument("--start", action="store_true")
    ap.add_argument("--skip-install", action="store_true")
    args = ap.parse_args(argv)

    if not python_ok():
        say(f"Python {MIN_PYTHON[0]}.{MIN_PYTHON[1]} or newer is required (this is {sys.version.split()[0]}).")
        say("Install it from https://www.python.org/downloads/ and run this again.")
        return 1
    total = 4 + (1 if args.supabase else 0)
    n = 0
    n += 1
    step(n, total, "Python environment")
    vpy = ensure_venv(ROOT, install=not args.skip_install, dev=args.dev)
    n += 1
    step(n, total, "Settings")
    env_file = ensure_env_file(ROOT)
    if args.supabase:
        n += 1
        step(n, total, "Supabase")
        setup_supabase(ROOT, vpy, env_file, args.yes)
    n += 1
    step(n, total, "First data")
    if args.no_ingest:
        say("  skipped (--no-ingest): the app fetches data itself on start, which takes a few minutes")
    elif ask_yes_no("  fetch the first data now?", True, args.yes):
        code = first_ingest(ROOT, vpy)
        say("  done" if code == 0 else "  finished with problems (see above). The app will retry on its own.")
    n += 1
    step(n, total, "Ready")
    rel_python = ".venv" + ("\\Scripts\\python" if os.name == "nt" else "/bin/python")       # no backslash inside an f-string: Python 3.11
    say(f"  start it with:   {rel_python} -m uvicorn app.main:app --port 8000")
    say("  then open:       http://localhost:8000")
    say("  settings:        edit .env (see the table in README.md)")
    if args.start:
        say("\nstarting ...")
        return run([vpy, "-m", "uvicorn", "app.main:app", "--port", "8000"]).returncode
    return 0


if __name__ == "__main__":
    sys.exit(main())
