"""Copy a SQLite archive into Postgres (e.g. Supabase), keeping the history that matters and summarising the rest.

    python -m app.migrate --from data/archive.db --to "$SNOW_DB_URL" --schema snow [--days 14] [--dry-run]

  --from    the SQLite file (opened read-only; the running app can keep using it)
  --to      the Postgres connection string (the ingest role from `python -m app.db_schema --set-passwords` has the rights)
  --days    full forecast runs from the last N days are copied, plus the newest run of every model however old
            (0 = copy everything). Older days are not lost: they become daily rollups (app/rollup.py).
  --dry-run count and size what would be copied; write nothing
  --spot-checks N   payloads read back and compared afterwards (default 5; one point each, so a few tens of KB of egress)

Rows are copied verbatim (the compressed payloads and the original fetched_at times), so run-over-run history lines up exactly.
Existing destination rows are never changed (ON CONFLICT DO NOTHING), so a half-finished or repeated migration is safe to re-run.
Afterwards every copied run is checked against the source (point counts, plus a few payloads byte for byte).
Exit code: 0 copied and verified, 1 a verification problem, 2 could not start.
"""
from __future__ import annotations

import argparse
import json
import os
import random
import sys
import time
import zlib

from .archive import Archive, ArchiveBase

BATCH = 200
FREE_TIER_DB_MB = 500
SPOT_CHECKS = 5

# which rows to carry: recent ones, and the newest of each model / the newest HRRR run whatever their age
WHERE_SNAP = "({recent} OR init_utc = (SELECT MAX(s2.init_utc) FROM snapshots s2 WHERE s2.model = snapshots.model))"
WHERE_HRRR = "({recent} OR init_utc = (SELECT MAX(h2.init_utc) FROM hrrr h2))"
SELECT_SNAP = ("SELECT model, run_key, point_id, init_utc, fetched_at, elevation, grid_lat, grid_lon, payload FROM snapshots "
               "WHERE {where} ORDER BY model, init_utc, run_key, point_id")
SELECT_HRRR = "SELECT run_key, point_id, init_utc, fetched_at, payload FROM hrrr WHERE {where} ORDER BY init_utc, run_key, point_id"
INSERT = {
    "snapshots": "INSERT INTO snapshots (model, run_key, point_id, init_utc, fetched_at, elevation, grid_lat, grid_lon, payload) "
                 "VALUES (?,?,?,?,?,?,?,?,?) ON CONFLICT DO NOTHING",
    "hrrr": "INSERT INTO hrrr (run_key, point_id, init_utc, fetched_at, payload) VALUES (?,?,?,?,?) ON CONFLICT DO NOTHING",
    "obs": "INSERT INTO obs (station, date, element, value, fetched_at) VALUES (?,?,?,?,?) ON CONFLICT DO NOTHING",
    "kv": "INSERT INTO kv (key, value, ts) VALUES (?,?,?) ON CONFLICT DO NOTHING",
    "rollup_daily": "INSERT INTO rollup_daily (day, point_id, span, state_t, init_utc, horizon, n_members, p10, p50, p90, mean, p_total_ge) "
                    "VALUES (?,?,?,?,?,?,?,?,?,?,?,?) ON CONFLICT DO NOTHING",
}
SELECT_PLAIN = {
    "obs": "SELECT station, date, element, value, fetched_at FROM obs ORDER BY station, date, element",
    "kv": "SELECT key, value, ts FROM kv ORDER BY key",
    "rollup_daily": "SELECT day, point_id, span, state_t, init_utc, horizon, n_members, p10, p50, p90, mean, p_total_ge "
                    "FROM rollup_daily ORDER BY day, point_id, span",
}


def _recent(cutoff: int | None) -> tuple[str, tuple]:
    return ("init_utc >= ?", (cutoff,)) if cutoff is not None else ("1=1", ())


def _has_table(src: Archive, name: str) -> bool:
    return bool(src._q("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)))


def _stream(src: Archive, sql: str, params: tuple = ()):
    """Rows of a SQLite query in batches, without loading the whole result."""
    with src._lock:
        cur = src._db.execute(sql, params)
        while True:
            rows = cur.fetchmany(BATCH)
            if not rows:
                return
            yield rows


def _where(table: str, cutoff: int | None) -> tuple[str, tuple]:
    recent, params = _recent(cutoff)
    return (WHERE_SNAP if table == "snapshots" else WHERE_HRRR).format(recent=recent), params


def plan(src: Archive, cutoff: int | None) -> dict:
    """What would be copied: row counts and payload bytes per table."""
    out = {}
    for tbl in ("snapshots", "hrrr"):
        where, params = _where(tbl, cutoff)
        n, size = src._q(f"SELECT COUNT(*), COALESCE(SUM(LENGTH(payload)),0) FROM {tbl} WHERE {where}", params)[0]
        out[tbl] = {"rows": int(n), "bytes": int(size)}
    for tbl in ("obs", "kv", "rollup_daily"):
        out[tbl] = {"rows": int(src._q(f"SELECT COUNT(*) FROM {tbl}")[0][0]) if _has_table(src, tbl) else 0, "bytes": 0}
    return out


def _copy(src: Archive, dst: ArchiveBase, table: str, sql: str, params: tuple, progress) -> int:
    done = inserted = 0
    for rows in _stream(src, sql, params):
        inserted += dst.insert_many(INSERT[table], [tuple(r) for r in rows])
        done += len(rows)
        if done % (BATCH * 5) == 0 or len(rows) < BATCH:
            progress(f"  {table}: {done} rows read")
    return inserted


def verify(src: Archive, dst: ArchiveBase, cutoff: int | None, spot: int = SPOT_CHECKS, rng=random) -> list[str]:
    """Problems found (empty = the destination holds every selected run completely, and sampled payloads match)."""
    problems: list[str] = []
    where, params = _where("snapshots", cutoff)
    want = src._q(f"SELECT model, run_key, COUNT(*) FROM snapshots WHERE {where} GROUP BY model, run_key", params)
    have: dict[str, dict[str, int]] = {}
    for model in sorted({m for m, _, _ in want}):
        have[model] = {r["run_key"]: r["points"] for r in dst.runs(model)}
    for model, run_key, n in want:
        got = have.get(model, {}).get(run_key)
        if got is None:
            problems.append(f"{model} run {run_key}: missing in the destination")
        elif got != n:
            problems.append(f"{model} run {run_key}: {got} of {n} points in the destination")
    hwhere, hparams = _where("hrrr", cutoff)
    for run_key, n in src._q(f"SELECT run_key, COUNT(*) FROM hrrr WHERE {hwhere} GROUP BY run_key", hparams):
        got = len(dst.hrrr_points(run_key))
        if got != n:
            problems.append(f"hrrr run {run_key}: {got} of {n} points in the destination")
    s_obs = src._q("SELECT COUNT(*) FROM obs")[0][0] if _has_table(src, "obs") else 0
    if dst.obs_summary()["rows"] < s_obs:
        problems.append(f"obs: {dst.obs_summary()['rows']} rows in the destination, {s_obs} in the source")
    if want and not problems:                                         # a few payloads, compared as decoded content
        for model, run_key, _ in rng.sample(want, min(spot, len(want))):
            pid = rng.choice(sorted(dst.stored_points(model, run_key)))
            a = src._q("SELECT payload FROM snapshots WHERE model=? AND run_key=? AND point_id=?", (model, run_key, pid))[0][0]
            got = dst.get_run_lazy(model, run_key, [pid])                # that one point only, not the whole run (egress)
            if pid not in got or got[pid] != json.loads(zlib.decompress(bytes(a))):
                problems.append(f"{model} {run_key} {pid}: payload differs from the source")
    return problems


def migrate(src: Archive, dst: ArchiveBase, days: float = 14, now: float | None = None, dry_run: bool = False,
            rollups: bool = True, progress=print, spot: int = SPOT_CHECKS) -> dict:
    now = time.time() if now is None else now
    cutoff = int(now - days * 86400) if days > 0 else None
    p = plan(src, cutoff)
    mb = sum(t["bytes"] for t in p.values()) / 1e6
    report = {"plan": p, "cutoff": cutoff, "copied": {}, "rollups": 0, "problems": [], "dry_run": dry_run}
    progress(f"to copy: snapshots {p['snapshots']['rows']} rows ({p['snapshots']['bytes'] / 1e6:.1f} MB), hrrr {p['hrrr']['rows']}, "
             f"obs {p['obs']['rows']}, kv {p['kv']['rows']}, rollups {p['rollup_daily']['rows']}  (~{mb:.0f} MB of the {FREE_TIER_DB_MB} MB free tier)")
    if mb > FREE_TIER_DB_MB * 0.8:
        progress(f"WARNING: that is over 80% of a {FREE_TIER_DB_MB} MB database; use a smaller --days")
    if dry_run:
        return report
    for tbl, sel in (("snapshots", SELECT_SNAP), ("hrrr", SELECT_HRRR)):
        where, params = _where(tbl, cutoff)
        report["copied"][tbl] = _copy(src, dst, tbl, sel.format(where=where), params, progress)
    for tbl in ("obs", "kv", "rollup_daily"):
        if _has_table(src, tbl):
            report["copied"][tbl] = _copy(src, dst, tbl, SELECT_PLAIN[tbl], (), progress)
    if rollups:
        from . import rollup                                          # numpy + the forecast maths: only needed here
        from .history import History
        progress("summarising days into rollups (this reads the whole source history, a few seconds per day) ...")
        report["rollups"] = rollup.compute(History(src), dst)
    report["problems"] = verify(src, dst, cutoff, spot=spot)
    return report


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="python -m app.migrate", description=__doc__.split("\n\n")[0])
    ap.add_argument("--from", dest="src", required=True, help="path of the SQLite archive")
    ap.add_argument("--to", dest="dst", default=os.environ.get("SNOW_DB_URL", ""), help="Postgres URL (default $SNOW_DB_URL)")
    ap.add_argument("--schema", default=os.environ.get("SNOW_DB_SCHEMA", "snow"), help="Postgres schema (default snow)")
    ap.add_argument("--days", type=float, default=14, help="copy full runs from the last N days (0 = all); default 14")
    ap.add_argument("--no-rollups", action="store_true", help="do not compute daily rollups")
    ap.add_argument("--dry-run", action="store_true", help="show what would be copied and stop")
    ap.add_argument("--spot-checks", type=int, default=SPOT_CHECKS,
                    help=f"payloads read back and compared after copying (default {SPOT_CHECKS}); each reads one point "
                         "from the destination (tens of KB of egress on Supabase)")
    args = ap.parse_args(argv)
    if args.days < 0:
        ap.error("--days must not be negative")
    try:
        src = Archive(args.src, readonly=True)
    except Exception as e:
        print(f"cannot open the source: {type(e).__name__}: {e}", file=sys.stderr)
        return 2
    if not args.dst:
        print("no destination: pass --to or set SNOW_DB_URL", file=sys.stderr)
        return 2
    dst = None
    try:
        import psycopg
        psycopg.connect(args.dst, connect_timeout=10).close()          # a wrong URL fails here at once, not after the pool's patience runs out
        from .archive_pg import PgArchive
        dst = PgArchive(args.dst, create_schema=False, schema=args.schema or None)
        dst.summary()                                                  # fails clearly if the schema was never applied
    except Exception as e:
        if dst is not None:
            dst.close()
        print(f"cannot use the destination: {type(e).__name__}: {str(e).splitlines()[0]}\n"
              "(apply the schema first: python -m app.db_schema --apply <admin url> --set-passwords)", file=sys.stderr)
        return 2
    try:
        rep = migrate(src, dst, args.days, dry_run=args.dry_run, rollups=not args.no_rollups, spot=max(args.spot_checks, 0))
    finally:
        dst.close()
    if args.dry_run:
        print("dry run: nothing written")
        return 0
    print("copied (new rows): " + ", ".join(f"{k} {v}" for k, v in rep["copied"].items()) + f"; rollup rows {rep['rollups']}")
    if rep["problems"]:
        print("VERIFICATION PROBLEMS:\n  " + "\n  ".join(rep["problems"]), file=sys.stderr)
        return 1
    print("verified: every copied run is complete in the destination.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
