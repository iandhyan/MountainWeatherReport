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

import copy
import json
import sqlite3
import threading
import time
import zlib
from collections import OrderedDict
from collections.abc import Mapping
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

from .metrics import db_timer

LOG_KEEP_DAYS = 7
TABLES = ("snapshots", "request_log", "hrrr", "obs", "kv", "rollup_daily", "fcst_station_daily", "run_daily")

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
CREATE TABLE IF NOT EXISTS run_daily (
    model TEXT NOT NULL, run_key TEXT NOT NULL, point_id TEXT NOT NULL,
    init_utc {int} NOT NULL, snow {blob} NOT NULL, extra {blob} NOT NULL,
    PRIMARY KEY (model, run_key, point_id)
);
CREATE INDEX IF NOT EXISTS idx_run_daily_init ON run_daily (model, init_utc);
CREATE TABLE IF NOT EXISTS fcst_station_daily (
    model TEXT NOT NULL, station TEXT NOT NULL, target_day TEXT NOT NULL, lead_d {int} NOT NULL,
    init_utc {int} NOT NULL, lead_h {real} NOT NULL, n_members {int} NOT NULL,
    mean {real}, p10 {real}, p50 {real}, p90 {real}, p_ge10 {real}, p_ge25 {real}, p_ge50 {real},
    PRIMARY KEY (model, station, target_day, lead_d)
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

    _HOURLY_TIME = b'"hourly":{"time":['

    def times(self, point_id: str) -> list[str]:
        """Just the hourly time axis of one payload, without parsing the (much larger) member arrays beside it. Building a
        dataset needs every payload's hours before it needs their values, so this halves the JSON parsing of a build."""
        raw = zlib.decompress(bytes(self._blobs[point_id]))
        i = raw.find(self._HOURLY_TIME)
        if i >= 0:
            start = i + len(self._HOURLY_TIME) - 1
            j = raw.find(b"]", start)
            if j > 0:
                try:
                    return json.loads(raw[start:j + 1])
                except ValueError:
                    pass
        return json.loads(raw)["hourly"]["time"]            # an unexpected layout: the slow, certain way

    def __iter__(self):
        return iter(self._blobs)

    def __len__(self) -> int:
        return len(self._blobs)


class RunMemo:
    """Compressed payloads of recently read runs, shared by every caller, bounded by their total size (least recently used
    first out). Holds bytes only, never decoded data (rule 9: runs stay compressed)."""

    def __init__(self, max_bytes: int):
        self.max_bytes = max_bytes
        self._runs: OrderedDict[tuple, list] = OrderedDict()      # (model, run_key) -> [{point_id: bytes}, {point_id: asked at}, size]
        self._size = 0
        self._lock = threading.Lock()

    def peek(self, model: str, run_key: str) -> tuple[dict, dict]:
        with self._lock:
            e = self._runs.get((model, run_key))
            if e is None:
                return {}, {}
            self._runs.move_to_end((model, run_key))
            return dict(e[0]), dict(e[1])

    def add(self, model: str, run_key: str, got: dict[str, bytes], absent: list[str], now: float) -> None:
        with self._lock:
            e = self._runs.setdefault((model, run_key), [{}, {}, 0])
            for pid, b in got.items():
                if pid not in e[0]:
                    e[0][pid] = b
                    e[2] += len(b)
                    self._size += len(b)
                e[1].pop(pid, None)
            for pid in absent:
                e[1][pid] = now
            self._runs.move_to_end((model, run_key))
            while self._size > self.max_bytes and len(self._runs) > 1:
                _, old = self._runs.popitem(last=False)
                self._size -= old[2]

    @property
    def size(self) -> int:
        return self._size


class PayloadCache:
    """A SQLite file of run payloads on local disk (a Fly volume), read through by the Postgres archive: a point read from the
    database once is kept here, so a restarted machine fetches only the runs it has never seen. Capped at `max_mb`; the oldest
    entries go first. All its SQL is here with the rest."""

    def __init__(self, path: str | Path, max_mb: float = 600):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.max_bytes = int(max_mb * 1_000_000)
        self._lock = threading.Lock()
        self._db = sqlite3.connect(str(self.path), check_same_thread=False)
        with self._lock:
            self._db.executescript(
                "CREATE TABLE IF NOT EXISTS payload (model TEXT NOT NULL, run_key TEXT NOT NULL, point_id TEXT NOT NULL, "
                "added REAL NOT NULL, payload BLOB NOT NULL, PRIMARY KEY (model, run_key, point_id));"
                "CREATE INDEX IF NOT EXISTS idx_payload_added ON payload (added);")
            self._db.commit()
            self._size = int(self._db.execute("SELECT COALESCE(SUM(LENGTH(payload)),0) FROM payload").fetchone()[0])

    def get(self, model: str, run_key: str, ids: list[str]) -> dict[str, bytes]:
        out: dict[str, bytes] = {}
        with self._lock:
            for i in range(0, len(ids), 500):
                chunk = ids[i:i + 500]
                rows = self._db.execute("SELECT point_id, payload FROM payload WHERE model=? AND run_key=? AND point_id IN (%s)"
                                        % ",".join("?" * len(chunk)), (model, run_key, *chunk)).fetchall()
                out.update({pid: bytes(b) for pid, b in rows})
        return out

    def put(self, model: str, run_key: str, payloads: dict[str, bytes]) -> None:
        now = time.time()
        with self._lock:
            before = self._db.total_changes
            self._db.executemany("INSERT OR IGNORE INTO payload (model, run_key, point_id, added, payload) VALUES (?,?,?,?,?)",
                                 [(model, run_key, pid, now, b) for pid, b in payloads.items()])
            if self._db.total_changes > before:
                self._size += sum(len(b) for b in payloads.values())
            self._db.commit()
            self._trim_locked()

    def _trim_locked(self) -> None:
        """Drop the oldest entries until the file's payloads fit the cap again."""
        while self._size > self.max_bytes:
            rows = self._db.execute("SELECT model, run_key, point_id, LENGTH(payload) FROM payload ORDER BY added LIMIT 200").fetchall()
            if not rows:
                self._size = 0
                return
            for m, rk, pid, n in rows:
                self._db.execute("DELETE FROM payload WHERE model=? AND run_key=? AND point_id=?", (m, rk, pid))
                self._size -= int(n)
                if self._size <= self.max_bytes:
                    break
            self._db.commit()

    @property
    def size(self) -> int:
        return self._size

    def close(self) -> None:
        with self._lock:
            self._db.close()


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
        packed = {pid: _pack(p) for pid, p in payloads.items()}
        with self._tx() as run:
            for pid, p in payloads.items():
                added += run(
                    "INSERT INTO snapshots (model, run_key, point_id, init_utc, fetched_at, elevation, grid_lat, grid_lon, payload)"
                    " VALUES (?,?,?,?,?,?,?,?,?) ON CONFLICT DO NOTHING",
                    (model, run_key, pid, int(init_utc), now, p.get("elevation"), p.get("latitude"), p.get("longitude"), packed[pid]))
        self._remember(model, run_key, packed)
        self.__dict__.pop("_runs_cache", None)
        return added

    def _remember(self, model: str, run_key: str, blobs: dict[str, bytes]) -> None:
        """Keep what this process has just written in its disk cache, so reading it back later (the data job's next steps, or its
        next run when the cache folder is restored) costs no read from the database."""
        pc = self.__dict__.get("payload_cache")
        if pc is not None and blobs:
            try:
                pc.put(model, run_key, blobs)
            except Exception:
                pass                                   # a cache that cannot be written is only slower

    def stored_points(self, model: str, run_key: str) -> set[str]:
        rows = self._q("SELECT point_id FROM snapshots WHERE model=? AND run_key=?", (model, run_key))
        return {r[0] for r in rows}

    def get_run(self, model: str, run_key: str) -> dict[str, dict]:
        rows = self._q("SELECT point_id, payload FROM snapshots WHERE model=? AND run_key=?", (model, run_key))
        return {pid: _unpack(b) for pid, b in rows}

    # Layers between a caller and the database, for reads of named points (every view of the forecast asks for resorts only):
    #   run_memo       in memory, shared by every caller: a run read for one history state is not read again for the next
    #   payload_cache  on disk (a Fly volume), set up by open_archive: a payload read once is never fetched from Postgres again
    # A stored payload never changes, so neither layer can go stale; a point the database did not have is asked for again after
    # ABSENT_S, because the newest run can still gain points.
    run_memo_bytes = 48 * 1_000_000
    ABSENT_S = 60.0

    def get_run_lazy(self, model: str, run_key: str, point_ids=None) -> LazyRun:
        """Like get_run, but the payloads stay compressed until each is read (see LazyRun): for building a dataset.
        `point_ids` limits the read to those points, so a view of one resort does not pull (over the network, on Postgres)
        the payloads of every other point of the run, the gauge points included. None reads them all (never cached)."""
        if point_ids is None:
            rows = self._q("SELECT point_id, payload FROM snapshots WHERE model=? AND run_key=?", (model, run_key))
            return LazyRun({pid: bytes(b) for pid, b in rows})
        ids = sorted(set(point_ids))
        if not ids:
            return LazyRun({})
        return LazyRun(self._through_memo(model, run_key, ids, "payload", "snapshots"))

    def _through_memo(self, model: str, run_key: str, ids: list[str], column: str, table: str) -> dict[str, bytes]:
        """The stored `column` of these points of a run: from the run memo, else the disk cache, else the database. `model` may carry
        a suffix (`<model>#snow`) so that the parts of a derived row are cached apart from the payloads."""
        memo = self.__dict__.setdefault("_run_memo", RunMemo(self.run_memo_bytes)) if self.run_memo_bytes > 0 else None
        have, absent = memo.peek(model, run_key) if memo else ({}, {})
        now = time.monotonic()
        need = [i for i in ids if i not in have and now - absent.get(i, -1e9) >= self.ABSENT_S]
        if need:
            got = self._read_points(model, run_key, need, column, table)
            if memo:
                memo.add(model, run_key, got, [i for i in need if i not in got], now)
            have = {**have, **got}
        return {i: have[i] for i in ids if i in have}

    def _read_points(self, model: str, run_key: str, ids: list[str], column: str = "payload", table: str = "snapshots") -> dict[str, bytes]:
        """The `column` of these points: from the disk cache when it holds them, from the database for the rest."""
        pc = self.__dict__.get("payload_cache")
        got = pc.get(model, run_key, ids) if pc is not None else {}
        rest = [i for i in ids if i not in got]
        if rest:
            self._before_big_read()
            real = model.split("#", 1)[0]
            rows = self._q(f"SELECT point_id, {column} FROM {table} WHERE model=? AND run_key=? AND point_id IN (%s)"
                           % ",".join("?" * len(rest)), (real, run_key, *rest))
            fresh = {pid: bytes(b) for pid, b in rows}
            if pc is not None and fresh:
                pc.put(model, run_key, fresh)
            got.update(fresh)
        return got

    # ---- derived arrays (app/derive.py): one row per (model, run, point), written once when the run is stored ----
    def put_derived(self, model: str, run_key: str, init_utc: int, rows: dict[str, dict[str, bytes]]) -> int:
        """Store derived rows ({point_id: {"snow": bytes, "extra": bytes}}); an existing row is kept. -> rows inserted."""
        added = 0
        with self._tx() as run:
            for pid, parts in rows.items():
                added += max(run("INSERT INTO run_daily (model, run_key, point_id, init_utc, snow, extra) VALUES (?,?,?,?,?,?)"
                                 " ON CONFLICT DO NOTHING", (model, run_key, pid, int(init_utc), parts["snow"], parts["extra"])), 0)
        self.__dict__.pop("_derived_cache", None)
        self._remember(f"{model}#snow", run_key, {pid: parts["snow"] for pid, parts in rows.items()})
        self._remember(f"{model}#extra", run_key, {pid: parts["extra"] for pid, parts in rows.items()})
        return added

    def derived_points(self, model: str, run_key: str) -> set[str]:
        return {r[0] for r in self._q("SELECT point_id FROM run_daily WHERE model=? AND run_key=?", (model, run_key))}

    def derived_have(self, model: str) -> dict[str, int]:
        """{run_key: points stored} of a model's derived rows. Small, so the web tier asks it again only after `runs_ttl`."""
        cache = self.__dict__.setdefault("_derived_cache", {})
        hit = cache.get(model)
        if hit is not None and self.runs_ttl and time.monotonic() - hit[0] < self.runs_ttl:
            return dict(hit[1])
        out = {r[0]: int(r[1]) for r in self._q("SELECT run_key, COUNT(*) FROM run_daily WHERE model=? GROUP BY run_key", (model,))}
        if self.runs_ttl:
            cache[model] = (time.monotonic(), out)
        return dict(out)

    def get_derived(self, model: str, run_key: str, point_ids, extra: bool = True) -> dict[str, tuple]:
        """{point_id: (snow_blob, extra_blob or None)} for the points that have a row. `extra=False` reads only the snow arrays
        (what the history views use), which is about a fifth of the bytes. Shares the memo and the disk cache with payload reads."""
        ids = sorted(set(point_ids))
        if not ids:
            return {}
        snow = self._through_memo(f"{model}#snow", run_key, ids, "snow", "run_daily")
        ex = self._through_memo(f"{model}#extra", run_key, sorted(snow), "extra", "run_daily") if extra else {}
        return {pid: (b, ex.get(pid)) for pid, b in snow.items() if not extra or pid in ex}

    def _before_big_read(self) -> None:
        """Hook: a backend that has a read budget refuses here (see app/egress.py)."""

    runs_ttl = 0.0        # seconds a runs() answer may be reused; a web-only process sets it (another process writes the runs)
    read_ttl = 0.0        # seconds the read methods below may reuse an answer; a web-only process sets it (see open_archive)
    READ_MEMO_MAX = 256   # entries kept; the memo is simply emptied when it fills (keys are few: resorts x a handful of windows)

    def _memo(self, key: tuple, fn):
        """Reuse `fn()` for `read_ttl` seconds. Callers get their own copy, so mutating an answer never changes the stored one.
        Off (read_ttl = 0) for the all-in-one app, where the same process writes and must see its own writes at once."""
        if not self.read_ttl:
            return fn()
        lock = self.__dict__.setdefault("_read_lock", threading.Lock())
        cache = self.__dict__.setdefault("_read_cache", {})
        now = time.monotonic()
        with lock:
            hit = cache.get(key)
        if hit is not None and now - hit[0] < self.read_ttl:
            return copy.deepcopy(hit[1])
        val = fn()
        with lock:
            if len(cache) >= self.READ_MEMO_MAX:
                cache.clear()
            cache[key] = (now, val)
        return copy.deepcopy(val)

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
        return self._memo(("summary",), self._summary)

    def _summary(self) -> dict:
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
        return self._memo(("usage", hours), lambda: self._usage(hours))

    def _usage(self, hours: float) -> dict:
        since = time.time() - hours * 3600
        c = dict(self._q("SELECT kind, COUNT(*) FROM request_log WHERE ts>=? GROUP BY kind", (since,)))
        t = dict(self._q("SELECT kind, COUNT(*) FROM request_log GROUP BY kind"))
        return {"window_hours": hours, "forecast": c.get("forecast", 0), "meta": c.get("meta", 0), "snotel": c.get("snotel", 0), "error": c.get("error", 0),
                "total_forecast": t.get("forecast", 0), "total_meta": t.get("meta", 0), "total_error": t.get("error", 0)}

    def recent(self, n: int = 12) -> list[dict]:
        return self._memo(("recent", n), lambda: self._recent(n))

    def _recent(self, n: int) -> list[dict]:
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
        return self._memo(("hrrr_latest", point_id), lambda: self._hrrr_latest(point_id))

    def _hrrr_latest(self, point_id: str):
        rows = self._q("SELECT run_key, init_utc, fetched_at, payload FROM hrrr WHERE point_id=? ORDER BY init_utc DESC LIMIT 1",
                       (point_id,))
        if not rows:
            return None
        r = rows[0]
        return (r[0], int(r[1]), float(r[2]), _unpack(r[3]))

    def hrrr_summary(self) -> dict:
        return self._memo(("hrrr_summary",), self._hrrr_summary)

    def _hrrr_summary(self) -> dict:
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
        return self._memo(("obs_series", station, since), lambda: self._obs_series(station, since))

    def _obs_series(self, station: str, since: str) -> dict[str, dict[str, float]]:
        out: dict[str, dict[str, float]] = {}
        for d, el, v in self._q("SELECT date, element, value FROM obs WHERE station=? AND date>=? ORDER BY date", (station, since)):
            out.setdefault(d, {})[el] = v
        return out

    def obs_summary(self) -> dict:
        return self._memo(("obs_summary",), self._obs_summary)

    def _obs_summary(self) -> dict:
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

    def kv_get_read(self, key: str):
        """kv_get for pages a visitor asks for: on the web tier an answer is reused for `read_ttl` seconds (one read a minute at most,
        however many visitors), because another process (the data job) writes these keys. Same as kv_get in the all-in-one app."""
        return self._memo(("kv", key), lambda: self.kv_get(key))

    def kv_get_many_read(self, keys) -> dict:
        """kv_get_many, through the same memo as kv_get_read."""
        keys = tuple(sorted(set(keys)))
        return self._memo(("kv_many",) + keys, lambda: self.kv_get_many(keys))

    def kv_get_many(self, keys) -> dict:
        """{key: value} for the keys that exist, in one query."""
        keys = sorted(set(keys))
        if not keys:
            return {}
        rows = self._q(f"SELECT key, value FROM kv WHERE key IN ({','.join('?' * len(keys))})", tuple(keys))
        return {k: json.loads(v) for k, v in rows}

    def kv_set_many(self, items: dict) -> int:
        """Overwrite several keys in one transaction ({key: value})."""
        if not items:
            return 0
        sql = "INSERT INTO kv (key, value, ts) VALUES (?,?,?) ON CONFLICT (key) DO UPDATE SET value=excluded.value, ts=excluded.ts"
        now = time.time()
        with self._tx() as run:
            for k, v in items.items():
                run(sql, (k, json.dumps(v, separators=(",", ":")), now))
        return len(items)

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
        return self._memo(("rollup_series", point_id, span, since), lambda: self._rollup_series(point_id, span, since))

    def _rollup_series(self, point_id: str, span: str, since: str) -> list[dict]:
        rows = self._q("SELECT day, state_t, init_utc, horizon, n_members, p10, p50, p90, mean, p_total_ge FROM rollup_daily "
                       "WHERE point_id=? AND span=? AND day>=? ORDER BY day", (point_id, span, since))
        keys = ("day", "state_t", "init_utc", "horizon", "n_members", "p10", "p50", "p90", "mean", "p_total_ge")
        return [dict(zip(keys, r)) for r in rows]

    # ---- station forecast snapshots (app/verify.py): what each model said about a station's day, N days ahead ----
    # One row per (model, station, target day, lead in days). A later run replaces the row only if its lead is closer to the
    # nominal lead_d * 24 h, so the snapshot is "the forecast issued about N days before", whichever run that was.
    FCST_COLS = ("model", "station", "target_day", "lead_d", "init_utc", "lead_h", "n_members",
                 "mean", "p10", "p50", "p90", "p_ge10", "p_ge25", "p_ge50")

    def fcst_put(self, rows: list[dict]) -> int:
        cols = self.FCST_COLS
        sql = (f"INSERT INTO fcst_station_daily ({', '.join(cols)}) VALUES ({','.join('?' * len(cols))}) "
               f"ON CONFLICT (model, station, target_day, lead_d) DO UPDATE SET "
               + ", ".join(f"{c}=excluded.{c}" for c in cols[4:])
               + " WHERE ABS(excluded.lead_h - excluded.lead_d * 24) < ABS(fcst_station_daily.lead_h - fcst_station_daily.lead_d * 24)")
        with self._tx() as run:
            for r in rows:
                run(sql, tuple(r.get(c) for c in cols))
        return len(rows)

    def fcst_since(self, since_day: str) -> list[dict]:
        """Every stored snapshot for a target day on or after `since_day` ('YYYY-MM-DD')."""
        return self._memo(("fcst_since", since_day), lambda: self._fcst_since(since_day))

    def _fcst_since(self, since_day: str) -> list[dict]:
        rows = self._q(f"SELECT {', '.join(self.FCST_COLS)} FROM fcst_station_daily WHERE target_day>=? "
                       "ORDER BY target_day, model, station, lead_d", (since_day,))
        return [dict(zip(self.FCST_COLS, r)) for r in rows]

    def fcst_prune(self, days: float, now: float | None = None) -> int:
        """Drop snapshots whose target day is older than `days` (0 = keep everything)."""
        if days <= 0:
            return 0
        now = time.time() if now is None else now
        day = datetime.fromtimestamp(now - days * 86400, timezone.utc).date().isoformat()
        return self._w("DELETE FROM fcst_station_daily WHERE target_day < ?", (day,))

    def prune_points(self, prefix: str, keep_days: float, now: float | None = None) -> int:
        """Drop the stored points whose id starts with `prefix` from runs older than `keep_days` (0 = keep), except each model's
        newest run. For the SNOTEL station points: once a run's station snapshots are in fcst_station_daily the full payloads are
        not needed, and they would otherwise add two thirds to the stored forecast data."""
        if keep_days <= 0:
            return 0
        now = time.time() if now is None else now
        cut = int(now - keep_days * 86400)
        n = self._w("DELETE FROM snapshots WHERE substr(point_id, 1, ?) = ? AND init_utc < ? AND init_utc < "
                    "(SELECT MAX(s2.init_utc) FROM snapshots s2 WHERE s2.model = snapshots.model)", (len(prefix), prefix, cut))
        if n:
            self.__dict__.pop("_runs_cache", None)
        return n

    # ---- retention ----
    def prune(self, retention_days: float = 0, rollup_days: float = 0, now: float | None = None) -> dict:
        """Drop runs older than `retention_days` (0 = keep everything) and rollups older than `rollup_days` (0 = keep).
        The newest run of each model (and the newest HRRR run) is always kept, however old, so a long ingest outage never
        leaves nothing to serve. Observations are tiny and kept. Request-log rows older than a week are always dropped."""
        now = time.time() if now is None else now
        out = {"snapshots": 0, "run_daily": 0, "hrrr": 0, "rollup": 0, "request_log": 0}
        with self._tx() as run:
            if retention_days > 0:
                cut = int(now - retention_days * 86400)
                out["snapshots"] = run("DELETE FROM snapshots WHERE init_utc < ? AND init_utc < "
                                       "(SELECT MAX(s2.init_utc) FROM snapshots s2 WHERE s2.model = snapshots.model)", (cut,))
                out["run_daily"] = run("DELETE FROM run_daily WHERE init_utc < ? AND init_utc < "
                                       "(SELECT MAX(d2.init_utc) FROM run_daily d2 WHERE d2.model = run_daily.model)", (cut,))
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
        with db_timer(), self._lock:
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
    arch.run_memo_bytes = int(max(getattr(settings, "run_cache_mb", 48), 0) * 1_000_000)
    if settings.role == "web":
        arch.runs_ttl = 60.0                       # the ingest job writes runs from another process; looking every minute is enough
        arch.read_ttl = max(settings.cache_ttl_s, 0.0)   # likewise for HRRR, SNOTEL, rollups and the status counts
    cache_dir = getattr(settings, "cache_dir", "")
    if cache_dir and settings.db_url:              # a remote database: keep what is read from it on local disk (see PayloadCache)
        arch.payload_cache = PayloadCache(Path(cache_dir) / "payloads.db", getattr(settings, "cache_dir_mb", 600))
    if settings.db_url:                            # any process reading a remote database (the website and the data job): budget it
        from .egress import METER
        METER.configure(Path(cache_dir) / "egress.json" if cache_dir else None, getattr(settings, "egress_budget_mb", 0.0),
                        getattr(settings, "egress_day_fraction", 0.05), getattr(settings, "egress_pass_cap_mb", 0.0))
    return arch
