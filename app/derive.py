"""Derived forecast arrays: the per-point numbers the whole site is built from, computed once when a run lands.

A stored run is a pile of hourly member series. Everything the site shows (daily snow at three elevations, liquid, the rain/snow
line, daily highs and lows, the half-day totals behind the map) is a fixed function of one point's payload and nothing else, so it
is worked out by the data job (GitHub Actions) when the run is fetched and stored next to the payload in table `run_daily`. The
website then only reads those arrays and lines them up (`service.stitch`); it never decodes a payload to build a dataset.

One row = one (model, run, point), on that payload's own calendar, `N_DAYS` days from its first hour. Rows of different models are
aligned onto a common calendar when a dataset is stitched, which gives the same numbers `service.assemble` (the reference
implementation, kept for the tests and for a payload that has no row yet) gets from the payloads directly.

Two blobs per row, both float32 arrays under a small header, zlib-compressed (rule 10: compressed bytea, not jsonb):
    snow   snow by day at each elevation level. All the run-over-run history needs (about a fifth of the row).
    extra  everything else: liquid that falls as snow per level, daily liquid, both rain/snow-line series, daily high and low,
           and the half-day snow totals per level (what the map frames are summed from).
"""
from __future__ import annotations

import json
import zlib
from dataclasses import dataclass, field
from datetime import date, timedelta

import numpy as np

from . import stats
from .egress import EgressPaused
from .ingest import N_DAYS

LEVELS = ("base", "mid", "top")
N_SLOTS = N_DAYS * 2
FORMAT = 1                                    # bump if a row's layout changes; rows of another format are treated as missing


def parse_members(payload: dict):
    """-> times[H] (datetime64[h]), precip[M,H], temp[M,H]; control member first."""
    h = payload["hourly"]
    times = np.array(h["time"], dtype="datetime64[h]")
    tcols = sorted([k for k in h if k.startswith("temperature_2m")], key=lambda k: (k != "temperature_2m", k))
    temp = np.array([[np.nan if v is None else v for v in h[k]] for k in tcols], dtype=float)
    pcols = [k.replace("temperature_2m", "precipitation", 1) for k in tcols]
    precip = np.array([[np.nan if v is None else v for v in h[k]] for k in pcols], dtype=float)
    return times, precip, temp


@dataclass
class Derived:
    """One point of one run. `snow` and `extra` map a name to a float array (members x days, or x half-days)."""
    d0: date                                   # the calendar day of the payload's first hour (day 1 of this run)
    grid: tuple | None                         # the model grid cell (lat, lon) the API snapped to
    snow: dict = field(default_factory=dict)   # level -> members x N_DAYS
    extra: dict | None = None                  # "elig.<level>", "half.<level>", "precip_d", "snowline", "snowline_day", "hi", "lo"

    @property
    def n_members(self) -> int:
        return int(next(iter(self.snow.values())).shape[0])


def level_hourly(precip: np.ndarray, temp: np.ndarray, loc: dict) -> dict:
    """{level: (eligible liquid, snow)}, both members x hours, for each elevation level `loc` has (orographic multiplier 1).
    The one place the hourly snow of a point is worked out: `derive_point` sums it by day and half-day, `scenarios` by 6 hours."""
    z_mid = loc["elev_m"]
    zs = {"base": loc.get("base_m"), "mid": z_mid, "top": loc.get("top_m")}
    out = {}
    for lv, z in zs.items():
        if z is None:
            continue
        t_lv = temp if lv == "mid" else stats.temp_at(temp, z_mid, z)
        e_h = stats.hourly_eligible_liquid(precip, t_lv)
        out[lv] = (e_h, e_h * stats.snow_ratio(t_lv))
    return out


def derive_point(payload: dict, loc: dict, full: bool = True) -> Derived:
    """All derived arrays of one payload for the location `loc` (its elevations). The same formulas as `service.assemble`.
    `full=False` works out only the snow arrays (`extra` is None), which is all the history views read and about a fifth of the work:
    what a payload that has no stored row yet costs them."""
    times, precip, temp = parse_members(payload)
    d0 = times[0].astype("datetime64[D]").astype(object)
    dates = [d0 + timedelta(days=i) for i in range(N_DAYS)]
    didx_p, didx_t = stats.day_index(times, dates, 1), stats.day_index(times, dates, 0)
    sidx = stats.half_day_index(times, dates)
    z_mid = loc["elev_m"]
    snow, extra = {}, {}
    for lv, (e_h, snow_h) in level_hourly(precip, temp, loc).items():
        snow[lv] = stats.daily_sum(snow_h, didx_p, N_DAYS, 23)
        if full:
            extra["elig." + lv] = stats.daily_sum(e_h, didx_p, N_DAYS, 23)
            extra["half." + lv] = stats.slot_sum(snow_h, sidx, N_SLOTS, 11)       # orographic 1; the map scales it by the multiplier
    if not full:
        return Derived(d0=d0, grid=(payload.get("latitude"), payload.get("longitude")), snow=snow, extra=None)
    extra["precip_d"] = stats.daily_sum(precip, didx_p, N_DAYS, 23)
    extra["snowline"] = stats.daily_snow_line(precip, temp, z_mid, didx_p, N_DAYS)
    extra["snowline_day"] = stats.daily_mean_snow_line(temp, z_mid, didx_t, N_DAYS)
    extra["hi"] = stats.daily_extreme(temp, didx_t, N_DAYS, np.max, 24)
    extra["lo"] = stats.daily_extreme(temp, didx_t, N_DAYS, np.min, 24)
    return Derived(d0=d0, grid=(payload.get("latitude"), payload.get("longitude")), snow=snow, extra=extra)


# ---------------------------------------------------------------- packing
def _pack(meta: dict, arrays: dict) -> bytes:
    names = list(arrays)
    head = json.dumps({**meta, "a": [[n, list(arrays[n].shape)] for n in names]}, separators=(",", ":")).encode()
    body = b"".join(np.ascontiguousarray(arrays[n], dtype="<f4").tobytes() for n in names)
    return zlib.compress(len(head).to_bytes(4, "little") + head + body, 6)


def _unpack(blob) -> tuple[dict, dict]:
    raw = zlib.decompress(bytes(blob))
    n = int.from_bytes(raw[:4], "little")
    head = json.loads(raw[4:4 + n])
    pos, out = 4 + n, {}
    for name, shape in head.pop("a"):
        size = int(np.prod(shape)) * 4
        out[name] = np.frombuffer(raw, dtype="<f4", count=int(np.prod(shape)), offset=pos).reshape(shape).astype(float)
        pos += size
    return head, out


def pack(d: Derived) -> dict[str, bytes]:
    """{"snow": bytes, "extra": bytes}: what is stored. Each blob carries the header, so a part is readable alone."""
    meta = {"f": FORMAT, "d0": d.d0.isoformat(), "grid": list(d.grid) if d.grid else None}
    return {"snow": _pack(meta, {lv: a for lv, a in d.snow.items()}),
            "extra": _pack(meta, d.extra or {})}


def unpack(snow_blob, extra_blob=None) -> Derived:
    """Rebuild a row from its stored parts (`extra_blob` None: only the snow arrays, which is all the history views use)."""
    meta, snow = _unpack(snow_blob)
    if meta.get("f") != FORMAT:
        raise ValueError(f"derived row format {meta.get('f')} is not {FORMAT}")
    extra = _unpack(extra_blob)[1] if extra_blob is not None else None
    grid = tuple(meta["grid"]) if meta.get("grid") else None
    return Derived(d0=date.fromisoformat(meta["d0"]), grid=grid, snow=snow, extra=extra)


# ---------------------------------------------------------------- storing rows (the data job)
def derive_payloads(payloads) -> dict[str, dict[str, bytes]]:
    """Packed rows for the points of `payloads` ({point_id: payload}, or a LazyRun) that the dataset is built from. The SNOTEL
    gauge points have payloads but no row: the dataset never uses them."""
    from .resorts import LOC_BY_ID
    return {pid: pack(derive_point(payloads[pid], LOC_BY_ID[pid])) for pid in payloads if pid in LOC_BY_ID}


def store_run(archive, model: str, run_key: str, init_utc: int, payloads) -> int:
    """Derive and store the rows of a run that has just been fetched (its payloads are in memory, so nothing is read back)."""
    rows = derive_payloads(payloads)
    return archive.put_derived(model, run_key, init_utc, rows) if rows else 0


def fill_missing(archive, models, newest_first: bool = True, source=None, days: float = 0, now: float | None = None) -> dict:
    """Derive every stored run that lacks rows (runs stored before this existed, or a pass that failed half way). Reads the payloads
    of those runs only; a pass that finds nothing missing reads nothing but point-id lists. -> {"runs": n, "rows": n}.
    `source`: another archive to take the runs and payloads from (a local SQLite file, so the rows can be built without reading
    anything from a remote database); the rows are written to `archive`. `days` > 0 limits that to runs from the last N days (plus
    the newest run of every model)."""
    import time
    from .resorts import LOC_BY_ID
    src = source or archive
    want = set(LOC_BY_ID)
    cut = (now or time.time()) - days * 86400 if days > 0 else None
    done = {"runs": 0, "rows": 0}
    for m in models:
        mid = m["id"] if isinstance(m, dict) else m
        have = archive.derived_have(mid)
        runs = sorted(src.runs(mid), key=lambda r: r["init_utc"], reverse=newest_first)
        newest = max((r["init_utc"] for r in runs), default=None)
        for r in runs:
            if have.get(r["run_key"], 0) >= len(want):
                continue
            if cut is not None and r["init_utc"] < cut and r["init_utc"] != newest:
                continue
            need = (src.stored_points(mid, r["run_key"]) & want) - archive.derived_points(mid, r["run_key"])
            if not need:
                continue
            n = store_run(archive, mid, r["run_key"], r["init_utc"], src.get_run_lazy(mid, r["run_key"], need))
            done["runs"] += 1
            done["rows"] += n
    return done


# ---------------------------------------------------------------- reading rows (the website, the data job's history)
def load_rows(archive, runs: dict[str, str], point_ids, full: bool = True) -> dict[str, dict[str, Derived]]:
    """{model_id: {point_id: Derived}} for one run per model (`runs` = {model_id: run_key}). A point that has no stored row, or one of
    another format, is derived from its stored payload instead, so a run the data job has not processed yet still works (slower)."""
    from .resorts import LOC_BY_ID
    out: dict[str, dict[str, Derived]] = {}
    ids = sorted(set(point_ids))
    for mid, rk in runs.items():
        rows: dict[str, Derived] = {}
        try:
            stored = archive.get_derived(mid, rk, ids, extra=full)
        except EgressPaused:
            raise
        except Exception:                      # e.g. the table was never created (schema not applied yet): work from the payloads
            stored = {}
        for pid, (snow, extra) in stored.items():
            try:
                rows[pid] = unpack(snow, extra)
            except (ValueError, KeyError, zlib.error):
                pass
        missing = [i for i in ids if i not in rows]
        if missing:
            lazy = archive.get_run_lazy(mid, rk, missing)
            for pid in lazy:
                rows[pid] = derive_point(lazy[pid], LOC_BY_ID[pid], full=full)
        out[mid] = rows
    return out


def main(argv=None) -> int:
    """python -m app.derive --from data/archive.db --to "$SNOW_DB_URL" --schema snow [--days 14]

    Build the derived rows of the runs in a local SQLite archive and write them to the database. The payloads are read from the
    local file, so nothing is read from the remote database (its read allowance is limited). Runs the remote database holds that the
    file does not are derived by the data job's own `derive` step."""
    import argparse
    import os
    import sys
    from .archive import Archive
    from .ingest import MODELS
    ap = argparse.ArgumentParser(prog="python -m app.derive", description=(main.__doc__ or "").strip().splitlines()[0])
    ap.add_argument("--from", dest="src", required=True, help="path of the SQLite archive (opened read-only)")
    ap.add_argument("--to", dest="dst", default=os.environ.get("SNOW_DB_URL", ""), help="Postgres URL (default $SNOW_DB_URL)")
    ap.add_argument("--schema", default=os.environ.get("SNOW_DB_SCHEMA", "snow"))
    ap.add_argument("--days", type=float, default=14, help="runs from the last N days (0 = all); default 14")
    args = ap.parse_args(argv)
    if not args.dst:
        print("no destination: pass --to or set SNOW_DB_URL", file=sys.stderr)
        return 2
    from .archive_pg import PgArchive
    src = Archive(args.src, readonly=True)
    dst = PgArchive(args.dst, create_schema=False, schema=args.schema or None)
    try:
        out = fill_missing(dst, MODELS, source=src, days=args.days)
    finally:
        dst.close()
    print(f"derived rows written: {out['rows']} for {out['runs']} runs")
    return 0


if __name__ == "__main__":
    import sys
    sys.exit(main())
