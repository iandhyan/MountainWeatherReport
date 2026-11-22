from pathlib import Path

import pytest

from app.config import Settings, load_dotenv


def test_defaults_match_original_local_behaviour():
    s = Settings.from_env({})
    assert (s.role, s.offline, s.poll, s.radar, s.snotel, s.hrrr, s.pattern) == ("all", False, True, True, True, True, True)
    assert s.archive_path.name == "archive.db" and s.archive_path.parent.name == "data"
    assert s.contact == ""


def test_individual_switches():
    s = Settings.from_env({"SNOW_RADAR": "0", "SNOW_PATTERN": "0"})
    assert not s.radar and not s.pattern and s.snotel and s.hrrr and s.poll


def test_poll_off_disables_pollers_but_not_radar():
    # matches the original main.py: radar was gated only by OFFLINE and SNOW_RADAR
    s = Settings.from_env({"SNOW_POLL": "0"})
    assert not s.poll and not s.snotel and not s.hrrr and not s.pattern and s.radar


def test_offline_disables_everything():
    s = Settings.from_env({"SNOW_OFFLINE": "1"})
    assert s.offline and not (s.poll or s.radar or s.snotel or s.hrrr or s.pattern)


def test_web_role_never_touches_the_network():
    s = Settings.from_env({"SNOW_ROLE": "web"})
    assert s.role == "web" and s.offline and not (s.poll or s.radar or s.snotel or s.hrrr or s.pattern)


def test_bad_role_rejected():
    with pytest.raises(ValueError):
        Settings.from_env({"SNOW_ROLE": "bogus"})


def test_archive_path_and_contact():
    s = Settings.from_env({"SNOW_ARCHIVE": "x/y.db", "SNOW_CONTACT": " me@example.com "})
    assert s.archive_path == Path("x/y.db") and s.contact == "me@example.com"


def test_database_and_retention_settings():
    s = Settings.from_env({})
    assert (s.db_url, s.db_schema, s.retention_days, s.rollup_days) == ("", "", 0, 0)
    s = Settings.from_env({"SNOW_DB_URL": " postgresql://u:p@h:5432/d ", "SNOW_DB_SCHEMA": "snow",
                           "SNOW_RETENTION_DAYS": "14", "SNOW_ROLLUP_DAYS": "90.5"})
    assert (s.db_url, s.db_schema, s.retention_days, s.rollup_days) == ("postgresql://u:p@h:5432/d", "snow", 14, 90.5)


@pytest.mark.parametrize("name,val", [("SNOW_RETENTION_DAYS", "two weeks"), ("SNOW_ROLLUP_DAYS", "-1")])
def test_bad_retention_rejected(name, val):
    with pytest.raises(ValueError):
        Settings.from_env({name: val})


def test_open_archive_picks_the_backend(tmp_path):
    from app.archive import Archive, open_archive
    s = Settings.from_env({"SNOW_ARCHIVE": str(tmp_path / "x.db")})
    assert isinstance(open_archive(s), Archive)


def test_dotenv_does_not_override_real_environment(tmp_path, monkeypatch):
    f = tmp_path / ".env"
    f.write_text("# comment\nSNOW_TEST_A=from_file\nSNOW_TEST_B='quoted'\n\nnoequals\n", encoding="utf-8")
    monkeypatch.setenv("SNOW_TEST_A", "from_env")
    monkeypatch.delenv("SNOW_TEST_B", raising=False)
    load_dotenv(f)
    import os
    assert os.environ["SNOW_TEST_A"] == "from_env"
    assert os.environ["SNOW_TEST_B"] == "quoted"
    monkeypatch.delenv("SNOW_TEST_B")


def test_dotenv_missing_file_is_fine(tmp_path):
    load_dotenv(tmp_path / "nope.env")


def test_model_performance_settings():
    s = Settings.from_env({})
    assert (s.verify_days, s.verify_stations, s.obs_day_shift, s.station_keep_days) == (200, 3, 0, 2)
    s = Settings.from_env({"SNOW_VERIFY_DAYS": "30", "SNOW_VERIFY_STATIONS_PER_RESORT": "0", "SNOW_OBS_DAY_SHIFT": "-1", "SNOW_STATION_KEEP_DAYS": "5"})
    assert (s.verify_days, s.verify_stations, s.obs_day_shift, s.station_keep_days) == (30, 0, -1, 5)


@pytest.mark.parametrize("name,val", [("SNOW_OBS_DAY_SHIFT", "2"), ("SNOW_OBS_DAY_SHIFT", "x"), ("SNOW_VERIFY_DAYS", "-1")])
def test_bad_model_performance_settings_rejected(name, val):
    with pytest.raises(ValueError):
        Settings.from_env({name: val})
