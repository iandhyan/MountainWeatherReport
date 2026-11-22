"""Postgres backend for the archive (Supabase or any Postgres). All SQL is shared with SQLite in `archive.py`.

    SNOW_DB_URL=postgresql://user:password@host:5432/dbname
    SNOW_DB_SCHEMA=snow                      (the schema the tables live in; supabase/schema.sql creates "snow")

Notes for Supabase: use the *pooler* connection string (IPv4; the direct host is IPv6-only on the free tier).
Transaction-mode pooling (port 6543) does not support server-side prepared statements, so auto-prepare is switched off, and it
does not honour startup options either, so the schema is applied by writing `"snow".table` into the SQL itself rather than by a
search_path setting. A web-only deployment connects with a read-only role and must not create tables: pass create_schema=False
(`open_archive` does this unless SNOW_ROLE=all); the schema is then applied once by an admin (supabase/schema.sql).
"""
from __future__ import annotations

import re
from contextlib import contextmanager

import psycopg
from psycopg_pool import ConnectionPool

from .archive import TABLES, ArchiveBase, schema_sql
from .egress import METER, rows_bytes
from .metrics import db_timer

_IDENT = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_TABLE_WORD = re.compile(r"\b(" + "|".join(TABLES) + r")\b")


def qualify(sql: str, schema: str | None) -> str:
    """Prefix every archive table name in `sql` with `"schema".` (no-op without a schema). The archive's SQL has no string
    literals, so a plain word match is safe."""
    return _TABLE_WORD.sub(rf'"{schema}".\1', sql) if schema else sql


def tables_exist(conn, schema: str | None) -> bool:
    """True when every archive table is already there (to_regclass answers NULL for a missing name or schema, never an error)."""
    for t in TABLES:
        name = f'"{schema}".{t}' if schema else t
        if conn.execute("SELECT to_regclass(%s)", (name,)).fetchone()[0] is None:
            return False
    return True


class PgArchive(ArchiveBase):
    def __init__(self, url: str, create_schema: bool = True, schema: str | None = None, max_size: int = 4):
        if schema is not None and not _IDENT.match(schema):
            raise ValueError(f"bad schema name {schema!r}")
        self.schema = schema
        if create_schema:
            with psycopg.connect(url, autocommit=True, connect_timeout=15) as c:
                if not tables_exist(c, schema):               # a restricted role may not create anything, and need not if an admin did
                    if schema:
                        c.execute(f'CREATE SCHEMA IF NOT EXISTS "{schema}"')
                    c.execute(qualify(schema_sql("postgres"), schema))
        self._pool = ConnectionPool(url, min_size=1, max_size=max_size, kwargs={"prepare_threshold": None, "connect_timeout": 15},
                                    open=True, timeout=30)

    def _t(self, sql: str) -> str:
        return qualify(sql.replace("?", "%s"), self.schema)      # archive.py SQL contains no literal '?' or '%'

    @contextmanager
    def _tx(self):
        with self._pool.connection() as conn:     # commits when the block ends, rolls back if it raises
            with conn.cursor() as cur:
                def run(sql: str, params: tuple = ()) -> int:
                    cur.execute(self._t(sql), params)
                    return cur.rowcount
                yield run

    def _q(self, sql: str, params: tuple = ()) -> list[tuple]:
        with db_timer(), self._pool.connection() as conn:
            with conn.cursor() as cur:
                cur.execute(self._t(sql), params)
                rows = cur.fetchall()
        METER.add("db", rows_bytes(rows))           # what Supabase counts as egress: every byte that comes back
        return rows

    def _before_big_read(self) -> None:
        METER.check()                                # raises EgressPaused when the read budget is spent

    def insert_many(self, sql: str, rows: list[tuple]) -> int:
        """Many inserts in one round trip (pipeline) and one transaction; -> rows actually inserted."""
        if not rows:
            return 0
        with self._pool.connection() as conn:
            with conn.cursor() as cur:
                cur.executemany(self._t(sql), rows)
                return max(cur.rowcount, 0)

    def storage_bytes(self) -> int:
        return int(self._q("SELECT pg_database_size(current_database())")[0][0])

    def close(self) -> None:
        self._pool.close()

