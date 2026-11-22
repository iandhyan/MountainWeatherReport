"""Datasets built from archived ensemble runs: member x day matrices, audit numbers, run lookup.

`assemble()` turns one set of archived payloads (one run per model) into a Dataset. The live view
uses the newest run of each model; history.py rebuilds older run sets the same way so that
forecasts from different days can be compared on the same calendar dates.
"""
from __future__ import annotations

import threading
import time
from collections import OrderedDict
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone

import numpy as np

from . import stats
from .archive import Archive
from .derive import LEVELS, Derived, derive_point, load_rows, parse_members, unpack as unpack_derived   # noqa: F401 (re-exported)
from .fetch import FORECAST_URL, Client, FetchError
from .ingest import DAYS_AHEAD, MODEL_NAME, MODELS, N_DAYS, TZ, Ingestor
from .resorts import LOC_BY_ID, LOCS

LEGACY_BUCKETS = [(1, 5), (6, 10), (11, 15)]
MODEL_LABELS = [m["name"] for m in MODELS]




@dataclass
class LocData:
    id: str
    model_idx: np.ndarray
    snow1: np.ndarray               # members x days at mid-mountain, orographic = 1
    snow_lv: dict | None = None     # level -> members x days (resorts: base / mid / top)
    elig_lv: dict | None = None     # level -> liquid that falls as snow, members x days
    precip_d: np.ndarray | None = None
    snowline: np.ndarray | None = None   # members x days, rain/snow line in metres, precipitation-weighted (wet days only)
    snowline_day: np.ndarray | None = None   # members x days, rain/snow line in metres, mean over the whole day
    times: np.ndarray | None = None
    precip_h: np.ndarray | None = None
    temp_h: np.ndarray | None = None
    elig: np.ndarray | None = None
    hi: np.ndarray | None = None
    lo: np.ndarray | None = None
    grid: tuple | None = None       # model grid cell (lat, lon) the API snapped to
    half_lv: dict | None = None     # level -> members x half-days (AM/PM) of snow at orographic 1, for the map (stitched datasets only)


@dataclass
class Dataset:
    dates: list
    horizon: int
    locs: dict                      # id -> LocData (resorts and extra points)
    runs: dict                      # model id -> {"key", "init_utc", "fetched_at"}
    audit: dict | None = None
    built_at: float = 0.0
    full: bool = True


def pick(rd: LocData, level: str = "mid", models=None):
    """(snow members x days, model_idx) for one elevation level and an optional set of model indexes.
    Points only have mid-mountain data, so any level falls back to mid for them."""
    snow = (rd.snow_lv or {}).get(level, rd.snow1)
    idx = rd.model_idx
    if models is not None:
        keep = np.isin(idx, list(models))
        snow, idx = snow[keep], idx[keep]
    return snow, idx


def assemble(runs: dict[str, dict[str, dict]], run_info: dict | None = None, full: bool = True,
             only: frozenset | set | None = None) -> Dataset | None:
    """runs[model_id][location_id] = API payload. Returns None if nothing usable. `only` limits the build to those location ids
    (the history views need just the resorts, which is a third of the points and so a third of the decoding).
    `runs[model_id]` may be a LazyRun: payloads are then decoded one at a time and not kept, which is what keeps the peak
    memory of a web process well under the size of all decoded payloads together."""
    # pass 1: the first hour of every payload and the union of all their hours (no payload is kept)
    starts, master = [], np.array([], dtype="datetime64[h]")
    for by in runs.values():
        times_of = getattr(by, "times", None)             # a LazyRun reads just the time axis without decoding the whole payload
        for lid in by:
            if only is not None and lid not in only:
                continue
            t = np.array(times_of(lid) if times_of else by[lid]["hourly"]["time"], dtype="datetime64[h]")
            starts.append(t[0])
            master = np.union1d(master, t)
    if not starts:
        return None
    anchor = max(starts).astype("datetime64[D]").astype(object)
    # Day 1 is the first day of the payload (today when it was fetched). Its precipitation hours (stamps 01:00 to 24:00) are all present.
    dates = [anchor + timedelta(days=i) for i in range(N_DAYS)]
    didx_p = stats.day_index(master, dates, 1)
    didx_t = stats.day_index(master, dates, 0)
    D = len(dates)

    locs: dict[str, LocData] = {}
    for loc in LOCS:
        if only is not None and loc["id"] not in only:
            continue
        parts, midx, grid = [], [], None
        for k, m in enumerate(MODELS):
            p = runs.get(m["id"], {}).get(loc["id"])
            if not p:
                continue
            times, precip, temp = parse_members(p)
            pos = {t: i for i, t in enumerate(times)}
            cols = np.array([pos.get(t, -1) for t in master])
            pad = lambda a: np.where(cols[None, :] >= 0, a[:, np.clip(cols, 0, None)], np.nan)
            parts.append((pad(precip), pad(temp)))
            midx += [k] * precip.shape[0]
            grid = grid or (p.get("latitude"), p.get("longitude"))
        if not parts:
            continue
        precip_h = np.vstack([a for a, _ in parts])
        temp_h = np.vstack([b for _, b in parts])
        z_mid = loc["elev_m"]
        zs = {"base": loc.get("base_m"), "mid": z_mid, "top": loc.get("top_m")}
        snow_lv, elig_lv = {}, {}
        for lv, z in zs.items():
            if z is None:
                continue
            t_lv = temp_h if lv == "mid" else stats.temp_at(temp_h, z_mid, z)
            e_h = stats.hourly_eligible_liquid(precip_h, t_lv)
            snow_lv[lv] = stats.daily_sum(e_h * stats.snow_ratio(t_lv), didx_p, D, 23)
            if full:
                elig_lv[lv] = stats.daily_sum(e_h, didx_p, D, 23)
        # A compact dataset (full=False: older runs for the history views, one per stored state and all kept in memory) holds
        # only the snow totals; liquid, precipitation and the rain/snow line are used on the live dataset alone.
        ld = LocData(id=loc["id"], model_idx=np.array(midx), snow1=snow_lv["mid"], snow_lv=snow_lv,
                     elig_lv=elig_lv if full else None,
                     precip_d=stats.daily_sum(precip_h, didx_p, D, 23) if full else None,
                     snowline=stats.daily_snow_line(precip_h, temp_h, z_mid, didx_p, D) if full else None,
                     snowline_day=stats.daily_mean_snow_line(temp_h, z_mid, didx_t, D) if full else None, grid=grid)
        if full:
            elig_h = stats.hourly_eligible_liquid(precip_h, temp_h)
            ld.times, ld.precip_h, ld.temp_h = master, precip_h, temp_h
            ld.elig = elig_lv["mid"]
            ld.hi = stats.daily_extreme(temp_h, didx_t, D, np.max, 24)
            ld.lo = stats.daily_extreme(temp_h, didx_t, D, np.min, 24)
        locs[loc["id"]] = ld
    if not locs:
        return None
    # a model flagged may_end_early (WeatherNext 2) must never shorten the horizon of the others
    early = {k for k, m in enumerate(MODELS) if m.get("may_end_early")}
    horizon = min(stats.common_horizon(ld.snow1[~np.isin(ld.model_idx, list(early))]) for ld in locs.values())
    return Dataset(dates=dates, horizon=horizon, locs=locs, runs=run_info or {}, built_at=time.time(), full=full)


def _shifted(a: np.ndarray, shift: int, width: int) -> np.ndarray:
    """Columns `shift..` of `a` placed at column 0 of a `width`-wide array, NaN where the row has no data."""
    out = np.full((a.shape[0], width), np.nan)
    n = min(a.shape[1] - shift, width)
    if n > 0:
        out[:, :n] = a[:, shift:shift + n]
    return out


def stitch(rows: dict[str, dict[str, Derived]], run_info: dict | None = None, full: bool = True,
           only: frozenset | set | None = None) -> Dataset | None:
    """rows[model_id][location_id] = the derived arrays of that point (app/derive.py). Returns None if nothing usable.
    The same Dataset `assemble` builds from the payloads, without decoding any: the rows are lined up on one calendar (day 1 is
    the latest first day of any row, so every model's day d is the same date) and stacked over models. `full=False` needs only the
    snow arrays (`unpack(snow_blob)`), which is what the history views read; `full=True` needs the whole row. The hourly arrays
    (`times`, `precip_h`, `temp_h`) are not part of a stitched dataset: see `Service.hourly_detail`."""
    starts = [r.d0 for by in rows.values() for lid, r in by.items() if only is None or lid in only]
    if not starts:
        return None
    anchor = max(starts)
    dates = [anchor + timedelta(days=i) for i in range(N_DAYS)]
    D = len(dates)
    locs: dict[str, LocData] = {}
    for loc in LOCS:
        if only is not None and loc["id"] not in only:
            continue
        snow: dict[str, list] = {}
        extra: dict[str, list] = {}
        midx, grid = [], None
        for k, m in enumerate(MODELS):
            r = rows.get(m["id"], {}).get(loc["id"])
            if r is None:
                continue
            shift = (anchor - r.d0).days
            for lv, a in r.snow.items():
                snow.setdefault(lv, []).append(_shifted(a, shift, D))
            if full:
                for name, a in (r.extra or {}).items():
                    extra.setdefault(name, []).append(_shifted(a, shift * 2 if name.startswith("half.") else shift,
                                                               2 * D if name.startswith("half.") else D))
            midx += [k] * r.n_members
            grid = grid or r.grid
        if not snow:
            continue
        snow_lv = {lv: np.vstack(v) for lv, v in snow.items()}
        ld = LocData(id=loc["id"], model_idx=np.array(midx), snow1=snow_lv["mid"], snow_lv=snow_lv, grid=grid)
        if full:
            ex = {name: np.vstack(v) for name, v in extra.items()}
            ld.elig_lv = {lv: ex["elig." + lv] for lv in snow_lv}
            ld.half_lv = {lv: ex["half." + lv] for lv in snow_lv}
            ld.precip_d, ld.snowline, ld.snowline_day = ex["precip_d"], ex["snowline"], ex["snowline_day"]
            ld.elig, ld.hi, ld.lo = ld.elig_lv["mid"], ex["hi"], ex["lo"]
        locs[loc["id"]] = ld
    if not locs:
        return None
    early = {k for k, m in enumerate(MODELS) if m.get("may_end_early")}
    horizon = min(stats.common_horizon(ld.snow1[~np.isin(ld.model_idx, list(early))]) for ld in locs.values())
    return Dataset(dates=dates, horizon=horizon, locs=locs, runs=run_info or {}, built_at=time.time(), full=full)


def _legacy_total(snow_h: np.ndarray, times: np.ndarray, dates: list) -> dict:
    """Faithful replica of basefile.py's Total: unshifted day grouping, partial days summed
    (min_count=1), a window requires all of its days, Total requires all three windows."""
    didx = stats.day_index(times, dates, 0)
    m = snow_h.shape[0]
    daily = np.full((m, len(dates)), np.nan)
    for d in range(len(dates)):
        block = snow_h[:, didx == d]
        if block.shape[1]:
            has = (~np.isnan(block)).any(axis=1)
            daily[has, d] = np.nansum(block[has], axis=1)
    tot = np.zeros(m)
    ok = np.ones(m, dtype=bool)
    for a, b in LEGACY_BUCKETS:
        sel = daily[:, a - 1:b]
        full = (~np.isnan(sel)).sum(axis=1) == (b - a + 1)
        ok &= full
        tot += np.where(full, np.nansum(sel, axis=1), 0)
    vals = tot[ok]
    if not len(vals):
        return {"n": 0, "p10": None, "p50": None, "p90": None}
    q = np.quantile(vals, [0.1, 0.5, 0.9])
    return {"n": int(ok.sum()), "p10": round(float(q[0]), 3), "p50": round(float(q[1]), 3), "p90": round(float(q[2]), 3)}


def _runlen(full: np.ndarray) -> int:
    n = 0
    while n < len(full) and full[n]:
        n += 1
    return n


def _mean_total(a: np.ndarray) -> float:
    """Mean window total over the members that have every day (a member whose data ends early is left out, not counted as 0)."""
    tot = a.sum(axis=1)
    return float(np.mean(tot[~np.isnan(tot)])) if (~np.isnan(tot)).any() else float("nan")


def _r3(x: float):
    return None if x != x else round(float(x), 3)


def audit(ds: Dataset, deterministic: dict | None) -> dict:
    per, cells = {}, {}
    horizon, dates = ds.horizon, ds.dates
    h = max(horizon, 1)
    for lid, rd in ds.locs.items():
        snow_h = stats.hourly_snow(rd.precip_h, rd.temp_h)
        legacy = _legacy_total(snow_h, rd.times, dates[1:])        # basefile.py's days start tomorrow, so the replica does too
        unshifted = stats.daily_sum(snow_h, stats.day_index(rd.times, dates, 0), len(dates), 24)
        new_tot = _mean_total(rd.snow1[:, :h])
        old_tot = _mean_total(unshifted[:, :h])
        by_model, cover = [], []
        for k, name in enumerate(MODEL_LABELS):
            sel = rd.model_idx == k
            if sel.any():
                by_model.append({"model": name, "members": int(sel.sum()),
                                 "liquid_in": _r3(_mean_total(rd.precip_d[sel][:, :h])),
                                 "snow_in": _r3(_mean_total(rd.snow1[sel][:, :h]))})
                cover.append({"model": name, "complete_days": _runlen(~np.isnan(rd.snow1[sel]).any(axis=0))})
        per[lid] = {"legacy_total": legacy, "new_total_mean": _r3(new_tot),
                    "unshifted_total_mean": _r3(old_tot), "by_model": by_model, "model_coverage": cover}
        cells.setdefault(rd.grid, []).append(lid)

    ratio = {}
    e = [x for r in per.values() for x in r["by_model"] if x["model"] == MODEL_LABELS[0]]
    g = [x for r in per.values() for x in r["by_model"] if x["model"] == MODEL_LABELS[1]]
    if e and g:
        ratio = {"ecmwf_liquid_in": round(float(np.mean([x["liquid_in"] for x in e])), 3),
                 "gfs_liquid_in": round(float(np.mean([x["liquid_in"] for x in g])), 3)}
        ratio["ratio"] = round(ratio["ecmwf_liquid_in"] / ratio["gfs_liquid_in"], 2) if ratio["gfs_liquid_in"] else None
    return {"per_resort": per, "cell_groups": [sorted(v) for v in cells.values()], "model_ratio": ratio,
            "deterministic": deterministic}


def compute_audit(archive, run_info: dict, deterministic: dict | None, point_ids) -> dict | None:
    """`audit` of the runs in `run_info`, worked out from their stored payloads (it needs the hourly series)."""
    runs = {mid: archive.get_run_lazy(mid, i["key"], point_ids) for mid, i in run_info.items()}
    ds = assemble(runs, run_info, full=True)
    return audit(ds, deterministic) if ds is not None else None


class Service:
    """Owns the archive, the poller and the current dataset. Reads never touch the network."""

    def __init__(self, archive: Archive, offline: bool = False, poll: bool = True, watch_s: float = 0, extra_locs=()):
        """`watch_s` > 0: a process that never ingests (the web tier) re-checks the archive that long between looks for a newer
        run, because another process (the ingest job) is the one adding them. `extra_locs`: further points to fetch and store (the
        SNOTEL verification stations); they are not in LOCS, so they never become part of the dataset."""
        self.archive = archive
        self._dataset_ids = [loc["id"] for loc in LOCS]            # what assemble() reads from a run; extra_locs never reach the dataset
        self.client = Client(archive, offline=offline)
        self.ingestor = Ingestor(archive, self.client, list(LOCS) + list(extra_locs), on_new=self.reload)
        self.offline, self.poll, self.watch_s = offline, poll, watch_s
        self.dataset: Dataset | None = None
        self.error: str | None = None
        self.loading = False                        # the first dataset is being built in the background (start(background=True))
        self.progress = {"done": 0, "total": 0, "label": ""}   # what reload() is doing, for the loading screen
        self.after_reload = None                    # optional callable, run in its own thread after every successful reload
        self._lock = threading.Lock()
        self._hourly: OrderedDict = OrderedDict()           # hourly_detail results, newest last
        self._hourly_lock = threading.Lock()
        self._stop = threading.Event()

    # ---- lifecycle ----
    def start(self, background: bool = False) -> None:
        """`background=True` returns at once and builds the first dataset in a thread, so the web server answers (page shell,
        /healthz, a status with real progress) while the archive is read. Requests that need data get 503 until it is ready."""
        if background:
            self.loading = True
            threading.Thread(target=self._initial_load, daemon=True).start()
        else:
            self._initial_load()
        if self.poll and not self.offline:
            self.ingestor.start()
            threading.Thread(target=self._deterministic_later, daemon=True).start()
        if self.watch_s > 0:
            self._stop.clear()
            threading.Thread(target=self._watch, daemon=True).start()

    def _initial_load(self) -> None:
        try:
            self.reload()
        except Exception as e:                      # archive unreachable at startup: come up empty, the watcher keeps trying
            self.error = f"{type(e).__name__}: {e}"
        finally:
            self.loading = False

    def stop(self) -> None:
        self._stop.set()

    def version(self):
        """Identity of the loaded dataset (None before there is one); response caches are valid only for one version."""
        ds = self.dataset
        return None if ds is None else (ds.built_at, tuple(sorted((m, i["key"]) for m, i in ds.runs.items())))

    def newer_run_stored(self) -> bool:
        """True when the archive holds a different newest run for any model than the loaded dataset was built from."""
        have = {mid: i["key"] for mid, i in self.dataset.runs.items()} if self.dataset else {}
        now = {}
        for m in MODELS:
            r = self.latest_run(m["id"])
            if r:
                now[m["id"]] = r["run_key"]
        return bool(now) and now != have

    def _watch(self) -> None:
        while not self._stop.wait(self.watch_s if self.dataset else min(self.watch_s, 30)):
            try:
                if self.loading:                    # the first load is still running: do not build a second dataset beside it
                    continue
                if self.newer_run_stored():
                    self.reload()
                self.error = None
            except Exception as e:                  # keep serving the loaded dataset
                self.error = f"{type(e).__name__}: {e}"

    def _deterministic_later(self) -> None:
        """The one-time liquid cross-check needs a network call, so it never sits on the startup path."""
        if self.archive.kv_get("deterministic_check") or self.dataset is None:
            return
        if self._deterministic(self.dataset, fetch=True):
            self.reload()

    @property
    def state(self) -> str:
        if self.dataset:
            return "ready"
        if self.loading:
            return "loading"
        if self.error:
            return "error"
        return "loading" if self.ingestor.state in ("idle", "checking") and not self.ingestor.last_error else "error"

    def latest_run(self, model_id: str) -> dict | None:
        """Newest stored run of a model (ties on the cycle time go to the most recently fetched key)."""
        rs = self.archive.runs(model_id)
        if not rs:
            return None
        return max(rs, key=lambda r: (r["init_utc"], r["fetched_at"]))

    def reload(self) -> None:
        with self._lock:
            keys, info, rows = {}, {}, {}
            total = len(MODELS) + 1
            for i, m in enumerate(MODELS):
                self.progress = {"done": i, "total": total, "label": f"Reading {m['name']}"}
                r = self.latest_run(m["id"])
                if r:
                    # the derived arrays of the points the dataset is built from (the data job stored them when the run landed);
                    # a point without a row is derived from its payload. A run read before is already held by the archive's
                    # memo and disk cache, so a reload costs one model's run, not six.
                    rows.update(load_rows(self.archive, {m["id"]: r["run_key"]}, self._dataset_ids, full=True))
                    keys[m["id"]] = r["run_key"]
                    info[m["id"]] = {"key": r["run_key"], "init_utc": r["init_utc"], "fetched_at": r["fetched_at"],
                                     "name": m["name"]}
            self.progress = {"done": len(MODELS), "total": total, "label": "Building the forecast tables"}
            ds = stitch(rows, info, full=True)
            if ds is None:
                return
            self.dataset = ds
            self._hourly.clear()
            self.error = None
            self.progress = {"done": total, "total": total, "label": "Ready"}
        cb = self.after_reload
        if cb is not None:
            threading.Thread(target=cb, daemon=True).start()

    # ---- what the stitched dataset does not hold ----
    def get_audit(self) -> dict | None:
        """The Method page's cross-checks. The data job stores them with the run keys they were built from (`agg/audit`); a copy
        built from other runs is not used, and this process then works the numbers out from the stored payloads itself."""
        ds = self.dataset
        if ds is None:
            return None
        if ds.audit is not None:
            return ds.audit
        keys = {m: i["key"] for m, i in ds.runs.items()}
        stored = self.archive.kv_get("agg/audit")
        if stored and stored.get("runs") == keys:
            ds.audit = stored["audit"]
        else:
            ds.audit = compute_audit(self.archive, ds.runs, self._deterministic(ds, fetch=False), self._dataset_ids)
        return ds.audit

    HOURLY_KEEP = 4                                  # resorts whose hourly arrays are kept (a few MB each)

    def hourly_detail(self, lid: str) -> LocData | None:
        """One point with its hourly arrays (`times`, `precip_h`, `temp_h`), read from the stored payloads of the loaded runs. The
        stitched dataset holds daily arrays only; the hourly views (an hour-by-hour day, the next five days) need these for one
        point at a time, and a payload read once stays on the disk cache."""
        ds = self.dataset
        if ds is None or lid not in ds.locs:
            return None
        rd = ds.locs[lid]
        if rd.times is not None:
            return rd
        key = (lid, tuple(sorted((m, i["key"]) for m, i in ds.runs.items())))
        with self._hourly_lock:
            if key in self._hourly:
                self._hourly.move_to_end(key)
                return self._hourly[key]
        runs = {mid: self.archive.get_run_lazy(mid, i["key"], [lid]) for mid, i in ds.runs.items()}
        one = assemble(runs, ds.runs, full=True, only={lid})
        full = one.locs.get(lid) if one else None
        with self._hourly_lock:
            self._hourly[key] = full
            while len(self._hourly) > self.HOURLY_KEEP:
                self._hourly.popitem(last=False)
        return full

    # ---- one-time deterministic precipitation check (stored once, never refetched) ----
    def _deterministic(self, ds: Dataset, fetch: bool = False) -> dict | None:
        stored = self.archive.kv_get("deterministic_check")
        if stored or not fetch:
            return stored
        rid = "arapahoe-basin"
        rd = ds.locs.get(rid)
        if rd is None or ds.horizon < 1 or self.offline or self.client.cooldown_s():
            return None
        r = LOC_BY_ID[rid]
        params = {"latitude": r["lat"], "longitude": r["lon"], "elevation": r["elev_m"], "hourly": "precipitation",
                  "models": "ecmwf_ifs025", "forecast_days": DAYS_AHEAD + 1, "timezone": TZ, "precipitation_unit": "inch"}
        try:
            data = self.client.get_json(FORECAST_URL, params, "forecast", "deterministic check")
        except FetchError:
            return None
        h = data["hourly"]
        times = np.array(h["time"], dtype="datetime64[h]")
        p = np.array([[np.nan if v is None else v for v in h["precipitation"]]], dtype=float)
        det = stats.daily_sum(p, stats.day_index(times, ds.dates, 1), len(ds.dates), 23)[0, :ds.horizon]
        ens = np.nanmean(rd.precip_d[rd.model_idx == 0][:, :ds.horizon], axis=0)
        if np.isnan(det).any() or not np.isfinite(ens).all() or ens.sum() == 0:
            return None
        out = {"days": int(ds.horizon), "deterministic_in": round(float(det.sum()), 3),
               "ensemble_mean_in": round(float(ens.sum()), 3), "ratio": round(float(det.sum() / ens.sum()), 2),
               "checked_at": datetime.now(timezone.utc).isoformat(timespec="minutes")}
        self.archive.kv_put_once("deterministic_check", out)
        return out
