"""The GitHub Actions workflows keep the security properties the deployment plan promises."""
import re
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parent.parent
WF = ROOT / ".github" / "workflows"
FILES = sorted(WF.glob("*.yml"))
DATA = ("ingest.yml", "pattern.yml", "terrain.yml", "keepalive.yml")        # the scheduled workflows that act on the live site


def load(name):
    d = yaml.safe_load((WF / name).read_text(encoding="utf-8"))
    d["on"] = d.pop(True, d.get("on"))                        # YAML reads the key `on` as boolean True
    return d


def steps_of(d):
    return [s for j in d["jobs"].values() for s in j.get("steps", [])]


def run_env(name, job):
    """What the job's run step sees: the job's env plus that step's own (the write credentials are given to the step that needs
    them, not to the whole job, so `pip install` cannot read them)."""
    j = load(name)["jobs"][job]
    step = next(s for s in j["steps"] if "python -m app.ingest_once" in s.get("run", ""))
    return {**j["env"], **step.get("env", {})}


def test_write_credentials_are_not_in_the_job_env_where_pip_install_could_read_them():
    for name, job in (("ingest.yml", "ingest"), ("terrain.yml", "terrain"), ("pattern.yml", "pattern")):
        j = load(name)["jobs"][job]
        leaked = [k for k, v in j["env"].items() if "secrets." in str(v)]
        assert not leaked, f"{name}: {leaked} are job-wide; give them to the step that runs the job only"
        installs = [s for s in j["steps"] if "pip install" in s.get("run", "")]
        assert installs and not any("secrets." in str(s.get("env", "")) for s in installs)


def test_the_expected_workflows_exist():
    assert {p.name for p in FILES} == {"ci.yml", "ingest.yml", "pattern.yml", "terrain.yml", "keepalive.yml"}


@pytest.mark.parametrize("path", FILES, ids=lambda p: p.name)
def test_no_dangerous_trigger_and_least_privilege_token(path):
    d = load(path.name)
    assert "pull_request_target" not in d["on"], "a fork's code would run with this repository's secrets"
    assert "workflow_run" not in d["on"]
    perms = d.get("permissions")
    assert perms, "set permissions explicitly: the default token is broader than any of these jobs need"
    allowed = {"keepalive.yml": {"actions": "write"},
               "terrain.yml": {"contents": "read", "actions": "write"}}.get(path.name, {"contents": "read"})   # terrain starts its own next run
    assert perms == allowed


@pytest.mark.parametrize("path", FILES, ids=lambda p: p.name)
def test_secrets_only_reach_steps_through_env_never_a_shell_line(path):
    d = load(path.name)
    for s in steps_of(d):
        assert "secrets." not in s.get("run", ""), f"{path.name}: a secret is interpolated into a shell command"
        assert "secrets." not in str(s.get("with", "")), f"{path.name}: a secret is passed to an action input"
        assert "echo" not in s.get("run", "") or "secrets" not in s.get("run", "")
    text = path.read_text(encoding="utf-8")
    for m in re.finditer(r"^(\s*)(\w+): .*\$\{\{ secrets\.", text, re.M):
        assert m.group(2).startswith(("SNOW_", "GH_")), f"{path.name}: {m.group(2)} carries a secret outside the expected env vars"


@pytest.mark.parametrize("name", DATA)
def test_data_jobs_run_only_where_they_were_switched_on(name):
    d = load(name)
    for j in d["jobs"].values():
        assert "SNOW_INGEST_ENABLED" in j["if"] and "== 'true'" in j["if"], "forks must not run the data jobs"
    assert set(d["on"]) == {"schedule", "workflow_dispatch"}                         # never on push / pull request


@pytest.mark.parametrize("name", ["ingest.yml", "pattern.yml", "terrain.yml"])
def test_data_jobs_cannot_overlap_and_cannot_run_forever(name):
    d = load(name)
    assert d["concurrency"]["cancel-in-progress"] is False and d["concurrency"]["group"]
    for j in d["jobs"].values():
        assert 0 < j["timeout-minutes"] <= (350 if name == "terrain.yml" else 30)     # terrain stays up through the ski day (below)


def test_pattern_job_gets_no_database_credentials():
    text = (WF / "pattern.yml").read_text(encoding="utf-8")
    assert "SNOW_DB_URL" not in text and "SNOW_DB_" not in text
    assert "--only pattern" in text
    env = run_env("pattern.yml", "pattern")
    assert env["SNOW_STORAGE"] == "r2" and env["SNOW_R2_SECRET_ACCESS_KEY"] == "${{ secrets.SNOW_R2_SECRET_ACCESS_KEY }}"


@pytest.mark.parametrize("name", ["ingest.yml", "pattern.yml"])
def test_data_jobs_write_files_to_r2_and_no_longer_get_the_supabase_service_key(name):
    """The files moved to R2 (no egress fee), so nothing needs the all-powerful Supabase service-role key any more."""
    text = (WF / name).read_text(encoding="utf-8")
    assert "secrets.SNOW_SUPABASE_KEY" not in text
    env = run_env(name, name.split(".")[0])
    assert env["SNOW_R2_ENDPOINT"] == "${{ vars.SNOW_R2_ENDPOINT }}"                   # an address, not a secret
    assert env["SNOW_R2_ACCESS_KEY_ID"] == "${{ secrets.SNOW_R2_ACCESS_KEY_ID }}"


def test_ingest_job_configuration():
    env = run_env("ingest.yml", "ingest")
    assert env["SNOW_ROLE"] == "ingest" and env["SNOW_STORAGE"] == "r2" and env["SNOW_DB_SCHEMA"] == "snow"
    assert env["SNOW_DB_URL"] == "${{ secrets.SNOW_DB_URL }}" and "SNOW_SUPABASE_KEY" not in env
    assert env["SNOW_SUPABASE_URL"] == "${{ vars.SNOW_SUPABASE_URL }}"              # the project URL is not a secret
    run = " ".join(s.get("run", "") for s in steps_of(load("ingest.yml")))
    assert "app.ingest_once --fast --lenient" in run and '"$GITHUB_STEP_SUMMARY"' in run
    assert '${INGEST_STEPS:+--only "$INGEST_STEPS"}' in run


def test_the_data_job_reads_from_supabase_under_a_cap_per_run_and_per_month():
    """Supabase's free plan allows 5 GB of egress a month: the job's monthly budget plus the website's must stay under it."""
    from app.config import Settings
    env = load("ingest.yml")["jobs"]["ingest"]["env"]
    assert env["SNOW_EGRESS_PASS_CAP_MB"] == "${{ inputs.read_cap_mb || '60' }}"
    assert env["SNOW_EGRESS_BUDGET_MB"] == "${{ vars.SNOW_EGRESS_BUDGET_MB || '1500' }}"
    web = Settings.from_env({"SNOW_ROLE": "web"}).egress_budget_mb
    assert web + 1500 < 5000
    inputs = load("ingest.yml")["on"]["workflow_dispatch"]["inputs"]
    assert inputs["read_cap_mb"]["default"] == "60" and inputs["only"]["default"] == ""


@pytest.mark.parametrize("path", FILES, ids=lambda p: p.name)
def test_manual_inputs_never_reach_a_shell_line_directly(path):
    """`${{ inputs.x }}` inside `run:` is pasted into the script before it runs: a crafted value would run as code. Inputs go
    through `env:` and are quoted in the shell."""
    for s in steps_of(load(path.name)):
        assert "inputs." not in s.get("run", "") and "github.event.inputs" not in s.get("run", "")


# When each model's run is available on Open-Meteo, in hours after the run's start (measured on its meta files, 2026-12-11:
# `last_run_availability_time` minus `last_run_initialisation_time`), and the cycles it has (UTC hours). HRRR: its 48th hour.
MODEL_POSTS = {"GFS": ((0, 6, 12, 18), 6.7), "GEM": ((0, 12), 6.6), "IFS": ((0, 6, 12, 18), 7.2), "AIFS": ((0, 6, 12, 18), 8.4),
               "AIGEFS": ((0, 6, 12, 18), 8.6), "WeatherNext 2": ((0, 12), 10.2), "HRRR": ((0, 6, 12, 18), 2.5)}


def ingest_passes():
    """The ingest workflow's passes as hours since 00:00 UTC (fractional), sorted."""
    out = []
    for e in load("ingest.yml")["on"]["schedule"]:
        m, h, *rest = e["cron"].split()
        assert rest == ["*", "*", "*"] and m.isdigit() and h.isdigit(), "one fixed time a day per entry"
        out.append(int(h) + int(m) / 60)
    return sorted(out)


def test_cron_cadence():
    """Each pass costs database reads (Supabase's free plan: 5 GB of egress a month). GitHub's scheduler is late and drops runs, so
    the schedules are short on purpose: four weather passes a day, the pattern twice a day (the 00Z and 12Z GEFS cycles) and
    terrain four times a day. Doubling the entries was tried and does not make GitHub deliver more."""
    cron = lambda n: load(n)["on"]["schedule"][0]["cron"]
    assert len(ingest_passes()) == 4
    assert cron("pattern.yml") == "40 6,18 * * *"
    assert len(load("pattern.yml")["on"]["schedule"]) == 1                          # terrain: starters, see the test below
    assert cron("keepalive.yml").split()[2:] == ["1", "*", "*"]                      # monthly


@pytest.mark.parametrize("name", ["ingest.yml", "terrain.yml", "pattern.yml"])
def test_each_scheduled_run_is_titled_with_the_cron_entry_that_fired_it(name):
    """`github.event.schedule` is the only record of which entry made a run. As the run's title it shows in the Actions list and in
    the public runs API, which is how a late or dropped entry is measured."""
    assert load(name)["run-name"] == "${{ github.workflow }} ${{ github.event_name }} ${{ github.event.schedule }}"


def test_every_model_post_is_picked_up_after_it_lands_and_the_morning_run_soon():
    """The passes are timed to the posts: each run has a pass after it is available (never before: a pass before it would miss it)
    and within 4.5 hours; the 06Z run, ready for the Mountain morning, is picked up within 2.6."""
    passes = ingest_passes()
    for model, (cycles, lag) in MODEL_POSTS.items():
        for c in cycles:
            ready = (c + lag) % 24
            wait = min((p - ready) % 24 for p in passes)              # hours from the post to the next pass
            assert wait <= 4.5, f"{model} {c:02d}Z is ready at {ready:.2f}Z and waits {wait:.1f} h for a pass"
            if c == 6:
                assert wait <= 2.6, f"{model} 06Z should be picked up within 2.6 hours (it is the morning run)"


def test_terrain_job_polls_every_run_and_is_not_part_of_the_weather_job():
    from app import ingest_once
    assert "terrain" not in ingest_once.FAST and "terrain" in ingest_once.STEPS
    d = load("terrain.yml")
    text = (WF / "terrain.yml").read_text(encoding="utf-8")
    assert "--only terrain" in text and "--due" not in text and "SNOW_R2_" not in text and "SNOW_SUPABASE_KEY" not in text
    env = run_env("terrain.yml", "terrain")
    assert env["SNOW_ROLE"] == "ingest" and env["SNOW_DB_URL"] == "${{ secrets.SNOW_DB_URL }}"
    assert "terrain.yml" in (WF / "keepalive.yml").read_text(encoding="utf-8")


def test_ci_runs_on_push_and_pull_requests_with_postgres_and_no_secrets():
    d = load("ci.yml")
    assert set(d["on"]) == {"push", "pull_request"}
    job = d["jobs"]["test"]
    assert job["services"]["postgres"]["image"].startswith("postgres:") and "SNOW_TEST_PG_URL" in job["env"]
    assert "secrets." not in (WF / "ci.yml").read_text(encoding="utf-8")


@pytest.mark.parametrize("path", FILES, ids=lambda p: p.name)
def test_actions_are_pinned_to_a_version_and_python_matches_the_project(path):
    text = path.read_text(encoding="utf-8")
    for ref in re.findall(r"uses: (\S+)", text):
        assert re.search(r"@(v\d+|[0-9a-f]{40})$", ref), f"{ref} must be pinned to a major version or a commit"
        assert ref.startswith("actions/"), f"{ref}: use only GitHub's own actions (they run with the job's secrets)"
    wanted = (ROOT / ".python-version").read_text().strip()
    for v in re.findall(r'python-version: "([^"]+)"', text):
        assert v == wanted


def test_every_snow_variable_a_workflow_sets_is_one_the_app_reads():
    cfg = (ROOT / "app" / "config.py").read_text(encoding="utf-8")
    for path in FILES:
        for var in set(re.findall(r"\b(SNOW_[A-Z_]+)\b", path.read_text(encoding="utf-8"))):
            if var in ("SNOW_INGEST_ENABLED", "SNOW_TEST_PG_URL"):                    # read by GitHub / the tests, not the app
                continue
            assert var in cfg, f"{path.name} sets {var} but app/config.py never reads it"


def test_requirements_cover_what_the_data_jobs_import():
    req = (ROOT / "requirements.txt").read_text(encoding="utf-8") + (ROOT / "requirements-web.txt").read_text(encoding="utf-8")
    for pkg in ("eccodes", "cfgrib", "xarray", "pillow", "h5py", "psycopg", "scipy", "numpy", "requests"):
        assert re.search(rf"^{pkg}", req, re.I | re.M), f"{pkg} missing from the requirements the data jobs install"


def test_terrain_run_stays_up_through_the_ski_day_and_hands_over_before_the_job_limit():
    """GitHub drops and delays `schedule` runs (this repo's terrain got 3 of 13 in four days), so the cron entries are only starters: one
    run that lands at any hour polls at every :05 of the day and starts the next run itself before a hosted job's 6 h limit."""
    from app import terrain_hold
    d = load("terrain.yml")
    j = d["jobs"]["terrain"]
    assert terrain_hold.MAX_MIN < j["timeout-minutes"] < 360, "the loop must stop itself before the job is killed"
    text = (WF / "terrain.yml").read_text(encoding="utf-8")
    assert "--only terrain --hold" in text
    assert not any("--lenient" in s["run"] for s in j["steps"] if "run" in s)       # a broken feed must turn the run red
    run_steps = [s for s in j["steps"] if "run" in s]
    hand = [s for s in run_steps if "gh workflow run terrain.yml" in s["run"]]
    assert len(hand) == 1 and hand[0]["if"] == "always()", "a failed pass must still hand the day on"
    assert hand[0]["env"]["GH_TOKEN"] == "${{ github.token }}" and "secrets." not in hand[0]["run"]
    assert j["env"]["SNOW_EGRESS_PASS_CAP_MB"] == "60"
    # several starters through the morning, each at a fixed minute away from :00/:30 (GitHub's busiest), all UTC hours before the window
    crons = [e["cron"].split() for e in d["on"]["schedule"]]
    assert len(crons) >= 2 and all(m.isdigit() and int(m) not in (0, 30) for m, *_ in crons)
    hours = sorted(int(h) for _, hs, *_ in crons for h in hs.split(","))
    assert hours[0] <= 8 and len(hours) >= 6
