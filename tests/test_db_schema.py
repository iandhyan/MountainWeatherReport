"""supabase/schema.sql is generated and in sync; the two roles can do exactly what they should (checked on a real Postgres)."""
import os
import re
import uuid
from pathlib import Path

import pytest

from app import db_schema as D
from app.archive import TABLES, schema_sql
from app.archive_pg import qualify

ROOT = Path(__file__).resolve().parent.parent
PG_URL = os.environ.get("SNOW_TEST_PG_URL", "")
needs_pg = pytest.mark.skipif(not PG_URL, reason="SNOW_TEST_PG_URL not set")


# ---------- no database needed ----------
def test_committed_schema_matches_the_generator():
    assert (ROOT / "supabase" / "schema.sql").read_text(encoding="utf-8") == D.supabase_sql(), \
        "supabase/schema.sql is stale: run  python -m app.db_schema > supabase/schema.sql"


def test_table_list_matches_the_ddl():
    assert set(re.findall(r"CREATE TABLE IF NOT EXISTS (\w+)", schema_sql("postgres"))) == set(TABLES)


def test_every_table_gets_rls_and_both_policies():
    s = D.supabase_sql()
    for t in TABLES:
        assert f"ALTER TABLE snow.{t} ENABLE ROW LEVEL SECURITY" in s
        assert re.search(rf"CREATE POLICY web_read ON snow\.{t} FOR SELECT TO web_ro", s)
        assert re.search(rf"CREATE POLICY ingest_all ON snow\.{t} FOR ALL TO snow_ingest", s)
    assert "snow.public" not in s and "CREATE TABLE IF NOT EXISTS snapshots" not in s       # nothing unqualified, nothing in public


def test_the_web_role_is_never_granted_a_write_privilege():
    s = D.supabase_sql()
    grants = re.findall(r"GRANT ([A-Z, ]+) ON ALL TABLES IN SCHEMA snow TO web_ro;", s)
    assert grants == ["SELECT"]
    assert "web_ro" not in "".join(re.findall(r"GRANT (?:SELECT, INSERT[^;]*);", s))


def test_bucket_name_is_validated_and_used():
    assert "INSERT INTO storage.buckets (id, name, public) VALUES ('demo-bucket', 'demo-bucket', false)" in D.supabase_sql("demo-bucket")
    assert "public = true" not in D.supabase_sql() and "SET public = false" in D.supabase_sql()       # never public; re-applying closes it
    for bad in ("Up", "a b", "x'; DROP TABLE y;--", "ab", ""):
        with pytest.raises(ValueError):
            D.supabase_sql(bad)


def test_qualify():
    assert qualify("SELECT * FROM snapshots WHERE model=%s", "snow") == 'SELECT * FROM "snow".snapshots WHERE model=%s'
    assert qualify("SELECT 1 FROM kv", None) == "SELECT 1 FROM kv"
    q = qualify("DELETE FROM snapshots WHERE init_utc < %s AND init_utc < (SELECT MAX(s2.init_utc) FROM snapshots s2 WHERE s2.model = snapshots.model)", "snow")
    assert q.count('"snow".snapshots') == 3 and "s2.model" in q
    assert qualify("SELECT observed, obs_x, idx_snap_init FROM obs", "s") == 'SELECT observed, obs_x, idx_snap_init FROM "s".obs'


def test_role_url():
    assert D.role_url("postgresql://postgres.abcd1234:adminpw@aws-0.pooler.supabase.com:6543/postgres", "web_ro", "p w/d") == \
        "postgresql://web_ro.abcd1234:p%20w%2Fd@aws-0.pooler.supabase.com:6543/postgres"
    assert D.role_url("postgresql://postgres:x@127.0.0.1:5432/db?sslmode=require", "snow_ingest", "k") == \
        "postgresql://snow_ingest:k@127.0.0.1:5432/db?sslmode=require"
    assert D.role_url("postgresql://postgres:x@[::1]:5432/db", "snow_ingest", "k").startswith("postgresql://snow_ingest:k@[::1]:5432/")


def test_cli_prints_the_script_and_validates_its_flags(capsys):
    assert D.main([]) == 0 and capsys.readouterr().out == D.supabase_sql()
    with pytest.raises(SystemExit):
        D.main(["--set-passwords"])


# ---------- a real Postgres ----------
@pytest.fixture
def db():
    """A fresh database; yields (admin url to it, helper to run admin SQL)."""
    import psycopg
    name = "t_" + uuid.uuid4().hex[:10]
    with psycopg.connect(PG_URL, autocommit=True) as c:
        c.execute(f'CREATE DATABASE "{name}"')
    base = PG_URL.rsplit("/", 1)[0]
    url = f"{base}/{name}"

    def admin(sql, params=None):
        with psycopg.connect(url, autocommit=True) as c:
            cur = c.execute(sql, params)
            return cur.fetchall() if cur.description else None
    yield url, admin
    with psycopg.connect(PG_URL, autocommit=True) as c:
        c.execute(f'DROP DATABASE "{name}" WITH (FORCE)')


def archives(url, urls):
    from app.archive_pg import PgArchive
    return (PgArchive(urls[D.INGEST_ROLE], create_schema=False, schema="snow"),
            PgArchive(urls[D.WEB_ROLE], create_schema=False, schema="snow"))


@needs_pg
def test_ingest_role_can_do_the_whole_job_and_the_web_role_can_only_read(db):
    import psycopg
    from tests.test_archive_backends import p, row
    url, admin = db
    urls = D.apply(url, set_passwords=True)
    ing, web = archives(url, urls)
    try:
        # everything the ingest job does
        assert ing.put_points("m", "k1", 100, {"x": p()}) == 1
        ing.hrrr_put("r1", 100, {"a": {"v": 1}})
        ing.obs_put([("s", "2026-11-01", "SNWD", 1)])
        ing.kv_set("a", 1)
        ing.kv_put_once("b", 2)
        ing.log("forecast", "x", 200)
        ing.rollup_put([row("2026-11-01")])
        ing.insert_many("INSERT INTO kv (key, value, ts) VALUES (?,?,?) ON CONFLICT DO NOTHING", [("c", "3", 1.0), ("c", "4", 1.0)])
        assert ing.kv_get("c") == 3
        assert ing.prune(14)["request_log"] == 0
        assert ing.summary()["rows"] == 1
        # the web tier reads all of it (RLS policy lets it through)
        assert web.stored_points("m", "k1") == {"x"} and web.kv_get("a") == 1 and web.hrrr_latest("a")[0] == "r1"
        assert web.obs_summary()["rows"] == 1 and web.rollup_series("winter-park")[0]["day"] == "2026-11-01"
        assert web.usage()["forecast"] == 1 and web.recent(1)[0]["label"] == "x" and web.summary()["file_bytes"] > 0
        # ...and can change nothing
        attempts = [lambda: web.put_points("m", "k2", 1, {"x": p()}), lambda: web.kv_set("a", 2), lambda: web.log("x"),
                    lambda: web.prune(14), lambda: web.rollup_put([row("2026-11-02")]), lambda: web.obs_put([("s", "d", "e", 1)]),
                    lambda: web.hrrr_put("r2", 1, {"a": {}}), lambda: web._w("DELETE FROM snapshots"),
                    lambda: web._w("DROP TABLE snapshots"), lambda: web._w("CREATE TABLE snow.evil (x int)")]
        for a in attempts:
            with pytest.raises(psycopg.errors.InsufficientPrivilege):
                a()
        assert web.summary()["rows"] == 1 and web.kv_get("a") == 1                          # nothing happened
        # the ingest role cannot create or drop tables either
        for sql in ("DROP TABLE snapshots", "CREATE TABLE snow.evil (x int)", "ALTER TABLE snapshots ADD COLUMN z int"):
            with pytest.raises(psycopg.errors.InsufficientPrivilege):
                ing._w(sql)
    finally:
        ing.close()
        web.close()


@needs_pg
def test_a_pooler_style_connection_without_schema_still_finds_the_tables(db):
    """The roles carry a default search_path, so a client that sends no schema setting works too."""
    import psycopg
    url, admin = db
    urls = D.apply(url, set_passwords=True)
    with psycopg.connect(urls[D.WEB_ROLE], autocommit=True) as c:
        assert c.execute("SELECT count(*) FROM snapshots").fetchone() == (0,)
        assert c.execute("SHOW search_path").fetchone()[0].replace('"', "") == "snow, public"


@needs_pg
def test_supabase_api_roles_get_nothing(db):
    import psycopg
    url, admin = db
    admin("DO $$ BEGIN IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname='anon') THEN CREATE ROLE anon NOLOGIN; END IF; "
          "IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname='authenticated') THEN CREATE ROLE authenticated NOLOGIN; END IF; END $$")
    admin("GRANT USAGE ON SCHEMA public TO anon, authenticated")
    D.apply(url)                                    # created AFTER the API roles exist, so the REVOKE branch runs
    for role in ("anon", "authenticated"):
        with psycopg.connect(url, autocommit=True) as c:
            c.execute(f"SET ROLE {role}")
            for q in ("SELECT * FROM snow.snapshots", "SELECT * FROM snow.kv", "INSERT INTO snow.kv VALUES ('a','b',1)"):
                with pytest.raises(psycopg.errors.InsufficientPrivilege):
                    c.execute(q)


@needs_pg
def test_a_role_with_grants_but_no_policy_would_see_nothing__rls_is_really_on(db):
    import psycopg
    url, admin = db
    D.apply(url)
    admin("INSERT INTO snow.kv VALUES ('k','1',1)")
    admin("DO $$ BEGIN IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname='nopolicy') THEN CREATE ROLE nopolicy NOLOGIN; END IF; END $$")
    admin("GRANT USAGE ON SCHEMA snow TO nopolicy; GRANT SELECT ON snow.kv TO nopolicy")
    with psycopg.connect(url, autocommit=True) as c:
        c.execute("SET ROLE nopolicy")
        assert c.execute("SELECT count(*) FROM snow.kv").fetchone() == (0,)                 # RLS hides the row from a policy-less role
    with psycopg.connect(url, autocommit=True) as c:
        c.execute("SET ROLE web_ro")
        assert c.execute("SELECT count(*) FROM snow.kv").fetchone() == (1,)


@needs_pg
def test_applying_twice_is_safe_and_set_passwords_rotates_the_secret(db):
    import psycopg
    url, admin = db
    first = D.apply(url, set_passwords=True)
    again = D.apply(url, set_passwords=True)
    D.apply(url)                                                                              # no passwords: nothing rotates
    assert first[D.WEB_ROLE] != again[D.WEB_ROLE]
    with pytest.raises(psycopg.OperationalError):
        psycopg.connect(first[D.WEB_ROLE], connect_timeout=5)
    psycopg.connect(again[D.WEB_ROLE], connect_timeout=5).close()
    assert admin("SELECT count(*) FROM pg_policies WHERE schemaname='snow'") == [(len(TABLES) * 2,)]     # no duplicate policies


@needs_pg
def test_roles_cannot_log_in_until_given_a_password(db):
    import psycopg
    url, _ = db
    D.apply(url)
    base = url.split("@", 1)[1]
    with pytest.raises(psycopg.OperationalError):
        psycopg.connect(f"postgresql://{D.WEB_ROLE}:guess@{base}", connect_timeout=5)


@needs_pg
@pytest.mark.parametrize("with_limit_column", [True, False])
def test_bucket_step_runs_where_storage_exists_and_tolerates_older_schemas(db, with_limit_column):
    url, admin = db
    admin("CREATE SCHEMA storage")
    admin("CREATE TABLE storage.buckets (id text PRIMARY KEY, name text, public boolean DEFAULT false"
          + (", file_size_limit bigint" if with_limit_column else "") + ")")
    admin("INSERT INTO storage.buckets (id, name, public) VALUES ('snow-public', 'snow-public', true)")      # exists and is public
    D.apply(url)
    D.apply(url)
    rows = admin("SELECT id, public" + (", file_size_limit" if with_limit_column else "") + " FROM storage.buckets")
    assert rows == [("snow-public", False, D.BUCKET_LIMIT_BYTES)] if with_limit_column else rows == [("snow-public", False)]


@needs_pg
def test_no_storage_schema_is_fine(db):
    url, admin = db
    D.apply(url)
    assert admin("SELECT to_regclass('storage.buckets')") == [(None,)]


@needs_pg
def test_the_all_in_one_app_starts_on_the_restricted_role_when_an_admin_made_the_tables(db):
    """A self-hoster on Supabase runs SNOW_ROLE=all with the snow_ingest role: it must not try to create tables that exist."""
    from app.archive import open_archive
    from app.archive_pg import PgArchive, tables_exist
    from app.config import Settings
    url, admin = db
    urls = D.apply(url, set_passwords=True)
    s = Settings.from_env({"SNOW_ROLE": "all", "SNOW_DB_URL": urls[D.INGEST_ROLE], "SNOW_DB_SCHEMA": "snow"})
    a = open_archive(s)                                    # create_schema=True for role all: no CREATE is attempted, so no permission error
    try:
        assert a.put_points("m", "k", 1, {"x": {"hourly": {"time": ["2026-11-16T00:00"]}}}) == 1
    finally:
        a.close()
    import psycopg
    with psycopg.connect(urls[D.INGEST_ROLE]) as c:
        assert tables_exist(c, "snow") and not tables_exist(c, "nosuch")


@needs_pg
def test_missing_tables_are_created_by_an_owner_but_a_restricted_role_cannot(db):
    import psycopg
    from app.archive_pg import PgArchive
    url, admin = db
    a = PgArchive(url, create_schema=True, schema="fresh")                  # an owner: creates the schema and tables
    a.put_points("m", "k", 1, {"x": {"hourly": {"time": ["2026-11-16T00:00"]}}})
    a.close()
    urls = D.apply(url, set_passwords=True)                               # roles exist, but only schema "snow" is theirs
    with pytest.raises(psycopg.errors.InsufficientPrivilege):
        PgArchive(urls[D.INGEST_ROLE], create_schema=True, schema="other")
