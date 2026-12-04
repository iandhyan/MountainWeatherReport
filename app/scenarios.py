"""Storm scenarios: each model's members grouped by how their snow accumulates, as small stored documents.

The Models tab draws, for every model's newest run, the cumulative snow in 6 hour steps. A model whose members split (some bring
the storm early and big, some late and small) is drawn as one line per group, with the share of members it holds, so the page shows
when each model says the snow lands and how sure it is. The grouping is worked out here, once, by the data job while a run's payloads
are still in memory, and stored in kv `scen/<model>/<resort>` (overwritten on every run, so it never grows). The website reads six
documents of a few kilobytes and draws them; a document that is missing or out of date is rebuilt on request from the stored payload.

Same rules as the rest of the maths: hours are summed WITHIN a member first, then members are compared. Snow is the stats.py snow
(orographic multiplier 1; the page scales it), so the last point of a member's line is that member's total in the daily arrays.
The model's own line is the median (and 10th and 90th percentile) of ALL its members' running totals at each step, taken with
stats.wquantile, the quantile every accumulation view of the site uses, so it agrees with them. The scenario lines are the means of
the member groups.

Steps are 6 hours, ending where the models' own precipitation blocks end (UTC multiples of 6 hours; IFS, GFS and GEM report 3 hour
blocks, AIGEFS 6 hour blocks), like the 3 hour bins of app/hourly.py. A step's time is its END, as a Unix time.

No random numbers and no extra libraries: the same members always give the same groups.
"""
from __future__ import annotations

from zoneinfo import ZoneInfo

import numpy as np

from . import stats
from .derive import LEVELS, level_hourly, parse_members
from .hourly import TZ, _utc_hours

ALGO_VERSION = 2                 # bump when the grouping or the document layout changes: stored documents of another version are ignored
PREFIX = "scen/"
STEP_H = 6
MAX_GROUPS = 3
MIN_SHARE = 0.15                 # a group must hold at least this share of the members (and MIN_MEMBERS of them)
MIN_MEMBERS = 3
MIN_DROP = 0.35                  # splitting into one more group must remove at least this share of the spread
MIN_SPREAD_IN = 0.75             # members closer together than this (rms per daily sample, inches) are one group
FEATURE_EVERY = 4                # the grouping looks at the running total once a day (every 4th 6 hour step)


def key(model_id: str, resort_id: str) -> str:
    return f"{PREFIX}{model_id}/{resort_id}"


# ---------------------------------------------------------------- 6 hour steps
def _steps(times: np.ndarray):
    """-> (starts, ends_utc, ok): for each 6 hour block the first hour index, the Unix time its block ends, and whether the block is
    whole. Hours are stamped at their end, so the hour stamped S falls in the block holding UTC hour S - 1. The first block may be
    part of one (the run starts mid-block); the last one is dropped unless whole."""
    utc = _utc_hours(times, ZoneInfo(TZ))
    blk = (utc - 1) // STEP_H
    starts = np.concatenate(([0], np.flatnonzero(np.diff(blk)) + 1))
    sizes = np.diff(np.concatenate((starts, [len(blk)])))
    ends = (blk[starts] + 1) * STEP_H * 3600
    ok = sizes == STEP_H
    ok[0] = True
    return starts, ends.astype(np.int64), ok


def _cumulative(snow_h: np.ndarray, starts: np.ndarray) -> np.ndarray:
    """members x steps running total. A member missing any hour of a step is NaN from that step on (never a silent zero)."""
    return np.cumsum(np.add.reduceat(snow_h, starts, axis=1), axis=1)


# ---------------------------------------------------------------- grouping
def _kmeans(x: np.ndarray, k: int):
    """Deterministic k-means: start from the member nearest the mean, then the one farthest from the centres so far; 10 passes.
    -> (labels, inertia)."""
    c = [x[np.argmin(((x - x.mean(axis=0)) ** 2).sum(axis=1))]]
    while len(c) < k:
        d = np.min([((x - ci) ** 2).sum(axis=1) for ci in c], axis=0)
        c.append(x[int(np.argmax(d))])
    cen = np.array(c, dtype=float)
    lab = np.zeros(len(x), dtype=int)
    for _ in range(10):
        d = ((x[:, None, :] - cen[None, :, :]) ** 2).sum(axis=2)
        lab = np.argmin(d, axis=1)
        for j in range(k):
            if (lab == j).any():
                cen[j] = x[lab == j].mean(axis=0)
    inertia = float(((x - cen[lab]) ** 2).sum())
    return lab, inertia


def group(cum: np.ndarray) -> np.ndarray:
    """Group label per member (0 .. k-1, k <= MAX_GROUPS) from members x steps running totals. A split is kept only when it removes a
    real share of the spread and leaves every group a real share of the members; weakly different members stay one group."""
    m = cum.shape[0]
    labels = np.zeros(m, dtype=int)
    cols = np.arange(FEATURE_EVERY - 1, cum.shape[1], FEATURE_EVERY)
    cols = cols[np.isfinite(cum[:, cols]).all(axis=0)]
    if m < 2 * MIN_MEMBERS or len(cols) < 2:
        return labels
    x = cum[:, cols]
    prev = float(((x - x.mean(axis=0)) ** 2).sum())
    if (prev / (m * len(cols))) ** 0.5 < MIN_SPREAD_IN:
        return labels
    need = max(MIN_MEMBERS, int(np.ceil(MIN_SHARE * m)))
    for k in range(2, MAX_GROUPS + 1):
        lab, inertia = _kmeans(x, k)
        if np.bincount(lab, minlength=k).min() < need or inertia > (1 - MIN_DROP) * prev:
            break
        labels, prev = lab, inertia
    return labels


# ---------------------------------------------------------------- the document
def _line(v: np.ndarray, n: int) -> list:
    return [round(float(x), 1) if np.isfinite(x) else None for x in v[:n]]


def _quantile(q: float):
    """The site's quantile (stats.wquantile, every member counting once) as a function of one column of values."""
    return lambda v: stats.wquantile(v, np.ones(len(v)), q)


def _nanagg(fn, a: np.ndarray) -> np.ndarray:
    """fn over the finite values of each column (NaN where there are none)."""
    out = np.full(a.shape[1], np.nan)
    for j in range(a.shape[1]):
        col = a[:, j]
        col = col[np.isfinite(col)]
        if col.size:
            out[j] = fn(col)
    return out


def build(times: np.ndarray, snow_by_level: dict) -> dict | None:
    """The stored document of one model's run at one point, from the hourly snow ({level: members x hours}) on `times`
    (datetime64[h], local wall clock). None when there is not a whole step to show.

        {"t0": Unix time the first step ends, "step": seconds, "n": steps, "members": M,
         "levels": {level: {"mean": [...], "p10": [...], "p50": [...], "p90": [...],
                            "groups": [{"w": share of members, "n": members, "cum": [...]}]}}}

    Lines are running totals in inches from the first hour, rounded to 0.1, `null` where a line has no data (a model that stops
    early). Groups are the same members at every level (found at "mid") and come largest total first."""
    if not snow_by_level or len(times) < 2:
        return None
    starts, ends, ok = _steps(times)
    whole = np.flatnonzero(~ok)
    nb = int(whole[0]) if whole.size else len(starts)
    if nb < 1:
        return None
    cums = {lv: _cumulative(s, starts)[:, :nb] for lv, s in snow_by_level.items()}
    ref = cums.get("mid", next(iter(cums.values())))
    n = 0
    for j in range(nb):
        if np.isfinite(ref[:, j]).any():
            n = j + 1
    if n < 1:
        return None
    labels = group(ref[:, :n])
    k = int(labels.max()) + 1
    order = sorted(range(k), key=lambda g: -_last(_nanagg(np.mean, ref[labels == g, :n])))
    levels = {}
    for lv in LEVELS:
        if lv not in cums:
            continue
        c = cums[lv][:, :n]
        levels[lv] = {"mean": _line(_nanagg(np.mean, c), n),
                      "p10": _line(_nanagg(_quantile(0.1), c), n),
                      "p50": _line(_nanagg(_quantile(0.5), c), n),
                      "p90": _line(_nanagg(_quantile(0.9), c), n),
                      "groups": [{"w": round(float((labels == g).mean()), 3), "n": int((labels == g).sum()),
                                  "cum": _line(_nanagg(np.mean, c[labels == g]), n)} for g in order]}
    return {"t0": int(ends[0]), "step": STEP_H * 3600, "n": n, "members": int(ref.shape[0]), "levels": levels}


def _last(v: np.ndarray) -> float:
    f = v[np.isfinite(v)]
    return float(f[-1]) if f.size else 0.0


def from_arrays(times: np.ndarray, precip: np.ndarray, temp: np.ndarray, loc: dict) -> dict | None:
    """The document from members x hours precipitation and temperature (what a payload holds, or the website's hourly arrays)."""
    return build(times, {lv: snow for lv, (_e, snow) in level_hourly(precip, temp, loc).items()})


def from_payload(payload: dict, loc: dict) -> dict | None:
    times, precip, temp = parse_members(payload)
    return from_arrays(times, precip, temp, loc)


# ---------------------------------------------------------------- storing and reading (kv)
def wrap(run_key: str, doc: dict) -> dict:
    return {"v": ALGO_VERSION, "run": run_key, "doc": doc}


def store_run(archive, model_id: str, run_key: str, init_utc: int, payloads) -> int:
    """Group and store the points of a run that has just been fetched (`payloads` = {point_id: payload} or a LazyRun). Only resorts get
    a document: the map-grid and gauge points are never drawn on a resort page. -> documents written."""
    from .resorts import BY_ID
    items = {}
    for pid in payloads:
        if pid not in BY_ID:
            continue
        doc = from_payload(payloads[pid], BY_ID[pid])
        if doc:
            items[key(model_id, pid)] = wrap(run_key, doc)
    return archive.kv_set_many(items)


def lookup(archive, runs: dict, resort_id: str) -> dict:
    """{model_id: doc} of the stored documents of `resort_id` that were built from exactly `runs` ({model_id: run_key}) by this version
    of the grouping. Anything else is left out (the caller rebuilds it)."""
    got = archive.kv_get_many([key(m, resort_id) for m in runs])
    out = {}
    for m, rk in runs.items():
        w = got.get(key(m, resort_id))
        if w and w.get("v") == ALGO_VERSION and w.get("run") == rk and w.get("doc"):
            out[m] = w["doc"]
    return out


def repair(archive, newest: dict | None = None) -> dict:
    """Build the documents of the newest run of every model that are missing or out of date, from the stored payloads (the first pass
    after this was added; a pass that failed half way). Reads payloads only for those. -> {"runs": n, "docs": n}."""
    from .resorts import BY_ID
    if newest is None:
        from .aggregate import newest as _newest
        newest = _newest(archive)
    done = {"runs": 0, "docs": 0}
    for mid, info in newest.items():
        have = archive.kv_get_many([key(mid, r) for r in BY_ID])
        need = [r for r in BY_ID if not ((w := have.get(key(mid, r))) and w.get("v") == ALGO_VERSION and w.get("run") == info["key"])]
        need = sorted(set(need) & archive.stored_points(mid, info["key"]))
        if not need:
            continue
        done["docs"] += store_run(archive, mid, info["key"], info["init_utc"], archive.get_run_lazy(mid, info["key"], need))
        done["runs"] += 1
    return done
