"""Write-once forecast archive. SQLite by default (stdlib only); Postgres (e.g. Supabase) via app/archive_pg.py.

Every ensemble run is stored exactly once, under the run's own identity, and is never
updated. Nothing in the app asks the forecast API for a run that is already stored. Because
each run is kept, forecasts can be compared run over run. The only deletion is the optional
retention prune (`prune`), which drops old runs but never the newest run of a model.

    snapshots(model, run_key, point_id)  primary key, insert-if-absent only
      run_key  = run initialisation times from Open-Meteo's meta files
                 ECMWF: "<init>"           GFS: "<gefs025 init>-<gefs05 init>"   (unix seconds)
      init_utc = the run's cycle time (ECMWF init / GEFS 0.25 init)
    rollup_daily(day, point_id, span)    compact per-day summary that outlives pruned runs (app/rollup.py)

All SQL lives in `ArchiveBase` and is written once, in the subset that SQLite and Postgres share (`?` placeholders;
the Postgres backend rewrites them). A backend only supplies a connection, a transaction and its column types.
"""
from __future__ import annotations

import json
import sqlite3
import threading
import time
import zlib
from collections.abc import Mapping
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

LOG_KEEP_DAYS = 7
TABLES = ("snapshots", "request_log", "hrrr", "obs", "kv", "rollup_daily")

_TYPES = {
    "sqlite": {"blob": "BLOB", "real": "REAL", "int": "INTEGER", "pk": "INTEGER PRIMARY KEY AUTOINCREMENT"},
    "postgres": {"blob": "BYTEA", "real": "DOUBLE PRECISION", "int": "BIGINT",
                 "pk": "BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY"},
}

_SCHEMA = """
CREATE TABLE IF NOT EXISTS snapshots (
    model TEXT NOT NULL, run_key TEXT NOT NULL, point_id TEXT NOT NULL,
    init_utc {int} NOT NULL, fetched_at {real} NOT NULL,
    elevation {real}, grid_lat {real}, grid_lon {real}, payload {blob} NOT NULL,
    PRIMARY KEY (model, run_key, point_id)
);
CREATE INDEX IF NOT EXISTS idx_snap_init ON snapshots (model, init_utc);
CREATE TABLE IF NOT EXISTS request_log (
    id {pk}, ts {real} NOT NULL, kind TEXT NOT NULL,
    label TEXT, status {int}, detail TEXT
);
CREATE INDEX IF NOT EXISTS idx_log_ts ON request_log (ts);
CREATE TABLE IF NOT EXISTS hrrr (
    run_key TEXT NOT NULL, point_id TEXT NOT NULL, init_utc {int} NOT NULL, fetched_at {real} NOT NULL, payload {blob} NOT NULL,
    PRIMARY KEY (run_key, point_id)
);
CREATE TABLE IF NOT EXISTS obs (
    station TEXT NOT NULL, date TEXT NOT NULL, element TEXT NOT NULL, value {real} NOT NULL, fetched_at {real} NOT NULL,
    PRIMARY KEY (station, date, element)
);
CREATE TABLE IF NOT EXISTS kv (key TEXT PRIMARY KEY, value TEXT NOT NULL, ts {real} NOT NULL);
CREATE TABLE IF NOT EXISTS rollup_daily (
    day TEXT NOT NULL, point_id TEXT NOT NULL, span TEXT NOT NULL,
    state_t {real} NOT NULL, init_utc {int} NOT NULL, horizon {int} NOT NULL, n_members {int} NOT NULL,
    p10 {real}, p50 {real}, p90 {real}, mean {real}, p_total_ge {real},
    PRIMARY KEY (day, point_id, span)
);
"""


def schema_sql(dialect: str) -> str:
    """The CREATE statements for one dialect ('sqlite' or 'postgres')."""
    return _SCHEMA.format(**_TYPES[dialect]).strip() + "\n"


def _pack(p: dict) -> bytes:
    return zlib.compress(json.dumps(p, separators=(",", ":")).encode(), 6)


def _unpack(b) -> dict:
    return json.loads(zlib.decompress(bytes(b)))


class LazyRun(Mapping):
    """One stored run as {point_id: payload} that keeps the payloads compressed and decodes a point only when asked for it.
    A decoded payload is ~30x the size of its compressed form (Python floats), so a dataset built from all models at once
    peaks at hundreds of MB if everything is decoded up front. Nothing is cached: each access decodes again."""

    def __init__(self, blobs: dict[str, bytes]):
        self._blobs = blobs

    def __getitem__(self, point_id: str) -> dict:
        return _unpack(self._blobs[point_id])

    def __iter__(self):
        return iter(self._blobs)

    def __len__(self) -> int:
        return len(self._blobs)


class ArchiveBase:
    """Every archive method. Subclasses provide `_tx()` (a write transaction) and `_q()` (a read)."""

    # ---- backend hooks ----
    @contextmanager
    def _tx(self):
        """Yield run(sql, params) -> rowcount; commit when the block ends, roll back if it raises."""
        raise NotImplementedError
        yield  # pragma: no cover

    def _q(self, sql: str, params: tuple = ()) -> list[tuple]:
        raise NotImplementedError

    def storage_bytes(self) -> int:
        """Size of the whole store (file or database)."""
        raise NotImplementedError

    def _w(self, sql: str, params: tuple = ()) -> int:
        with self._tx() as run:
            return run(sql, params)

    def insert_many(self, sql: str, rows: list[tuple]) -> int:
        """Run one INSERT for each row in a single transaction; -> rows actually inserted (conflicts ignored by the SQL)."""
        with self._tx() as run:
            return sum(max(run(sql, r), 0) for r in rows)

    # ---- snapshots (write-once) ----
    def put_points(self, model: str, run_key: str, init_utc: int, payloads: dict[str, dict]) -> int:
        """Store payloads for one run. Existing (model, run_key, point) rows are kept as they are.
        Returns the number of rows actually inserted."""
        now = time.time()
        added = 0
        with self._tx() as run:
            for pid, p in payloads.items():
                added += run(
                    "INSERT INTO snapshots (model, run_key, point_id, init_utc, fetched_at, elevation, grid_lat, grid_lon, payload)"
                    " VALUES (?,?,?,?,?,?,?,?,?) ON CONFLICT DO NOTHING",
                    (model, run_key, pid, int(init_utc), now, p.get("elevation"), p.get("latitude"), p.get("longitude"), _pack(p)))
        self.__dict__.pop("_runs_cache", None)
        return added

    def stored_points(self, model: str, run_key: str) -> set[str]:
        rows = self._q("SELECT point_id FROM snapshots WHERE model=? AND run_key=?", (model, run_key))
        return {r[0] for r in rows}

    def get_run(self, model: str, run_key: str) -> dict[str, dict]:
        rows = self._q("SELECT point_id, payload FROM snapshots WHERE model=? AND run_key=?", (model, run_key))
        return {pid: _unpack(b) for pid, b in rows}

    def get_run_lazy(self, model: str, run_key: str) -> LazyRun:
        """Like get_run, but the payloads stay compressed until each is read (see LazyRun): for building a dataset."""
        rows = self._q("SELECT point_id, payload FROM snapshots WHERE model=? AND run_key=?", (model, run_key))
        return LazyRun({pid: bytes(b) for pid, b in rows})

    runs_ttl = 0.0        # seconds a runs() answer may be reused; a web-only process sets it (another process writes the runs)

    def runs(self, model: str) -> list[dict]:
        """All stored runs of a model, oldest first."""
        cache = self.__dict__.setdefault("_runs_cache", {})
        hit = cache.get(model)
        if hit is not None and self.runs_ttl and time.monotonic() - hit[0] < self.runs_ttl:
            return [dict(r) for r in hit[1]]
        rows = self._q("SELECT run_key, init_utc, MIN(fetched_at), COUNT(*) FROM snapshots WHERE model=? "
                       "GROUP BY run_key, init_utc ORDER BY init_utc", (model,))
        out = [{"run_key": r[0], "init_utc": int(r[1]), "fetched_at": float(r[2]), "points": int(r[3])} for r in rows]
        if self.runs_ttl:
            cache[model] = (time.monotonic(), out)
        return [dict(r) for r in out]

    def summary(self) -> dict:
        n, size, first, last = self._q(
            "SELECT COUNT(*), COALESCE(SUM(LENGTH(payload)),0), MIN(init_utc), MAX(init_utc) FROM snapshots")[0]
        by_model = self._q("SELECT model, COUNT(DISTINCT run_key) FROM snapshots GROUP BY model")
        return {"rows": int(n), "bytes": int(size), "first_init": first, "last_init": last,
                "runs": {m: int(c) for m, c in by_model}, "file_bytes": self.storage_bytes()}

    # ---- request log ----
    def log(self, kind: str, label: str = "", status: int | None = None, detail: str = "") -> None:
        self._w("INSERT INTO request_log (ts, kind, label, status, detail) VALUES (?,?,?,?,?)",
                (time.time(), kind, label, status, detail[:300]))

    def usage(self, hours: float = 24.0) -> dict:
        since = time.time() - hours * 3600
        c = dict(self._q("SELECT kind, COUNT(*) FROM request_log WHERE ts>=? GROUP BY kind", (since,)))
        t = dict(self._q("SELECT kind, COUNT(*) FROM request_log GROUP BY kind"))
        return {"window_hours": hours, "forecast": c.get("forecast", 0), "meta": c.get("meta", 0), "snotel": c.get("snotel", 0), "error": c.get("error", 0),
                "total_forecast": t.get("forecast", 0), "total_meta": t.get("meta", 0), "total_error": t.get("error", 0)}

    def recent(self, n: int = 12) -> list[dict]:
        rows = self._q("SELECT ts, kind, label, status, detail FROM request_log ORDER BY id DESC LIMIT ?", (n,))
        return [{"ts": r[0], "kind": r[1], "label": r[2], "status": r[3], "detail": r[4]} for r in rows]

    # ---- HRRR short-range snowfall (write-once, one row per run and point) ----
    def hrrr_put(self, run_key: str, init_utc: int, payloads: dict[str, dict]) -> int:
        now, added = time.time(), 0
        with self._tx() as run:
            for pid, p in payloads.items():
                added += run("INSERT INTO hrrr (run_key, point_id, init_utc, fetched_at, payload) VALUES (?,?,?,?,?)"
                             " ON CONFLICT DO NOTHING", (run_key, pid, int(init_utc), now, _pack(p)))
        return added

    def hrrr_points(self, run_key: str) -> set[str]:
        return {r[0] for r in self._q("SELECT point_id FROM hrrr WHERE run_key=?", (run_key,))}

    def hrrr_latest(self, point_id: str):
        """-> (run_key, init_utc, fetched_at, payload) of the newest stored run for a point, or None."""
        rows = self._q("SELECT run_key, init_utc, fetched_at, payload FROM hrrr WHERE point_id=? ORDER BY init_utc DESC LIMIT 1",
                       (point_id,))
        if not rows:
            return None
        r = rows[0]
        return (r[0], int(r[1]), float(r[2]), _unpack(r[3]))

    def hrrr_summary(self) -> dict:
        n, first, last = self._q("SELECT COUNT(DISTINCT run_key), MIN(init_utc), MAX(init_utc) FROM hrrr")[0]
        return {"runs": int(n), "first_init": first, "last_init": last}

    # ---- observations (one row per station, date and element; a stored day is never fetched again) ----
    def obs_put(self, rows: list[tuple]) -> int:
        """rows: (station, date 'YYYY-MM-DD', element, value). Existing rows are kept."""
        now, added = time.time(), 0
        with self._tx() as run:
            for st, d, el, v in rows:
                added += run("INSERT INTO obs (station, date, element, value, fetched_at) VALUES (?,?,?,?,?)"
                             " ON CONFLICT DO NOTHING", (st, d, el, float(v), now))
        return added

    def obs_dates(self, station: str) -> set[str]:
        return {r[0] for r in self._q("SELECT DISTINCT date FROM obs WHERE station=?", (station,))}

    def obs_series(self, station: str, since: str = "0000-00-00") -> dict[str, dict[str, float]]:
        out: dict[str, dict[str, float]] = {}
        for d, el, v in self._q("SELECT date, element, value FROM obs WHERE station=? AND date>=? ORDER BY date", (station, since)):
            out.setdefault(d, {})[el] = v
        return out

    def obs_summary(self) -> dict:
        n, st, first, last = self._q("SELECT COUNT(*), COUNT(DISTINCT station), MIN(date), MAX(date) FROM obs")[0]
        return {"rows": int(n), "stations": int(st), "first": first, "last": last}

    # ---- small key/value (progress markers, one-time checks) ----
    def kv_get(self, key: str):
        rows = self._q("SELECT value FROM kv WHERE key=?", (key,))
        return json.loads(rows[0][0]) if rows else None

    def kv_set(self, key: str, value) -> None:
        """Overwrite a progress marker (used only for 'fetched through' dates, never for forecast or observation data)."""
        self._w("INSERT INTO kv (key, value, ts) VALUES (?,?,?) ON CONFLICT (key) DO UPDATE SET value=excluded.value, ts=excluded.ts",
                (key, json.dumps(value), time.time()))

    def kv_put_once(self, key: str, value) -> None:
        self._w("INSERT INTO kv (key, value, ts) VALUES (?,?,?) ON CONFLICT DO NOTHING", (key, json.dumps(value), time.time()))

    # ---- daily rollups (compact history that outlives pruned runs) ----
    _ROLLUP_COLS = ("day", "point_id", "span", "state_t", "init_utc", "horizon", "n_members", "p10", "p50", "p90", "mean", "p_total_ge")

    def rollup_put(self, rows: list[dict]) -> int:
        """Insert or replace rollup rows (a day is re-summarised while newer forecast states land on it)."""
        cols = self._ROLLUP_COLS
        sql = (f"INSERT INTO rollup_daily ({', '.join(cols)}) VALUES ({','.join('?' * len(cols))}) "
               f"ON CONFLICT (day, point_id, span) DO UPDATE SET " + ", ".join(f"{c}=excluded.{c}" for c in cols[3:]))
        with self._tx() as run:
            for r in rows:
                run(sql, tuple(r.get(c) for c in cols))
        return len(rows)

    def rollup_state_times(self) -> dict[str, float]:
        """day -> state_t of the forecast state each stored day was summarised from."""
        return {d: float(t) for d, t in self._q("SELECT day, MAX(state_t) FROM rollup_daily GROUP BY day")}

    def rollup_series(self, point_id: str, span: str = "full", since: str = "0000-00-00") -> list[dict]:
        rows = self._q("SELECT day, state_t, init_utc, horizon, n_members, p10, p50, p90, mean, p_total_ge FROM rollup_daily "
                       "WHERE point_id=? AND span=? AND day>=? ORDER BY day", (point_id, span, since))
        keys = ("day", "state_t", "init_utc", "horizon", "n_members", "p10", "p50", "p90", "mean", "p_total_ge")
        return [dict(zip(keys, r)) for r in rows]

    # ---- retention ----
    def prune(self, retention_days: float = 0, rollup_days: float = 0, now: float | None = None) -> dict:
        """Drop runs older than `retention_days` (0 = keep everything) and rollups older than `rollup_days` (0 = keep).
        The newest run of each model (and the newest HRRR run) is always kept, however old, so a long ingest outage never
        leaves nothing to serve. Observations are tiny and kept. Request-log rows older than a week are always dropped."""
        now = time.time() if now is None else now
        out = {"snapshots": 0, "hrrr": 0, "rollup": 0, "request_log": 0}
        with self._tx() as run:
            if retention_days > 0:
                cut = int(now - retention_days * 86400)
                out["snapshots"] = run("DELETE FROM snapshots WHERE init_utc < ? AND init_utc < "
                                       "(SELECT MAX(s2.init_utc) FROM snapshots s2 WHERE s2.model = snapshots.model)", (cut,))
                out["hrrr"] = run("DELETE FROM hrrr WHERE init_utc < ? AND init_utc < (SELECT MAX(h2.init_utc) FROM hrrr h2)", (cut,))
            if rollup_days > 0:
                day = datetime.fromtimestamp(now - rollup_days * 86400, timezone.utc).date().isoformat()
                out["rollup"] = run("DELETE FROM rollup_daily WHERE day < ?", (day,))
            out["request_log"] = run("DELETE FROM request_log WHERE ts < ?", (now - LOG_KEEP_DAYS * 86400,))
        self.__dict__.pop("_runs_cache", None)
        return out


class Archive(ArchiveBase):
    """The default backend: one SQLite file, one shared connection guarded by a lock."""

    def __init__(self, path: str | Path, readonly: bool = False):
        """`readonly=True` opens an existing file without touching it (no schema creation): for reading someone's archive."""
        self.path = Path(path)
        self._lock = threading.RLock()
        if readonly:
            if not self.path.is_file():
                raise FileNotFoundError(f"no archive at {self.path}")
            self._db = sqlite3.connect(self.path.resolve().as_uri() + "?mode=ro", uri=True, check_same_thread=False)
            return
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._db = sqlite3.connect(str(self.path), check_same_thread=False)
        with self._lock:
            self._db.executescript(schema_sql("sqlite"))
            self._db.commit()

    @contextmanager
    def _tx(self):
        with self._lock:
            try:
                yield lambda sql, params=(): self._db.execute(sql, params).rowcount
            except BaseException:
                self._db.rollback()
                raise
            self._db.commit()

    def _q(self, sql: str, params: tuple = ()) -> list[tuple]:
        with self._lock:
            return self._db.execute(sql, params).fetchall()

    def storage_bytes(self) -> int:
        return self.path.stat().st_size if self.path.exists() else 0


def open_archive(settings) -> ArchiveBase:
    """The archive the settings ask for: Postgres when SNOW_DB_URL is set, otherwise the SQLite file."""
    if settings.db_url:
        from .archive_pg import PgArchive          # imported here so a local-only install does not need psycopg
        # only the all-in-one app creates its own tables; a split deployment gets them from supabase/schema.sql, and its
        # web / ingest roles have no right to create anything
        arch = PgArchive(settings.db_url, create_schema=settings.role == "all", schema=settings.db_schema or None)
    else:
        arch = Archive(settings.archive_path)
    if settings.role == "web":
        arch.runs_ttl = 60.0                       # the ingest job writes runs from another process; looking every minute is enough
    return arch
