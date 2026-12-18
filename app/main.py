"""FastAPI app: serves the HTML pages and JSON for every calculation.

Run:  python -m uvicorn app.main:app --port 8000
Env:  see app/config.py (SNOW_ROLE, SNOW_OFFLINE, SNOW_POLL, SNOW_RADAR, SNOW_PATTERN, SNOW_SNOTEL, SNOW_HRRR,
      SNOW_ARCHIVE, SNOW_DB_URL, SNOW_STORAGE, SNOW_CONTACT, ...); a .env file in the repo root is read too.

Every forecast number comes from the write-once archive. The only network traffic is the background pollers
(forecast run-time files plus a forecast request when a new run appears, SNOTEL once per completed day) and the radar builder.
"""
from __future__ import annotations

import base64
import os
import threading
import time
from contextlib import asynccontextmanager
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Literal

import numpy as np
from fastapi import Depends, FastAPI, HTTPException, Query
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles

from . import aggregate, answers, derive, geo, hourly, metrics, rollup, scenarios, snowreport, stats, terrain, verify
from .archive import open_archive
from .egress import METER as EGRESS, EgressPaused
from .blobstore import open_store
from .cache import ResponseCache, cached
from .config import settings
from .history import History
from .hrrr import HOURS as HRRR_HOURS, Hrrr, day_totals, interp_cum
from .ingest import AI_MODELS, MODEL_NAME, MODELS, N_DAYS
from . import pattern as pat
from .radar import RadarService, make_router
from .resorts import BY_ID, I70, LOC_BY_ID, LOCS, POINTS, RESORTS, picker_payload
from .security import (RateLimiter, add_rate_limit, add_security_headers, make_metrics_guard, make_refresh_guard, public_error,
                       public_status, refresh_mode)
from .service import LEVELS, Service, pick
from .snotel import Snotel, local_midnight_ts, local_today
from .stations import station_points

ROOT = Path(__file__).resolve().parent.parent
STATIC = ROOT / "static"
PAGES = STATIC / "pages"
OFFLINE = settings.offline

archive = open_archive(settings)
STATIONS = station_points(settings.verify_stations)          # SNOTEL gauges with their own forecast point, for model performance
svc = Service(archive, offline=OFFLINE, poll=settings.poll, watch_s=settings.watch_s, extra_locs=STATIONS)
hist = History(archive)
snotel = Snotel(archive, svc.client, extra=[s["triplet"] for s in STATIONS])
hrrr = Hrrr(archive, LOCS)
radar = RadarService(store=open_store(settings, "radar"), follow=settings.role == "web")
pattern = pat.Pattern(store=open_store(settings, "pattern"), keep=settings.pattern_keep)
RADAR_ON = settings.radar
SNOTEL_ON = settings.snotel
HRRR_ON = settings.hrrr
PATTERN_ON = settings.pattern
refresh_guard = make_refresh_guard(settings)
metrics_guard = make_metrics_guard(settings)
cache = ResponseCache(settings.cache_mb * 1024 * 1024, max_misses=settings.max_misses) if settings.cache_mb > 0 else None


def _cache():
    return cache


def _snap(x, step: float, lo: float, hi: float) -> float:
    return min(hi, max(lo, round(round(x / step) * step, 4)))


def snap_params(kw: dict) -> dict:
    """Make near-identical requests the same request. The pages only ever send a handful of settings (threshold 1/3/6, large-event
    5 values, orographic 1.0 to 1.6 in tenths), but the API takes any float, and each distinct value was a new cache entry and a new
    computation: a loop of `?threshold=3.0001`, `3.0002`, ... would never hit the cache. Values snap to the nearest step the pages
    use (unchanged for everything they send); `models` and `resorts` become sorted, de-duplicated lists; a map point snaps to a
    quarter degree (the forecast grid is half a degree). Unknown names are kept so the route still answers 422 for them."""
    out = dict(kw)
    if isinstance(out.get("threshold"), (int, float)):
        out["threshold"] = _snap(out["threshold"], 0.5, 0.5, 60.0)
    if isinstance(out.get("tt"), (int, float)):
        out["tt"] = _snap(out["tt"], 1.0, 1.0, 200.0)
    if isinstance(out.get("orog"), (int, float)):
        out["orog"] = _snap(out["orog"], 0.1, 0.5, 2.0)
    if isinstance(out.get("lat"), (int, float)):
        out["lat"] = _snap(out["lat"], 0.25, 20.0, 65.0)
    if isinstance(out.get("lon"), (int, float)):
        out["lon"] = _snap(out["lon"], 0.25, -170.0, -60.0)
    if isinstance(out.get("models"), str):
        want = sorted({x for x in out["models"].split(",") if x})
        out["models"] = "" if want == sorted(MODEL_IDS) else ",".join(want)
    if isinstance(out.get("resorts"), str):
        out["resorts"] = ",".join(sorted({x for x in out["resorts"].split(",") if x}))
    return out


# Answers built only from the loaded dataset stay valid until a new run changes it; answers that also read the database
# (history, HRRR, SNOTEL, rollups) are reused for SNOW_CACHE_TTL_S as well. See app/cache.py.
by_dataset = cached(_cache, svc.version, ttl=1800, normalize=snap_params)
by_dataset_and_db = cached(_cache, svc.version, ttl=settings.cache_ttl_s, normalize=snap_params)
hourly_cache = cached(_cache, svc.version, ttl=300, normalize=snap_params)              # depends on the clock, so it expires on its own
by_time = cached(_cache, None, ttl=300, normalize=snap_params)                          # pattern cycles arrive every few hours
limiter = RateLimiter(settings.rate_limit) if settings.rate_limit > 0 else None
page_limiter = RateLimiter(settings.static_rate_limit) if settings.static_rate_limit > 0 else None      # pages and static files: much looser

_housekeeping_lock = threading.Lock()


def housekeeping() -> None:
    """Summarise new forecast days into the rollups, then prune per SNOW_RETENTION_DAYS. One at a time, never raises.
    (The web tier does neither: the ingest job does.)"""
    if settings.role != "all" or not _housekeeping_lock.acquire(blocking=False):
        return
    try:
        derive.fill_missing(archive, MODELS)                 # runs stored before the derived rows existed (new runs get theirs when fetched)
        aggregate.run(archive, hist)                         # the default answers and the audit for the newest runs (the data job does this on a hosted site)
        scenarios.repair(archive)                            # the Models tab's storm scenarios of the newest runs, when missing
    except Exception:
        pass
    try:
        verify.update(archive, settings, MODELS)             # before the prune: record what the runs said about each station
    except Exception:
        pass
    try:
        rollup.post_ingest(archive, hist, settings.retention_days, settings.rollup_days)
    except Exception:
        pass
    finally:
        _housekeeping_lock.release()


def _on_new_runs() -> None:
    svc.reload()
    threading.Thread(target=housekeeping, daemon=True).start()


def prewarm() -> None:
    """After every dataset load: fill the caches for what the first visitor asks for (the default Outlook view and the
    run-over-run comparison behind it), so that visitor does not pay for building it. Never raises."""
    try:
        d = svc.dataset
        if d is None:
            return
        metrics.METRICS.mark_ready()
        if cache is not None:
            cache.purge(svc.version())
        hist.states()
        pm = hist.previous_models(d.runs, 24)
        for keys in pm or ():
            hist.dataset_for(keys)
        if cache is not None:
            default = dict(start=1, end=d.horizon, threshold=3.0, tt=12.0, orog=1.0, weight="run", level="mid", models="")
            meta()
            outlook(**default)
            for region in geo.REGIONS:               # a region no stored run covers yet has nothing to warm
                try:
                    frames(metric="median", region=region, **{k: v for k, v in default.items() if k != "threshold"})
                except HTTPException:
                    pass
            for rid in RESORT_IDS:                  # the default tab of every resort page, so clicking through resorts is instant
                if rid in d.locs:
                    resort(rid=rid, **default)
            changes(**default)                      # last and slowest: the run history; the states it builds stay memoised for later reloads
    except Exception:
        pass


svc.ingestor.on_new = _on_new_runs
svc.after_reload = prewarm


@asynccontextmanager
async def lifespan(_: FastAPI):
    svc.start(background=settings.role == "web")
    threading.Thread(target=housekeeping, daemon=True).start()       # also backfills rollups for runs stored before this existed
    if RADAR_ON:
        radar.schedule()
    if SNOTEL_ON:
        snotel.start()
    if HRRR_ON:
        hrrr.start()
    if PATTERN_ON:
        pattern.start()
    yield
    svc.ingestor.stop()
    svc.stop()
    snotel.stop()
    hrrr.stop()
    pattern.stop()


# a public site has no interactive API docs: they list every route (the closed ones too), load their script from a CDN and are not rate limited
app = FastAPI(title="Rope Drop Report", lifespan=lifespan,
              **({"docs_url": None, "redoc_url": None, "openapi_url": None} if settings.public else {}))


@app.exception_handler(EgressPaused)
async def _reads_paused(request, exc):
    """The read budget for this month or day is spent (app/egress.py): say so instead of failing with a 500."""
    return JSONResponse({"detail": {"paused": True, "reason": str(exc)}}, status_code=503, headers={"Retry-After": "3600"})
app.add_middleware(GZipMiddleware, minimum_size=20000)


# Files that change only when someone rebuilds them by hand (the vendored libraries and fonts, the terrain elevation tiles and trail
# geometry) are kept by browsers for a day; without this a returning visitor, or a script, fetched every one of them again each time.
STATIC_KEEP = ("/static/vendor/", "/static/data/")


@app.middleware("http")
async def revalidate_static(request, call_next):
    """Our own scripts and styles are re-checked on every load (a cheap ETag check), so an edited file is never served stale; files
    that never change under their name are cached for a day (and cost nothing on a repeat visit)."""
    resp = await call_next(request)
    path = request.url.path
    if path.startswith("/static/"):
        resp.headers["Cache-Control"] = "public, max-age=86400" if path.startswith(STATIC_KEEP) else "no-cache"
    return resp


if limiter is not None or page_limiter is not None:
    add_rate_limit(app, limiter, page_limiter)
if settings.public:
    add_security_headers(app)


metrics.add_measurement(app)       # last, so it is outermost: it also times the rate limiter and the compression layer

app.mount("/static", StaticFiles(directory=STATIC), name="static")
app.include_router(make_router(radar, refresh_guard, public=settings.public))

WeightMode = Literal["run", "model"]
Level = Literal["base", "mid", "top"]
Region = Literal["rockies", "california", "northeast"]          # the map grids, see app/geo.py
RESORT_IDS = [r["id"] for r in RESORTS]
LOC_IDS = [r["id"] for r in LOCS]
MODEL_IDS = [m["id"] for m in MODELS]


def ds():
    if svc.dataset is None:
        raise HTTPException(status_code=503, detail={"state": svc.state, "progress": svc.ingestor.progress,
                                                      "error": public_error(svc.ingestor.last_error, settings)})
    return svc.dataset


def model_set(models: str | None):
    """'ecmwf_ifs025,gfs_seamless' -> {0, 1}; empty or all models -> None (no filtering)."""
    if not models:
        return None
    want = {x for x in models.split(",") if x}
    unknown = want - set(MODEL_IDS)
    if unknown:
        raise HTTPException(422, f"unknown model: {sorted(unknown)[0]}")
    idx = {MODEL_IDS.index(x) for x in want}
    return None if len(idx) == len(MODEL_IDS) else idx


_summaries = answers.summaries
_md, _span, _fmt_in = answers._md, answers._span, answers._fmt_in
_lite = answers._lite


def stored_answer(name: str, d, params: dict):
    """The default-view answer the data job stored (app/aggregate.py), when it was built from the runs this process has loaded and
    the request carries exactly the settings it was built for. None otherwise: the caller then computes the answer from the arrays."""
    try:
        return aggregate.lookup(archive, name, d.runs, params)
    except EgressPaused:
        return None


def _pg(name: str):
    return FileResponse(PAGES / name, headers={"Cache-Control": "no-cache"})


FT = 3.28084
SNOW_DAY_IN, SNOW_DAY_CHANCE = 1.0, 0.25      # a "snow chance day": at least 25% of runs give 1 inch or more


# ---------- pages ----------
@app.get("/", include_in_schema=False)
def page_outlook():
    return _pg("outlook.html")


@app.get("/resorts", include_in_schema=False)
def page_resorts():
    return _pg("resorts.html")


@app.get("/resort/{rid}", include_in_schema=False)
def page_resort(rid: str):
    if rid not in BY_ID:
        raise HTTPException(404, "unknown resort")
    return _pg("resort.html")


@app.get("/changes", include_in_schema=False)
def page_changes():
    return _pg("changes.html")


@app.get("/radar", include_in_schema=False)
def page_radar():
    return _pg("radar.html")


@app.get("/pattern", include_in_schema=False)
def page_pattern():
    return _pg("pattern.html")


@app.get("/performance", include_in_schema=False)
def page_performance():
    return _pg("performance.html")


@app.get("/terrain", include_in_schema=False)
def page_terrain():
    return _pg("terrain.html")


@app.get("/method", include_in_schema=False)
def page_method():
    return _pg("method.html")


@app.get("/robots.txt", include_in_schema=False)
def robots():
    """Pages may be indexed; the JSON behind them is not for crawlers (it is rate limited and some of it costs a database read)."""
    return Response("User-agent: *\nDisallow: /api/\n", media_type="text/plain", headers={"Cache-Control": "public, max-age=86400"})


# ---------- data ----------
REFRESH = {"running": False, "result": None}


def _refresh_work() -> None:
    """One manual pass of every poller that can fetch something: forecast runs, GEFS pattern cycle, HRRR. Cheap when nothing is new
    (run-time files only); a forecast request is made only for a run that is not stored yet."""
    parts, added = [], []
    short = {m["id"]: m["short"] for m in MODELS}
    try:
        for attempt in range(4):
            rep = svc.ingestor.check_once()
            added += [short[mid] for mid, r in rep.items() if r["added"] and short[mid] not in added]
            cd = svc.client.cooldown_s()
            if any("rate-limit" in r["status"] for r in rep.values()) and 0 < cd <= 120 and attempt < 3:
                time.sleep(cd + 1)                                   # the forecast service asked for a short pause: wait it out and carry on
                continue
            break
        if not rep:
            parts.append("a check was already running")
        limited = [short[mid] for mid, r in rep.items() if "rate-limit" in r["status"]]
        if limited:
            parts.append(f"rate limited, still to fetch: {', '.join(limited)} (retry in a minute)")
        for mid, r in rep.items():
            if r["status"] == "waiting":
                parts.append(f"{short[mid]} waiting for second data feed")
            elif r["status"].startswith("error") and "rate-limit" not in r["status"]:
                parts.append(r["status"][7:])
        if PATTERN_ON:
            res = pattern.check_once()
            if res == "stored":
                added.append("pattern")
            elif res == "error":
                parts.append(f"pattern: {pattern.error}")
        if HRRR_ON:
            hrrr.check_once()
        msg = ("New: " + ", ".join(added)) if added else "No new runs"
        REFRESH["result"] = {"at": time.time(), "added": added, "message": msg + ("; " + "; ".join(parts) if parts else "")}
    except Exception as e:
        REFRESH["result"] = {"at": time.time(), "added": [], "message": f"Refresh failed: {type(e).__name__}: {e}"}
    finally:
        REFRESH["running"] = False


@app.post("/api/refresh", dependencies=[Depends(refresh_guard)])
def refresh():
    """Look for new forecast runs now instead of waiting for the next 30 minute check. Returns at once; poll /api/status `refresh`."""
    if OFFLINE:
        raise HTTPException(409, "Offline mode")
    cd = svc.client.cooldown_s()
    if cd:
        REFRESH["result"] = {"at": time.time(), "added": [], "message": f"Rate limited. Retry in {cd} s"}
        return {"started": False, "cooldown_s": cd}
    if REFRESH["running"]:
        return {"started": False, "running": True}
    REFRESH["running"] = True
    REFRESH["result"] = None
    threading.Thread(target=_refresh_work, daemon=True).start()
    return {"started": True}


@app.get("/healthz", include_in_schema=False)
def healthz():
    """Liveness for the host's health check: the process is up. Deliberately touches no database, storage or network, so a
    database blip cannot get the web machine restarted (it keeps serving the dataset it has loaded)."""
    return {"ok": True}


@app.get("/api/status")
def status(detail: bool = False):
    """The loading/health JSON every page polls. On a public deployment it is trimmed (app/security.py). It is built fresh each
    time (so the loading screen shows real progress) and, by default, from memory only: no database query, because every open
    tab polls it every couple of seconds while the site loads. `?detail=1` adds the archive counts, usage and recent requests
    (the Method page asks for them); those come from the archive's own short-lived read memo on the web tier."""
    st = _status_payload(detail)
    return public_status(st) if settings.public else st


@app.get("/api/metrics", dependencies=[Depends(metrics_guard)])
def metrics_report():
    """Per-route latency (p50 / p95 / max over the last requests), database time, cache hit rate, dataset age, and how long the
    process took to load its first dataset. Guarded like the refresh routes (see app/security.py); never cached."""
    snap = metrics.METRICS.snapshot()
    d = svc.dataset
    snap["cache"] = cache.stats() if cache is not None else None
    snap["dataset"] = None if d is None else {"built_at": d.built_at, "age_s": round(time.time() - d.built_at, 1), "horizon": d.horizon,
                                              "runs": {m: i["init_utc"] for m, i in d.runs.items()}}
    snap["state"] = svc.state
    snap["archive_read_ttl_s"] = archive.read_ttl
    memo, disk = archive.__dict__.get("_run_memo"), archive.__dict__.get("payload_cache")
    snap["egress"] = {**EGRESS.snapshot(), "reads_paused": EGRESS.paused(),
                      "run_memo_mb": round((memo.size if memo else 0) / 1e6, 1),
                      "payload_cache_mb": None if disk is None else round(disk.size / 1e6, 1)}
    return JSONResponse(snap, headers={"Cache-Control": "no-store"})


def _status_payload(detail: bool = True) -> dict:
    ing = svc.ingestor
    last = max((svc.dataset.runs[m]["init_utc"] for m in svc.dataset.runs), default=None) if svc.dataset else None
    paused = EGRESS.paused()
    base = {
        "state": svc.state, "ready": svc.dataset is not None, "offline": OFFLINE,
        "role": settings.role, "can_refresh": refresh_mode(settings) == "open" and not OFFLINE,
        "progress": svc.progress if svc.loading else ing.progress, "error": ing.last_error or svc.error,
        "ingest": {"state": ing.state, "last_check": ing.last_check, "next_check": ing.next_check,
                   "poll_s": ing.poll_s, "cooldown_s": svc.client.cooldown_s()},
        "runs": {m: {"name": MODEL_NAME[m], "short": next(x["short"] for x in MODELS if x["id"] == m),
                     "init_utc": i["init_utc"], "fetched_at": i["fetched_at"]}
                 for m, i in (svc.dataset.runs.items() if svc.dataset else [])},
        "latest_init": last, "reads_paused": paused,
        "radar": {"on": RADAR_ON, "state": radar.state, "error": radar.error},
        "refresh": REFRESH,
        "pattern": {"on": PATTERN_ON, "state": pattern.state, "error": pattern.error, "progress": pattern.progress,
                    "next_check": pattern.next_check},
    }
    if not detail:
        return base
    return {**base,
            "archive": archive.summary(), "usage": archive.usage(24), "recent": archive.recent(12), "cycles": len(hist.states()),
            "hrrr": {"on": HRRR_ON, "state": hrrr.state, "progress": hrrr.progress, "error": hrrr.last_error, "next_check": hrrr.next_check,
                     **archive.hrrr_summary()},
            "snotel": {"on": SNOTEL_ON, "last_ok": snotel.last_ok, "error": snotel.last_error, "next_try": snotel.next_try,
                       "stations": len({a["triplet"] for a in snotel.assignment().values()}), **archive.obs_summary()}}


@app.get("/api/resorts")
def resort_list():
    """The resorts a visitor can scope the site to, grouped by state. Reads only the static registry, so it answers while the
    forecast archive is still loading: the picker on first visit does not wait for data."""
    return picker_payload()


@app.get("/api/meta")
@by_dataset
def meta():
    d = ds()
    return stored_answer("meta", d, {}) or answers.meta(d)


@app.get("/api/outlook")
@by_dataset
def outlook(start: int = Query(1, ge=1, le=N_DAYS), end: int = Query(N_DAYS, ge=1, le=N_DAYS),
            threshold: float = Query(3.0, gt=0, le=60), tt: float = Query(12.0, gt=0, le=200),
            orog: float = Query(1.0, ge=0.5, le=2.0), weight: WeightMode = "run", level: Level = "mid", models: str = ""):
    d, ms = ds(), model_set(models)
    hit = stored_answer("outlook", d, dict(start=start, end=end, threshold=threshold, tt=tt, orog=orog, weight=weight, level=level, models=models))
    return hit or answers.outlook(d, hist, start, end, threshold, tt, orog, weight, level, ms, models)


@app.get("/api/resort/{rid}")
@by_dataset
def resort(rid: str, start: int = Query(1, ge=1, le=N_DAYS), end: int = Query(N_DAYS, ge=1, le=N_DAYS),
           threshold: float = Query(3.0, gt=0, le=60), tt: float = Query(12.0, gt=0, le=200),
           orog: float = Query(1.0, ge=0.5, le=2.0), weight: WeightMode = "run", level: Level = "mid", models: str = ""):
    d, ms = ds(), model_set(models)
    if rid not in BY_ID or rid not in d.locs:
        raise HTTPException(404, "unknown resort")
    hit = stored_answer(f"resort/{rid}", d, dict(start=start, end=end, threshold=threshold, tt=tt, orog=orog, weight=weight, level=level, models=models))
    return hit or answers.resort(d, hist, rid, start, end, threshold, tt, orog, weight, level, ms)


@app.get("/api/snowline/{rid}")
@by_dataset
def snowline(rid: str, start: int = Query(1, ge=1, le=N_DAYS), end: int = Query(N_DAYS, ge=1, le=N_DAYS),
             orog: float = Query(1.0, ge=0.5, le=2.0), weight: WeightMode = "run", level: Level = "mid", models: str = ""):
    """Rain/snow line by day, and snow at base / mid / summit. Temperature at any elevation is the stored mid-mountain value
    minus a fixed lapse rate (what Open-Meteo itself applies), so this needs no extra forecast requests."""
    d, ms = ds(), model_set(models)
    if rid not in BY_ID or rid not in d.locs:
        raise HTTPException(404, "unknown resort")
    rd, r = d.locs[rid], BY_ID[rid]
    keep = np.ones(len(rd.model_idx), bool) if ms is None else np.isin(rd.model_idx, list(ms))
    w = stats.weights(rd.model_idx[keep], weight)
    end = min(end, d.horizon)
    start = max(1, min(start, end))
    n_all = int(keep.sum())
    days = []
    for j in range(len(d.dates)):
        day = rd.snowline_day[keep][:, j]                    # whole-day mean line: exists on dry days too
        wet_col = rd.snowline[keep][:, j]                    # precipitation-weighted line: wet days only
        have = ~np.isnan(day)
        wet = float((~np.isnan(wet_col)).sum()) / n_all if n_all else 0.0
        q = {k: (stats._clean(stats.wquantile(day, w, v) * FT) if have.any() else None) for k, v in (("p25", 0.25), ("p50", 0.5), ("p75", 0.75))}
        wet_p50 = stats._clean(stats.wquantile(wet_col, w, 0.5) * FT) if wet >= 0.15 else None
        sn = rd.snow_lv[level][keep][:, j] * orog
        p_snow = stats._clean(stats.wprob(sn >= SNOW_DAY_IN, ~np.isnan(sn), w)) if (~np.isnan(sn)).any() else None
        days.append({"date": d.dates[j].isoformat(), "wet": round(wet, 3), "n": int(have.sum()), **q, "wet_p50": wet_p50,
                     "p_snow": p_snow, "snow_day": p_snow is not None and p_snow >= SNOW_DAY_CHANCE, "partial": j >= d.horizon})
    levels = {}
    for lv, z in (("base", r["base_m"]), ("mid", r["elev_m"]), ("top", r["top_m"])):
        snow = rd.snow_lv[lv][keep][:, start - 1:end] * orog
        el = rd.elig_lv[lv][keep][:, start - 1:end]
        pr = rd.precip_d[keep][:, start - 1:end]
        valid = ~(np.isnan(snow).any(axis=1) | np.isnan(pr).any(axis=1))
        tot = np.where(valid, snow.sum(axis=1), np.nan)
        liq, eli = float(np.nanmean(pr.sum(axis=1)[valid])) if valid.any() else None, float(np.nanmean(el.sum(axis=1)[valid])) if valid.any() else None
        levels[lv] = {"m": z, "ft": round(z * FT / 10) * 10,
                      "snow": {"p25": stats._clean(stats.wquantile(tot, w, 0.25)), "p50": stats._clean(stats.wquantile(tot, w, 0.5)),
                               "p75": stats._clean(stats.wquantile(tot, w, 0.75)), "mean": stats._clean(stats.wmean(tot, w))},
                      "liquid_in": stats._clean(liq), "snow_share": stats._clean(eli / liq) if liq else None}
    return {"resort": rid, "name": r["name"], "start": start, "end": end, "days": days, "levels": levels, "dates": [x.isoformat() for x in d.dates],
            "horizon": d.horizon, "lapse_f_per_1000ft": round(stats.LAPSE_F_PER_M * 304.8, 2), "snow_max_temp_f": stats.SNOW_MAX_TEMP_F,
            "members": n_all, "snow_day_in": SNOW_DAY_IN, "snow_day_chance": SNOW_DAY_CHANCE, "level": level}


@app.get("/api/models/{rid}")
@by_dataset
def models_one(rid: str, start: int = Query(1, ge=1, le=N_DAYS), end: int = Query(N_DAYS, ge=1, le=N_DAYS),
               threshold: float = Query(3.0, gt=0, le=60), tt: float = Query(12.0, gt=0, le=200),
               orog: float = Query(1.0, ge=0.5, le=2.0), level: Level = "mid"):
    """Window total for each model on its own, over the same members and days the combined view uses."""
    d = ds()
    if rid not in BY_ID or rid not in d.locs:
        raise HTTPException(404, "unknown resort")
    rd = d.locs[rid]
    out = []
    for k, m in enumerate(MODELS):
        snow, idx = pick(rd, level, {k})
        if not len(idx):
            continue
        s = stats.summarize(snow, idx, d.horizon, start, end, threshold, orog, "run", tt)
        run = d.runs.get(m["id"], {})
        out.append({"id": m["id"], "name": m["name"], "short": m["short"], "members": int(len(idx)), "init_utc": run.get("init_utc"),
                    "ai": m["id"] in AI_MODELS, "covers_days": stats.common_horizon(snow),
                    "total": s["total"], "p_total_ge": s["p_total_ge"], "p_any_ge": s["p_any_ge"]})
    allv = _summaries(d, [rid], start, end, threshold, tt, orog, "run", level, None)[rid]
    # AI models against physics models, each group counting every member once, on the same window
    groups = []
    for label, flag in (("AI models", True), ("Physics models", False)):
        ks = {k for k, m in enumerate(MODELS) if (m["id"] in AI_MODELS) == flag}
        snow, idx = pick(rd, level, ks)
        if not len(idx):
            continue
        g = stats.summarize(snow, idx, d.horizon, start, end, threshold, orog, "run", tt)
        groups.append({"label": label, "members": g["n_members"], "total": g["total"], "p_total_ge": g["p_total_ge"],
                       "models": [MODELS[k]["short"] for k in sorted(ks)
                                  if stats.common_horizon(pick(rd, level, {k})[0]) >= allv["end"]]})   # only models whose data covers the whole window
    return {"resort": rid, "models": out, "groups": groups,
            "all": {"total": allv["total"], "p_total_ge": allv["p_total_ge"], "members": allv["n_members"]},
            "start": allv["start"], "end": allv["end"]}


@app.get("/api/scenarios/{rid}")
@by_dataset
def scenarios_one(rid: str):
    """Each model's newest run as running totals of snow in 6 hour steps, its members grouped into storm scenarios (app/scenarios.py).
    One answer for every elevation level; the page scales it by the orographic multiplier, so no setting changes the cache key. The
    documents are the ones the data job stored; any that is missing or out of date is built from the stored payload of this resort."""
    d = ds()
    if rid not in BY_ID or rid not in d.locs:
        raise HTTPException(404, "unknown resort")
    runs = {m: i["key"] for m, i in d.runs.items()}
    try:
        got = scenarios.lookup(archive, runs, rid)
    except Exception:                                        # no kv table yet, a paused read: build them instead
        got = {}
    built = {}
    missing = [k for k, m in enumerate(MODELS) if m["id"] in runs and m["id"] not in got]
    if missing:
        rd = svc.hourly_detail(rid)
        if rd is not None and rd.times is not None:
            for k in missing:
                rows = np.flatnonzero(rd.model_idx == k)
                live = np.flatnonzero(np.isfinite(rd.precip_h[rows]).any(axis=0)) if len(rows) else []
                if len(live):                                # the shared hour axis starts where the earliest model does
                    doc = scenarios.from_arrays(rd.times[live[0]:], rd.precip_h[rows][:, live[0]:], rd.temp_h[rows][:, live[0]:], LOC_BY_ID[rid])
                    if doc:
                        built[MODELS[k]["id"]] = doc
    out = []
    for m in MODELS:
        doc = got.get(m["id"]) or built.get(m["id"])
        if not doc:
            continue
        out.append({"id": m["id"], "name": m["name"], "short": m["short"], "ai": m["id"] in AI_MODELS, "run": runs[m["id"]],
                    "init_utc": d.runs[m["id"]].get("init_utc"), "source": "stored" if m["id"] in got else "computed", **doc})
    return {"resort": rid, "step_h": scenarios.STEP_H, "models": out}


@app.get("/api/field")
@by_dataset
def field(metric: Literal["median", "mean", "p_total_ge", "p_any_ge"] = "median",
          start: int = Query(1, ge=1, le=N_DAYS), end: int = Query(N_DAYS, ge=1, le=N_DAYS),
          threshold: float = Query(3.0, gt=0, le=60), tt: float = Query(12.0, gt=0, le=200),
          orog: float = Query(1.0, ge=0.5, le=2.0), weight: WeightMode = "run", level: Level = "mid", models: str = "",
          region: Region = "rockies"):
    d, ms = ds(), model_set(models)
    sums = _summaries(d, [i for i in LOC_IDS if LOC_BY_ID[i]["region"] == region], start, end, threshold, tt, orog, weight, level, ms)
    if not sums:
        raise HTTPException(404, "no forecast data for this region yet")
    pts, vals = [], {}
    for lid, s in sums.items():
        v = {"median": s["total"]["p50"], "mean": s["total"]["mean"], "p_total_ge": s["p_total_ge"], "p_any_ge": s["p_any_ge"]}[metric]
        loc = LOC_BY_ID[lid]
        pts.append((loc["lat"], loc["lon"], v))
        vals[lid] = v
    g = geo.idw_field(pts, region=region)
    g.pop("dist_km", None)                       # not needed by the page; keeps the response small
    finite = [v for v in g["values"] if v is not None]
    g["min"], g["max"] = (min(finite), max(finite)) if finite else (0, 1)
    return {"metric": metric, "grid": g, "values": vals,
            "points": [{"id": p["id"], "name": p["name"], "lat": p["lat"], "lon": p["lon"], "value": vals.get(p["id"])} for p in POINTS if p["id"] in vals]}


@app.get("/api/frames")
@by_dataset
def frames(metric: Literal["median", "mean", "p_total_ge"] = "median",
           start: int = Query(1, ge=1, le=N_DAYS), end: int = Query(N_DAYS, ge=1, le=N_DAYS),
           tt: float = Query(12.0, gt=0, le=200), orog: float = Query(1.0, ge=0.5, le=2.0),
           weight: WeightMode = "run", level: Level = "mid", models: str = "", region: Region = "rockies"):
    d, ms = ds(), model_set(models)
    return answers.frames(d, metric, start, end, tt, orog, weight, level, ms, region)


@app.get("/api/members/{rid}")
@by_dataset
def members(rid: str, start: int = Query(1, ge=1, le=N_DAYS), end: int = Query(N_DAYS, ge=1, le=N_DAYS),
            threshold: float = Query(3.0, gt=0, le=60), orog: float = Query(1.0, ge=0.5, le=2.0),
            level: Level = "mid", models: str = ""):
    d, ms = ds(), model_set(models)
    if rid not in BY_ID or rid not in d.locs:
        raise HTTPException(404, "unknown resort")
    snow, idx = pick(d.locs[rid], level, ms)
    rows = stats.member_strip(snow, idx, d.horizon, start, end, threshold, orog)
    return {"resort": rid, "models": [m["short"] for m in MODELS], "horizon": d.horizon, "rows": rows}


@app.get("/api/example/{rid}")
@by_dataset
def example(rid: str, day: int | None = Query(None, ge=1, le=N_DAYS), orog: float = Query(1.0, ge=0.5, le=2.0)):
    """Hour-by-hour worked example for the ensemble member whose horizon total is closest to the median."""
    d = ds()
    if rid not in BY_ID or rid not in d.locs:
        raise HTTPException(404, "unknown resort")
    rd = svc.hourly_detail(rid)                          # the stitched dataset has daily arrays only; this point's hours come from its payloads
    if rd is None:
        raise HTTPException(503, "hourly data not available")
    H = max(d.horizon, 1)
    tot = rd.snow1[:, :H].sum(axis=1)                    # NaN for a member whose data ends early
    med = np.nanmedian(tot)
    m = int(np.nanargmin(np.abs(tot - med)))
    if day is None:
        day = int(np.nanargmax(rd.snow1[m, :H])) + 1
    didx = stats.day_index(rd.times, d.dates, 1)
    cols = np.where(didx == day - 1)[0]
    t, p = rd.temp_h[m, cols], rd.precip_h[m, cols]
    elig = stats.hourly_eligible_liquid(p, t)
    ratio = stats.snow_ratio(t)
    snow = elig * ratio * orog
    rows = [{"time": str(rd.times[c])[11:13] + ":00", "temp_f": stats._clean(t[i]), "precip_in": stats._clean(p[i]),
             "snow_gate": bool(t[i] <= stats.SNOW_MAX_TEMP_F), "ratio": stats._clean(ratio[i]),
             "snow_in": stats._clean(snow[i])} for i, c in enumerate(cols)]
    first_of_model = int(np.where(rd.model_idx == rd.model_idx[m])[0][0])
    return {"resort": rid, "member": m - first_of_model + 1, "model": MODELS[int(rd.model_idx[m])]["name"], "day": day,
            "date": d.dates[day - 1].isoformat(), "orog": orog, "rows": rows,
            "totals": {"precip_in": stats._clean(np.nansum(p)), "eligible_in": stats._clean(np.nansum(elig)),
                       "snow_in": stats._clean(np.nansum(snow))},
            "member_total_in": stats._clean(tot[m] * orog), "median_total_in": stats._clean(med * orog)}


@app.get("/api/audit")
@by_dataset
def audit(start: int = Query(1, ge=1, le=N_DAYS), end: int = Query(N_DAYS, ge=1, le=N_DAYS),
          threshold: float = Query(3.0, gt=0, le=60), tt: float = Query(12.0, gt=0, le=200),
          orog: float = Query(1.0, ge=0.5, le=2.0), weight: WeightMode = "run", level: Level = "mid", models: str = ""):
    d, ms = ds(), model_set(models)
    sums = _summaries(d, RESORT_IDS, start, end, threshold, tt, orog, weight, level, ms)
    return {"params": {"start": start, "end": end, "threshold": threshold, "tt": tt, "orog": orog, "weight": weight},
            "horizon": d.horizon, "audit": svc.get_audit(), "naive": {rid: s["naive"] for rid, s in sums.items()},
            "members": {rid: s["n_members"] for rid, s in sums.items()},
            "formula": {"snow_max_temp_f": stats.SNOW_MAX_TEMP_F, "ratio_base": stats.RATIO_BASE,
                        "ratio_slope": stats.RATIO_SLOPE, "ratio_ref_f": stats.RATIO_REF_F,
                        "ratio_min": stats.RATIO_MIN, "ratio_max": stats.RATIO_MAX}}


@app.get("/api/changes")
@by_dataset_and_db
def changes(start: int = Query(1, ge=1, le=N_DAYS), end: int = Query(N_DAYS, ge=1, le=N_DAYS),
            threshold: float = Query(3.0, gt=0, le=60), tt: float = Query(12.0, gt=0, le=200),
            orog: float = Query(1.0, ge=0.5, le=2.0), weight: WeightMode = "run", level: Level = "mid", models: str = ""):
    """Day-over-day change for every resort, plus a per-state median series for sparklines."""
    d, ms = ds(), model_set(models)
    hit = stored_answer("changes", d, dict(start=start, end=end, threshold=threshold, tt=tt, orog=orog, weight=weight, level=level, models=models))
    if hit:
        return {**hit, "poll_s": svc.ingestor.poll_s}
    return answers.changes(d, hist, svc.ingestor.poll_s, start, end, threshold, tt, orog, weight, level, ms)


@app.get("/api/changes/{rid}")
@by_dataset_and_db
def changes_one(rid: str, start: int = Query(1, ge=1, le=N_DAYS), end: int = Query(N_DAYS, ge=1, le=N_DAYS),
                threshold: float = Query(3.0, gt=0, le=60), tt: float = Query(12.0, gt=0, le=200),
                orog: float = Query(1.0, ge=0.5, le=2.0), weight: WeightMode = "run", level: Level = "mid", models: str = ""):
    d, ms = ds(), model_set(models)
    if rid not in BY_ID or rid not in d.locs:
        raise HTTPException(404, "unknown resort")
    out = hist.series(d, rid, start, end, threshold, tt, orog, weight, 40, level, ms)
    st = hist.states()
    out["next_check"] = svc.ingestor.next_check
    out["first_init"] = st[0]["init"] if st else None
    return out


@app.get("/api/rollup/{rid}")
@by_dataset_and_db
def rollup_one(rid: str, span: Literal["d5", "full"] = "full", days: int = Query(120, ge=1, le=400)):
    """Daily history of one resort's headline forecast (window snow total, inches), one row per local day.
    Rows come from app/rollup.py and outlive the pruned full runs, so this reaches back months. Default-view numbers only
    (threshold 3 in, all models, run-weighted, mid-mountain); it reads the archive, never the network."""
    if rid not in BY_ID:
        raise HTTPException(404, "unknown resort")
    since = (date.today() - timedelta(days=days)).isoformat()
    rows = archive.rollup_series(rid, span, since)
    return {"id": rid, "span": span, "unit": "in", "rows": rows}


@app.get("/api/hourly/{rid}")
@hourly_cache
def hourly_one(rid: str, orog: float = Query(1.0, ge=0.5, le=2.0), weight: WeightMode = "run", level: Level = "mid", models: str = "",
               threshold: float = Query(3.0, gt=0, le=60)):
    """Hour by hour for today and the next four days, from the stored ensemble: temperature and chance of precipitation per
    hour, snowfall in 3 hour blocks (the models' own block size), accumulated snow from today 00:00. No forecast request is made."""
    d, ms = ds(), model_set(models)
    if rid not in BY_ID or rid not in d.locs:
        raise HTTPException(404, "unknown resort")
    rd, loc = svc.hourly_detail(rid), LOC_BY_ID[rid]
    if rd is None or rd.times is None:
        raise HTTPException(503, "hourly data not loaded")
    keep = np.ones(len(rd.model_idx), bool) if ms is None else np.isin(rd.model_idx, list(ms))
    if not keep.any():
        raise HTTPException(422, "no runs left after filtering models")
    z = {"base": loc.get("base_m"), "mid": loc["elev_m"], "top": loc.get("top_m")}[level]
    t = rd.temp_h if (level == "mid" or z is None) else stats.temp_at(rd.temp_h, loc["elev_m"], z)
    now = datetime.now(timezone.utc)
    prof = hourly.profile(rd.times, rd.precip_h[keep], t[keep], stats.weights(rd.model_idx[keep], weight),
                          today=local_today(now), now=now, orog=orog, threshold=threshold)
    runs = {m: {"name": MODEL_NAME[m], "init_utc": i["init_utc"]} for m, i in d.runs.items()}
    base = {"resort": rid, "name": BY_ID[rid]["name"], "level": level, "ft": round((z or loc["elev_m"]) * FT / 10) * 10,
            "weight": weight, "runs": runs, "tz": hourly.TZ, "block_h": hourly.BLOCK_H,
            "types": {"snow_max_f": hourly.SNOW_MAX_F, "mix_max_f": hourly.MIX_MAX_F, "wet_hour_in": hourly.WET_HOUR_IN}}
    if prof is None:
        return {**base, "available": False, "reason": "the stored forecast does not cover today"}
    got = archive.hrrr_latest(rid)                       # HRRR's own snow for the same blocks, where its 48 hours cover a whole block
    hr = None
    if got is not None:
        _, init_ts, _, p = got
        cum, end_ts = p["cum_in"], init_ts + (len(p["cum_in"]) - 1) * 3600
        hr = {"init_utc": init_ts}
        for b in prof["bins"]:
            b["hrrr_snow_in"] = round(interp_cum(init_ts, cum, b["t1"]) - interp_cum(init_ts, cum, b["t0"]), 3) if init_ts <= b["t0"] and b["t1"] <= end_ts else None
    return {**base, "available": True, "hrrr": hr, **prof}


# ---------- HRRR short range ----------
@app.get("/api/hrrr/{rid}")
@by_dataset_and_db
def hrrr_one(rid: str, orog: float = Query(1.0, ge=0.5, le=2.0), weight: WeightMode = "run", level: Level = "mid", models: str = ""):
    """HRRR's own snowfall for the next 48 hours at the nearest 3 km cell, and how it sits against the ensemble on the days
    the run covers completely."""
    d, ms = ds(), model_set(models)
    if rid not in BY_ID or rid not in d.locs:
        raise HTTPException(404, "unknown resort")
    got = archive.hrrr_latest(rid)
    if got is None:
        return {"available": False, "state": hrrr.state, "progress": hrrr.progress, "error": public_error(hrrr.last_error, settings), "on": HRRR_ON,
                "next_check": hrrr.next_check}
    run_key, init_ts, fetched_at, p = got
    cum = p["cum_in"]
    r = BY_ID[rid]
    first_day = _local_date(init_ts)
    days = [first_day + timedelta(days=i) for i in range(4)]
    covered = day_totals(init_ts, cum, days, local_midnight_ts)
    snow, idx = pick(d.locs[rid], level, ms)
    w = stats.weights(idx, weight)
    for row in covered:
        day = date.fromisoformat(row["date"])
        if day in d.dates and d.dates.index(day) < d.horizon:
            col = snow[:, d.dates.index(day)] * orog
            ok = ~np.isnan(col)
            if ok.any():
                v = row["snow_in"]
                below = stats.wprob(col < v - 1e-9, ok, w)
                at_or_below = stats.wprob(col <= v + 1e-9, ok, w)
                row["ensemble"] = {"p25": stats._clean(stats.wquantile(col, w, 0.25)), "p50": stats._clean(stats.wquantile(col, w, 0.5)),
                                   "p75": stats._clean(stats.wquantile(col, w, 0.75)), "n": int(ok.sum()),
                                   "pct_below": stats._clean((below + at_or_below) / 2)}
    return {"available": True, "resort": rid, "run_key": run_key, "init_utc": init_ts, "fetched_at": fetched_at,
            "hours": [{"t": init_ts + h * 3600, "cum_in": c} for h, c in enumerate(cum)], "days": covered, "total_in": cum[-1],
            "terrain_ft": round(p["terrain_m"] * FT / 10) * 10, "resort_ft": r["elev_ft"], "grid_km": p["grid_km"], "level": level,
            "window_hours": HRRR_HOURS}


def _local_date(ts: float):
    from .snotel import local_today
    return local_today(datetime.fromtimestamp(ts, timezone.utc))


# ---------- observations ----------
def _verification(rid: str, obs: dict) -> dict:
    """Forecast liquid for each completed day, from the newest stored state issued before that day began, next to the
    SNOTEL precipitation increment for that day. Sums and a ratio are shown; nothing is fed back into the forecast."""
    states = hist.states()
    pairs = []
    for row in obs["days"]:
        if row["prec_day"] is None:
            continue
        day = date.fromisoformat(row["date"])
        cut = local_midnight_ts(day)
        st = next((s for s in reversed(states) if s["t"] <= cut), None)
        if st is None:
            continue
        dset = hist.dataset_for(st["models"], only=(rid,))
        rd = dset.locs.get(rid) if dset else None
        if rd is None or day not in dset.dates:
            continue
        j = dset.dates.index(day)
        col = rd.precip_d[:, j]
        if np.isnan(col).all():
            continue
        pairs.append({"date": row["date"], "forecast_in": round(float(np.nanmean(col)), 3), "observed_in": row["prec_day"],
                      "lead_h": round((cut - st["t"]) / 3600, 1)})
    f, o = sum(p["forecast_in"] for p in pairs), sum(p["observed_in"] for p in pairs)
    return {"pairs": pairs, "n": len(pairs), "forecast_total": round(f, 2), "observed_total": round(o, 2),
            "ratio": round(o / f, 2) if f > 0.05 else None}


@app.get("/api/observed/{rid}")
@by_dataset_and_db
def observed(rid: str, days: int = Query(30, ge=7, le=120)):
    if rid not in BY_ID:
        raise HTTPException(404, "unknown resort")
    obs = snotel.observed(rid, days)
    return {"resort": rid, **obs, "verification": _verification(rid, obs) if obs["station"] else None,
            "status": {"on": SNOTEL_ON, "last_ok": snotel.last_ok, "error": public_error(snotel.last_error, settings), "next_try": snotel.next_try,
                       "stored_rows": archive.obs_summary()["rows"]}}


# ---------- model performance (scored by the ingest job against SNOTEL gauges; see app/verify.py) ----------
@app.get("/api/performance")
@by_time
def performance(window: Literal["14d", "30d", "season"] = "30d", region: str = Query("all", max_length=12)):
    """The stored scoreboard for one window and region: per lead (1, 5, 10, 15 days ahead) each model's amount error, probability
    score, storm timing and suggested weight, plus the rolling error, the recent storms and the day-alignment check. Reads one
    stored document; nothing is computed here, and nothing is fetched."""
    out = verify.view(archive.kv_get(verify.SUMMARY_KEY), window, region, len(STATIONS))
    if out is None:
        raise HTTPException(404, "unknown region")
    return out


# ---------- terrain status (open/closed trails and lifts; stored by the data job, joined to OSM geometry in app/terrain.py) ----------
@app.get("/api/terrain")
def terrain_list():
    """Resorts that have a terrain map, and which of them also have the resort's own published map. Static; reads nothing."""
    return {"resorts": [{"id": i, "name": BY_ID[i]["name"], "state": BY_ID[i].get("state", "CO"), "lat": BY_ID[i]["lat"], "lon": BY_ID[i]["lon"],
                         "published_map": bool(settings.terrain_maps and terrain.load_labels(i)),
                         "bearing": terrain.map_bearing(i), "lifts_only": terrain.lifts_only(i),
                         "snowline_m": terrain.snowline_m(i)}
                        for i in terrain.RESORT_IDS if i in BY_ID]}


@app.get("/api/terrain/summary")
@by_time
def terrain_summary(days: int = Query(7, ge=1, le=30)):
    """Open and total runs and lifts for every resort with a terrain feed, and the log of terrain that newly opened or closed (newest
    first). Two small stored documents (one read a minute at most on the web tier); fetches nothing. Declared before the
    `{rid}` route, which would otherwise take "summary" for a resort."""
    return terrain.digest(archive, days)


@app.get("/api/terrain/{rid}")
@by_time
def terrain_view(rid: str):
    """One resort's trails and lifts with open/closed status. Reads one stored document and a static file; fetches nothing."""
    out = terrain.view(archive, rid)
    if out is None:
        raise HTTPException(404, "no terrain map for this resort")
    return out


@app.get("/api/terrain/{rid}/history")
@by_time
def terrain_history(rid: str, days: int = Query(60, ge=1, le=400)):
    """Open trails and lifts by day, and what opened or closed since the day before. Reads a small summary document and two day
    documents (about 10 KB, reused for a minute on the web tier); fetches nothing."""
    out = terrain.history(archive, rid, days)
    if out is None:
        raise HTTPException(404, "no terrain map for this resort")
    return out


@app.get("/api/terrain/{rid}/changes")
@by_time
def terrain_changes(rid: str):
    """What opened (and closed) since yesterday and since last Sunday, by name and as map-feature ids: what the share clips draw.
    Reads the history summary and up to three day documents (about 25 KB, reused for a minute on the web tier); fetches nothing."""
    out = terrain.window_changes(archive, rid)
    if out is None:
        raise HTTPException(404, "no terrain map for this resort")
    return out


@app.get("/api/snowreport/{rid}")
@by_time
def snow_report(rid: str, days: int = Query(60, ge=1, le=400)):
    """The snow report the resort itself publishes (new snow in 24 h / 48 h / 7 days, base depth, season total) and the recent days
    of it. `report` is null for a resort whose feed has none. Reads two small stored documents; fetches nothing."""
    if rid not in BY_ID:
        raise HTTPException(404, "unknown resort")
    return snowreport.view(archive, rid, days)


@app.get("/api/terrain/{rid}/labels")
@by_time
def terrain_labels(rid: str):
    """The names printed on the resort's published trail map (image pixels) with each one's open/closed status."""
    out = terrain.label_view(archive, rid) if settings.terrain_maps else None
    if out is None:
        raise HTTPException(404, "no published map for this resort")
    return out


@app.get("/api/terrain/{rid}/map")
def terrain_map(rid: str):
    """The published trail map image, from the local folder or the private bucket (never a redirect to the bucket)."""
    data = terrain.map_image(settings, rid) if settings.terrain_maps else None
    if data is None:
        raise HTTPException(404, "no published map image for this resort")
    return Response(data, media_type="image/jpeg", headers={"Cache-Control": "public, max-age=86400"})


# ---------- pressure pattern (GEFS ensemble mean, day 0 to 15) ----------
def _pattern():
    d = pattern.data()
    if d is None:
        raise HTTPException(503, detail={"state": pattern.state, "progress": pattern.progress, "error": public_error(pattern.error, settings)})
    return d


@app.get("/api/pattern/meta")
@by_time
def pattern_meta():
    d = _pattern()
    init = datetime.fromtimestamp(float(d["init"][0]), timezone.utc)
    lat, lon = d["lat"], d["lon"] - 360.0
    layers = [k for k in pat.LAYERS if pat.layer(d, k) is not None]
    return {"init_utc": int(init.timestamp()), "model": "NOAA GEFS", "members": 31,
            "resorts": [{"id": r["id"], "name": r["name"], "lat": r["lat"], "lon": r["lon"]} for r in RESORTS], "hours": [int(x) for x in d["hours"]], "layers": layers,
            "units": {k: pat.LAYERS[k]["unit"] for k in layers},
            "grid": {"nx": int(len(lon)), "ny": int(len(lat)), "lat_max": float(lat[0]), "lat_min": float(lat[-1]),
                     "lon_min": float(lon[0]), "lon_max": float(lon[-1])},
            "state": pattern.state, "error": public_error(pattern.error, settings)}


@app.get("/api/pattern/frames")
@by_time
def pattern_frames(layer: str = Query("z500")):
    """One layer for every 6-hourly step (analysis to day 16) as little-endian uint16: value = packed / scale - offset, 65535 = missing."""
    if layer not in pat.LAYERS:
        raise HTTPException(422, "unknown layer")
    d = _pattern()
    v = pat.layer(d, layer)
    if v is None:
        raise HTTPException(404, "layer not available")
    p = pat.LAYERS[layer]
    return {"layer": layer, "scale": p["scale"], "offset": p["offset"], "unit": p["unit"], "count": int(v.shape[0]),
            "frames": base64.b64encode(pat.pack(v, layer).tobytes()).decode()}


@app.get("/api/pattern/tracks")
@by_time
def pattern_tracks():
    """Surface lows in the ensemble-mean field, linked through time. points are [hour, lat, lon, hPa]; beyond `reliable_hours` the
    mean is too smoothed for a track to be more than a hint."""
    _pattern()
    return {"tracks": pattern.tracks() or [], "reliable_hours": pat.RELIABLE_HOURS}


@app.get("/api/pattern/point")
@by_time
def pattern_point(lat: float = Query(39.5, ge=20, le=65), lon: float = Query(-106.0, ge=-170, le=-60), resorts: str = Query("", max_length=1500)):
    """Ensemble-mean series at one place for the readout, with the Outlook's mean daily snow for the same dates.
    `resorts` (comma-separated ids) limits that snow average to the visitor's chosen resorts; empty means every resort."""
    want = [x for x in resorts.split(",") if x]
    bad = [x for x in want if x not in BY_ID]
    if bad:
        raise HTTPException(422, f"unknown resort: {bad[0]}")
    d = _pattern()
    out = pat.point_series(d, lat, lon % 360.0)
    out["hours"] = [int(x) for x in d["hours"]]
    out["init_utc"] = int(float(d["init"][0]))
    snow = None
    ds_ = svc.dataset
    # none of the chosen resorts may have stored data yet (a resort added to the registry since the last run): then there is no snow line
    sums = _summaries(ds_, want or RESORT_IDS, 1, ds_.horizon, SNOW_DAY_IN, 12.0, 1.0, "model") if ds_ is not None and ds_.horizon else {}
    if sums:
        per_day = np.array([[np.nan if v is None else v for v in s["daily"]["median"][:ds_.horizon]] for s in sums.values()], dtype=float)
        snow = {"dates": [x.isoformat() for x in ds_.dates[:ds_.horizon]],
                "median_in": [None if np.isnan(v) else round(float(v), 2) for v in np.nanmean(per_day, axis=0)]}
    out["snow"] = snow
    return out
