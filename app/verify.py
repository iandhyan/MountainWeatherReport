"""Model performance: which model has been right about recent precipitation, how early or late, and how much weight it deserves.

Each ensemble model is scored against SNOTEL gauges, at the gauges (a forecast point at every station's own latitude, longitude and
elevation, see app/stations.py), never against resort totals. The target is the daily precipitation increment, in inches of liquid,
so there is no snow-ratio guess in it.

Two parts, both run by the ingest job (the website only reads the result):

  record_run    when a run is stored, keep what it said about each station's days at 1, 5, 10 and 15 days ahead (a few numbers per
                model, station, day and lead, in fcst_station_daily). The runs themselves are pruned after SNOW_RETENTION_DAYS,
                so a 10 or 15 day forecast could not be scored later if it were not kept now.
  score         join those snapshots with the observed days and write one summary document (kv key SUMMARY_KEY): per window, region
                and lead, each model's amount error, probability score, event hits, timing error and suggested weight.

Storm-track proxy: no per-model pressure fields are stored, so "track" is judged from where and when the precipitation arrived,
by region (north, central, south Colorado, Utah, Wyoming, Montana) and by timing.
"""
from __future__ import annotations

import math
from datetime import date, timedelta

import numpy as np

from . import stats
from .snotel import local_midnight_ts, local_today
from .stations import REGION_NAMES, station_points

LEADS = (1, 5, 10, 15)                 # days ahead; a snapshot is the run issued closest to this long before the day began
LEAD_TOL_H = 12.0                      # a run counts for a lead if it was issued within +-12 h of it
THRESH = (0.10, 0.25, 0.50)            # inches a day: the stored exceedance probabilities
WET_DAY_IN = 0.25                      # an observed "storm day" for hit / false-alarm scoring and the Brier score
EVENT_TOTAL_IN = 0.50                  # a storm for timing: wet days (gaps of one dry day allowed) totalling at least this
EVENT_MARGIN_D = 2                     # days either side of an observed storm in which the forecast may place it
WINDOWS = (("14d", 14), ("30d", 30), ("season", None))
HALF_LIFE_D = 14.0                     # weights: a day's evidence halves every two weeks
SHRINK_N0 = 150.0                      # weights: pulled toward equal until about this many station-days back a model's score
SOFTMAX_K = 4.0                        # weights: how hard a relative loss moves the weight (modest: 10% worse -> ~33% less)
MIN_N = 20                             # a cell with fewer station-days than this reports counts only, no ranking
MIN_EVENTS = 3
SUMMARY_KEY = "verify_summary"
STATION_PREFIX = "st-"                 # the id prefix of station points (app/stations.py)
BOOTSTRAP = 400
LOOKBACK_DAYS = 18                     # only runs initialised within this long are (re)considered for recording


# ---------------------------------------------------------------- recording
def _lead_for(lead_h: float) -> int | None:
    for lead in LEADS:
        if -LEAD_TOL_H <= lead_h - lead * 24 < LEAD_TOL_H:
            return lead
    return None


def snapshot_rows(model: str, init_utc: int, payload: dict, triplet: str) -> list[dict]:
    """The rows for one station of one run: every forecast day whose lead is (about) 1, 5, 10 or 15 days."""
    from .service import parse_members
    times, precip, _ = parse_members(payload)
    days = np.unique((times - np.timedelta64(1, "h")).astype("datetime64[D]")).astype(object)
    dates = list(days)
    daily = stats.daily_sum(precip, stats.day_index(times, dates, 1), len(dates), 23)
    rows = []
    for j, day in enumerate(dates):
        lead_h = (local_midnight_ts(day) - init_utc) / 3600.0
        lead = _lead_for(lead_h)
        if lead is None:
            continue
        col = daily[:, j]
        col = np.maximum(col[~np.isnan(col)], 0.0)                 # a model's tiny negative hourly values are rounding, not rain
        if not len(col):
            continue
        p10, p50, p90 = (float(x) for x in np.percentile(col, (10, 50, 90)))
        rows.append({"model": model, "station": triplet, "target_day": day.isoformat(), "lead_d": lead, "init_utc": int(init_utc),
                     "lead_h": round(lead_h, 2), "n_members": int(len(col)), "mean": float(col.mean()), "p10": p10, "p50": p50,
                     "p90": p90, **{f"p_ge{int(t * 100)}": float((col >= t).mean()) for t in THRESH}})
    return rows


def record_run(archive, model: str, run_key: str, init_utc: int, stations: dict[str, str], recorded: int = 0) -> tuple[int, int]:
    """Store the snapshots of one run. `stations` is {point_id: triplet}; `recorded` is how many of its stations an earlier call did.
    -> (rows written, station points in the run). Nothing is decoded when the run has no more stations than `recorded`."""
    have = archive.stored_points(model, run_key)
    present = [pid for pid in stations if pid in have]
    if len(present) <= recorded:
        return 0, len(present)
    # Only the station points, and through the run memo and the disk cache: the data job has just written this run, so on Postgres
    # this costs no read at all. Without point ids it would pull every point of the run (resorts, map grid) from the database.
    lazy = archive.get_run_lazy(model, run_key, present)
    rows: list[dict] = []
    for pid in present:
        rows += snapshot_rows(model, init_utc, lazy[pid], stations[pid])
    if rows:
        archive.fcst_put(rows)
    return len(rows), len(present)


def record_new_runs(archive, models: list[str], stations: dict[str, str], now: float, lookback_days: float = LOOKBACK_DAYS) -> int:
    """Record every stored run of every model that has not been recorded yet. One kv entry per model remembers, for each run, how many
    station points were recorded: a run with all of them is never looked at again, one with only some is looked at until the rest arrive."""
    written = 0
    cut = now - lookback_days * 86400
    for model in models:
        key = f"verify_done:{model}"
        old = archive.kv_get(key)
        done = dict(old) if isinstance(old, dict) else {}
        runs = [r for r in archive.runs(model) if r["init_utc"] >= cut]
        for r in runs:
            if done.get(r["run_key"], -1) >= len(stations):
                continue
            n, present = record_run(archive, model, r["run_key"], r["init_utc"], stations, done.get(r["run_key"], 0))
            written += n
            if present:
                done[r["run_key"]] = present
        done = {k: v for k, v in done.items() if k in {r["run_key"] for r in runs}}
        if done != (old if isinstance(old, dict) else {}):
            archive.kv_set(key, done)
    return written


# ---------------------------------------------------------------- observations
def observed_increments(archive, triplet: str, since: date) -> dict[date, float]:
    """{date the value is stamped: inches of precipitation since the day before}. The gauge total only grows; a small dip is noise."""
    series = archive.obs_series(triplet, (since - timedelta(days=2)).isoformat())
    out: dict[date, float] = {}
    for d in sorted(series):
        day = date.fromisoformat(d)
        prev = series.get((day - timedelta(days=1)).isoformat())
        if prev and "PREC" in prev and "PREC" in series[d]:
            out[day] = round(max(0.0, series[d]["PREC"] - prev["PREC"]), 2)
    return out


# ---------------------------------------------------------------- scoring
def _wmean(x: np.ndarray, w: np.ndarray) -> float:
    return float((x * w).sum() / w.sum()) if len(x) and w.sum() > 0 else float("nan")


def _num(x, nd: int = 3):
    return None if x is None or (isinstance(x, float) and not math.isfinite(x)) else round(float(x), nd)


class Table:
    """The joined forecasts and observations as flat arrays: one entry per (model, station, day, lead)."""

    def __init__(self, models: list[str], rows: list[dict]):
        self.models = models
        n = len(rows)
        self.m = np.array([r["m"] for r in rows], dtype=int)
        self.lead = np.array([r["lead"] for r in rows], dtype=int)
        self.station = np.array([r["station"] for r in rows], dtype=object)
        self.region = np.array([r["region"] for r in rows], dtype=object)
        self.ord = np.array([r["day"].toordinal() for r in rows], dtype=int)
        self.fmean = np.array([r["mean"] for r in rows], dtype=float)
        self.p10 = np.array([r["p10"] for r in rows], dtype=float)
        self.p90 = np.array([r["p90"] for r in rows], dtype=float)
        self.p25 = np.array([r["p_ge25"] for r in rows], dtype=float)
        self.obs = np.array([r["obs"] for r in rows], dtype=float)
        self.n = n

    def cell(self, lead: int, since_ord: int | None, region: str | None) -> np.ndarray:
        keep = self.lead == lead
        if since_ord is not None:
            keep &= self.ord >= since_ord
        if region:
            keep &= self.region == region
        return np.where(keep)[0]


def _common(tab: Table, idx: np.ndarray):
    """Restrict a cell to the station-days every (adequately covered) model has, so models are compared on the same weather.
    -> (models kept, {model: index array ordered by key}, keys) or None."""
    keys_of: dict[int, dict] = {}
    for i in idx:
        keys_of.setdefault(int(tab.m[i]), {})[(tab.station[i], int(tab.ord[i]))] = i
    if not keys_of:
        return None
    ref = max(len(v) for v in keys_of.values())
    kept = [m for m, v in keys_of.items() if len(v) >= 0.5 * ref]          # a model with half the data of the best does not shrink everyone's sample
    shared = set.intersection(*(set(keys_of[m]) for m in kept))
    if not shared:
        return None
    keys = sorted(shared, key=lambda k: (k[1], str(k[0])))
    return sorted(kept), {m: np.array([keys_of[m][k] for k in keys]) for m in kept}, keys


def _model_scores(tab: Table, take: np.ndarray, last_ord: int) -> dict:
    o, f = tab.obs[take], tab.fmean[take]
    w = 0.5 ** ((last_ord - tab.ord[take]) / HALF_LIFE_D)
    wet = o >= WET_DAY_IN
    hit = int((wet & (tab.p25[take] >= 0.5)).sum())
    miss = int((wet & (tab.p25[take] < 0.5)).sum())
    fa = int((~wet & (tab.p25[take] >= 0.5)).sum())
    err = np.abs(f - o)
    brier = (tab.p25[take] - wet.astype(float)) ** 2
    return {"n": int(len(take)),
            "mae": _num(err.mean()), "bias": _num(f.sum() / o.sum(), 2) if o.sum() >= 0.5 else None,
            "brier": _num(brier.mean(), 4), "coverage": _num(((o >= tab.p10[take] - 1e-9) & (o <= tab.p90[take] + 1e-9)).mean(), 3),
            "pod": _num(hit / (hit + miss), 3) if hit + miss else None, "far": _num(fa / (hit + fa), 3) if hit + fa else None,
            "csi": _num(hit / (hit + miss + fa), 3) if hit + miss + fa else None, "events": hit + miss,
            "_mae_w": _wmean(err, w), "_brier_w": _wmean(brier, w), "_n_eff": float(w.sum())}


def suggested_weights(parts: dict[int, dict]) -> dict[int, tuple[float, float]]:
    """{model: (loss, weight)}. Loss is the model's recency-weighted amount error and probability score, each relative to the
    average model (1.0 = average, lower is better); weights are a softmax of it, pulled toward equal by the evidence available
    (n / (n + SHRINK_N0)), so a thin or noisy sample can never move them far from equal."""
    ids = sorted(parts)
    mae = np.array([parts[m]["_mae_w"] for m in ids])
    brier = np.array([parts[m]["_brier_w"] for m in ids])
    rel = 0.5 * mae / max(mae.mean(), 1e-9) + 0.5 * brier / max(brier.mean(), 1e-9)
    soft = np.exp(-SOFTMAX_K * (rel - rel.min()))
    soft /= soft.sum()
    n_eff = min(parts[m]["_n_eff"] for m in ids)
    lam = n_eff / (n_eff + SHRINK_N0)
    w = lam * soft + (1 - lam) / len(ids)
    return {m: (float(r), float(x)) for m, r, x in zip(ids, rel, w)}


def pairwise(tab: Table, kept: list[int], take: dict[int, np.ndarray], keys: list, rng) -> dict:
    """P(model A has the smaller absolute error than B) from resampling whole days (stations on one day share the weather)."""
    err = np.stack([np.abs(tab.fmean[take[m]] - tab.obs[take[m]]) for m in kept], axis=1)
    days = np.array([k[1] for k in keys])
    uniq, day_id = np.unique(days, return_inverse=True)
    out = {}
    if len(uniq) < 5:
        return out
    draws = rng.integers(0, len(uniq), size=(BOOTSTRAP, len(uniq)))
    count = np.bincount(day_id, minlength=len(uniq)).astype(float)
    for a in range(len(kept)):
        for b in range(len(kept)):
            if a == b:
                continue
            s = np.bincount(day_id, weights=err[:, a] - err[:, b], minlength=len(uniq))
            diff = s[draws].sum(axis=1) / count[draws].sum(axis=1)
            out[f"{tab.models[kept[a]]}|{tab.models[kept[b]]}"] = _num(float((diff < 0).mean() + 0.5 * (diff == 0).mean()), 2)
    return out


def storm_events(obs: dict[date, float]) -> list[tuple[date, date, float]]:
    """Observed storms at one station: runs of wet days (one dry day in between allowed) that total at least EVENT_TOTAL_IN."""
    days = sorted(d for d, v in obs.items() if v > 0)
    out, cur = [], []
    for d in days:
        if cur and (d - cur[-1]).days > 2:
            out.append(cur)
            cur = []
        cur.append(d)
    if cur:
        out.append(cur)
    res = []
    for c in out:
        tot = sum(obs[d] for d in c)
        if tot >= EVENT_TOTAL_IN:
            res.append((c[0], c[-1], round(tot, 2)))
    return res


def timing_for_event(obs: dict[date, float], fc: dict[date, float], first: date, last: date) -> dict | None:
    """Compare one observed storm with one model's forecast of it: centroid (precipitation-weighted mean day) of each over the storm
    plus a margin. -> {fc_total, err_days (None when the model missed it), obs_total} or None when the forecast days are not there."""
    span = [first + timedelta(days=i) for i in range(-EVENT_MARGIN_D, (last - first).days + EVENT_MARGIN_D + 1)]
    have = [d for d in span if d in fc]
    if len(have) < 0.8 * len(span):
        return None
    o = np.array([obs.get(d, 0.0) for d in have])
    f = np.array([fc[d] for d in have])
    idx = np.array([d.toordinal() for d in have], dtype=float)
    if o.sum() <= 0:
        return None
    # both totals cover the storm and the margin days around it, so "how much" compares like with like
    out = {"obs_total": round(float(sum(obs.get(d, 0.0) for d in span)), 2), "fc_total": round(float(f.sum()), 2), "err_days": None}
    if f.sum() >= 0.25 * o.sum():
        out["err_days"] = round(float((f * idx).sum() / f.sum() - (o * idx).sum() / o.sum()), 2)
    return out


def _timing_stats(evs: list[dict]) -> dict:
    scored = [e["err_days"] for e in evs if e is not None and e["err_days"] is not None]
    n = len([e for e in evs if e is not None])
    if n < MIN_EVENTS:
        return {"events": n}
    a = np.abs(np.array(scored)) if scored else np.array([])
    return {"events": n, "missed": n - len(scored),
            "median_abs": _num(float(np.median(a)), 2) if len(a) else None,
            "mean_err": _num(float(np.mean(scored)), 2) if scored else None,
            "within1": _num(float((a <= 1.0).sum() / n), 2)}


def alignment(archive, tab_rows: list[dict], obs_dated: dict[str, dict[date, float]]) -> dict:
    """Does the observed increment dated d describe forecast day d - 1, d or d + 1? Pools every model at the 1-day lead and compares
    the model-mean forecast with the observation at each offset. A clear winner confirms SNOW_OBS_DAY_SHIFT; a tie is an unanswered question."""
    fc: dict[tuple, list[float]] = {}
    for r in tab_rows:
        if r["lead"] == 1:
            fc.setdefault((r["station"], r["day"]), []).append(r["mean"])
    mean_fc = {k: float(np.mean(v)) for k, v in fc.items()}
    out = {}
    for s in (-1, 0, 1):
        pairs = [(mean_fc[(t, d + timedelta(days=s))], v) for t, series in obs_dated.items() for d, v in series.items()
                 if (t, d + timedelta(days=s)) in mean_fc]
        if len(pairs) < 30:
            out[str(s)] = {"n": len(pairs)}
            continue
        f, o = np.array([p[0] for p in pairs]), np.array([p[1] for p in pairs])
        corr = float(np.corrcoef(f, o)[0, 1]) if f.std() > 0 and o.std() > 0 else None
        out[str(s)] = {"n": len(pairs), "corr": _num(corr, 3), "mae": _num(np.abs(f - o).mean())}
    return out


def build_summary(archive, models: list[dict], stations: list[dict], shift: int, today: date, now: float) -> dict:
    """Everything the performance page shows, from the stored snapshots and observations."""
    ids = [m["id"] for m in models]
    by_trip = {s["triplet"]: s for s in stations}
    since = today - timedelta(days=400)
    fc_rows = archive.fcst_since(since.isoformat())
    obs_dated = {t: observed_increments(archive, t, since) for t in by_trip}
    through = max((max(v) for v in obs_dated.values() if v), default=None)
    rows, raw = [], []
    for r in fc_rows:
        t = r["station"]
        if t not in by_trip or r["model"] not in ids:
            continue
        day = date.fromisoformat(r["target_day"])
        raw.append({"station": t, "day": day, "lead": r["lead_d"], "mean": r["mean"]})
        o = obs_dated[t].get(day - timedelta(days=shift))
        if o is None:
            continue
        rows.append({"m": ids.index(r["model"]), "lead": r["lead_d"], "station": t, "region": by_trip[t]["region"], "day": day,
                     "mean": r["mean"], "p10": r["p10"], "p90": r["p90"], "p_ge25": r["p_ge25"], "obs": o})
    tab = Table(ids, rows)
    last_day = max((r["day"] for r in rows), default=today)
    last_ord = last_day.toordinal()
    rng = np.random.default_rng(12345)
    regions = ["all"] + [k for k in REGION_NAMES if any(s["region"] == k for s in stations)]

    # observed storms and each model's timing of them, per lead
    fc_mean: dict[tuple, dict[date, float]] = {}
    for r in rows:
        fc_mean.setdefault((r["m"], r["lead"], r["station"]), {})[r["day"]] = r["mean"]
    events = []
    for t, series in obs_dated.items():
        shifted = {d + timedelta(days=shift): v for d, v in series.items()}
        for first, last, tot in storm_events(shifted):
            ev = {"station": t, "name": by_trip[t]["name"], "resort": by_trip[t]["resort"], "region": by_trip[t]["region"],
                  "start": first.isoformat(), "end": last.isoformat(), "total": tot, "leads": {}}
            for lead in LEADS:
                per = {}
                for mi, mid in enumerate(ids):
                    res = timing_for_event(shifted, fc_mean.get((mi, lead, t), {}), first, last)
                    if res:
                        per[mid] = res
                if per:
                    ev["leads"][str(lead)] = per
            events.append(ev)

    scores: dict = {}
    for wname, wdays in WINDOWS:
        since_ord = None if wdays is None else last_ord - wdays + 1
        scores[wname] = {}
        for region in regions:
            cells = {}
            for lead in LEADS:
                idx = tab.cell(lead, since_ord, None if region == "all" else region)
                cell: dict = {"n": 0, "models": {}}
                com = _common(tab, idx) if len(idx) else None
                if com:
                    kept, take, keys = com
                    cell["n"] = len(keys)
                    if len(keys) >= MIN_N:
                        parts = {m: _model_scores(tab, take[m], last_ord) for m in kept}
                        wts = suggested_weights(parts)
                        for m in kept:
                            d = {k: v for k, v in parts[m].items() if not k.startswith("_")}
                            d["loss"], d["weight"] = _num(wts[m][0], 3), _num(wts[m][1], 3)
                            cell["models"][ids[m]] = d
                        cell["ranked"] = [ids[m] for m in sorted(kept, key=lambda m: wts[m][0])]
                        if region == "all":
                            cell["pairs"] = pairwise(tab, kept, take, keys, rng)
                    cell["excluded"] = [ids[m] for m in range(len(ids)) if m not in kept and (tab.m[idx] == m).any()]
                evs = [e for e in events if (since_ord is None or date.fromisoformat(e["end"]).toordinal() >= since_ord)
                       and (region == "all" or e["region"] == region)]
                for mid in cell["models"]:
                    cell["models"][mid]["timing"] = _timing_stats([e["leads"].get(str(lead), {}).get(mid) for e in evs])
                cells[str(lead)] = cell
            scores[wname][region] = cells

    series = {}
    for lead in LEADS:
        idx = tab.cell(lead, last_ord - 59, None)
        days = sorted({int(tab.ord[i]) for i in idx})
        per = {}
        for mi, mid in enumerate(ids):
            mine = idx[tab.m[idx] == mi]
            by_day: dict[int, list[float]] = {}
            for i in mine:
                by_day.setdefault(int(tab.ord[i]), []).append(abs(tab.fmean[i] - tab.obs[i]))
            per[mid] = [_num(float(np.mean(by_day[d]))) if d in by_day else None for d in days]
        series[str(lead)] = {"days": [date.fromordinal(d).isoformat() for d in days], "mae": per}

    recent = sorted(events, key=lambda e: (e["end"], e["total"]), reverse=True)[:14]
    return {"generated": now, "through": through.isoformat() if through else None, "shift": shift, "leads": list(LEADS),
            "models": [{"id": m["id"], "name": m.get("name", m["id"]), "short": m.get("short", m["id"]), "ai": bool(m.get("ai"))} for m in models],
            "windows": [w for w, _ in WINDOWS], "regions": [{"id": r, "name": "All stations" if r == "all" else REGION_NAMES[r]} for r in regions],
            "stations": len(stations), "pairs": int(tab.n), "scores": scores, "series": series, "events": recent,
            "alignment": alignment(archive, raw, obs_dated), "params": {
                "wet_day_in": WET_DAY_IN, "event_total_in": EVENT_TOTAL_IN, "half_life_days": HALF_LIFE_D, "shrink_n0": SHRINK_N0,
                "min_n": MIN_N}}


# ---------------------------------------------------------------- what the website serves
def view(summary: dict | None, window: str, region: str, stations: int = 0) -> dict | None:
    """One window and region of the stored summary, as /api/performance returns it. None when the region is unknown;
    {"ready": False} when nothing has been scored yet. Pure: the website reads the stored document and does no scoring."""
    if not summary:
        return {"ready": False, "stations": stations}
    if region not in {r["id"] for r in summary["regions"]} or window not in summary["scores"]:
        return None
    head = {k: v for k, v in summary.items() if k != "scores"}
    return {**head, "ready": True, "window": window, "region": region, "cells": summary["scores"][window][region]}


# ---------------------------------------------------------------- the ingest step
def update(archive, settings, models: list[dict], now: float | None = None, force: bool = False) -> dict:
    """Record the new runs, prune old snapshots, and rewrite the summary if anything changed (or it is stale)."""
    import time
    now = time.time() if now is None else now
    stations = station_points(settings.verify_stations)
    if not stations:
        return {"written": 0, "summary": False, "off": True}
    ids = [m["id"] for m in models]
    written = record_new_runs(archive, ids, {s["id"]: s["triplet"] for s in stations}, now)
    archive.fcst_prune(settings.verify_days, now)
    archive.prune_points(STATION_PREFIX, getattr(settings, "station_keep_days", 2.0), now)       # after recording: the payloads are no longer needed
    old = archive.kv_get(SUMMARY_KEY)
    stale = not old or now - float(old.get("generated", 0)) > 6 * 3600      # SNOTEL adds a day once a day; six hours is soon enough (each rebuild reads the observations)
    if written or stale or force:
        archive.kv_set(SUMMARY_KEY, build_summary(archive, models, stations, settings.obs_day_shift, local_today(), now))
        return {"written": written, "summary": True}
    return {"written": written, "summary": False}
