"""The JSON answers for the default view of the site, built from a Dataset and the run history.

These are the endpoints a first visit asks for (meta, the Outlook, every resort's default tab, the run-over-run Changes, the map frames).
The routes in main.py call these functions, and so does the data job (`app/aggregate.py`), which builds them once when a new run
has landed and stores them (kv `agg/...`) so the website can hand them out without computing anything. A visitor who changes a
setting gets the same function run on the stitched arrays in memory, which is fast because no payload is decoded.

Nothing here reads the network or touches module state: everything comes in through the arguments.
"""
from __future__ import annotations

import base64
from datetime import date

import numpy as np
from fastapi import HTTPException

from . import geo, stats
from .ingest import MODELS
from .resorts import BY_ID, I70, LOC_BY_ID, LOCS, POINTS, RESORTS
from .service import LEVELS, pick

RESORT_IDS = [r["id"] for r in RESORTS]
MODEL_NAME = {m["id"]: m["name"] for m in MODELS}


# ---------------------------------------------------------------- shared helpers
def summaries(d, ids, start, end, threshold, tt, orog, weight, level="mid", models=None) -> dict:
    out = {}
    for rid in ids:
        rd = d.locs.get(rid)
        if rd is None:
            continue
        snow, idx = pick(rd, level, models)
        if not len(idx):
            raise HTTPException(422, "no runs left after filtering models")
        out[rid] = stats.summarize(snow, idx, d.horizon, start, end, threshold, orog, weight, tt)
    return out


def _rain(rd, level, ms, start, end, horizon, weight, daily=True) -> dict | None:
    """Rain or mix at `level`: each member's daily liquid minus the part of it that fell as snow (`stats.rain_summary`).
    None for a dataset without the liquid arrays (a compact one built for the history views)."""
    if rd.precip_d is None or not rd.elig_lv:
        return None
    keep = np.ones(len(rd.model_idx), bool) if ms is None else np.isin(rd.model_idx, list(ms))
    rain = np.maximum(rd.precip_d[keep] - rd.elig_lv.get(level, rd.elig_lv["mid"])[keep], 0.0)     # NaN stays NaN
    return stats.rain_summary(rain, rd.model_idx[keep], horizon, start, end, weight, daily)


def _md(d: date) -> str:
    return f"{d.strftime('%b')} {d.day}"


def _span(d1: date, d2: date) -> str:
    return _md(d1) if d1 == d2 else f"{_md(d1)} to {_md(d2)}"


def _fmt_in(v) -> str:
    return "n/a" if v is None else (f"{v:.0f}" if v >= 10 else f"{v:.1f}")


def _lite(s: dict, horizon: int) -> dict:
    return {"n_members": s["n_members"], "start": s["start"], "end": s["end"], "total": s["total"],
            "p_total_ge": s["p_total_ge"], "p_any_ge": s["p_any_ge"], "spark": s["daily"]["median"][:horizon]}


def defaults(d) -> dict:
    """The settings a first visit uses (the front end's DEFAULTS, with the whole forecast as the window)."""
    return dict(start=1, end=d.horizon, threshold=3.0, tt=12.0, orog=1.0, weight="run", level="mid", models="")


# ---------------------------------------------------------------- the answers
def meta(d) -> dict:
    rd0 = d.locs[RESORT_IDS[0]]
    members = {m["name"]: int((rd0.model_idx == k).sum()) for k, m in enumerate(MODELS)}
    return {
        "dates": [x.isoformat() for x in d.dates], "horizon": d.horizon,
        "models": [{"id": m["id"], "name": m["name"], "short": m["short"], "members": members[m["name"]]} for m in MODELS],
        "members": members, "resorts": [r for r in RESORTS if r["id"] in d.locs], "points": [p for p in POINTS if p["id"] in d.locs],
        "levels": list(LEVELS),
        "runs": {m: {"name": MODEL_NAME[m], "init_utc": i["init_utc"], "fetched_at": i["fetched_at"]} for m, i in d.runs.items()},
        "params": {"snow_max_temp_f": stats.SNOW_MAX_TEMP_F, "lapse_f_per_1000ft": round(stats.LAPSE_F_PER_M * 304.8, 2),
                   "ratio": {"base": stats.RATIO_BASE, "slope": stats.RATIO_SLOPE, "ref_f": stats.RATIO_REF_F,
                             "min": stats.RATIO_MIN, "max": stats.RATIO_MAX}},
        "i70": I70, "bounds": geo.BOUNDS, "regions": geo.REGIONS, "radius_km": geo.RADIUS_KM, "built_at": d.built_at,
    }


def outlook(d, hist, start, end, threshold, tt, orog, weight, level, ms, models="") -> dict:
    sums = summaries(d, RESORT_IDS, start, end, threshold, tt, orog, weight, level, ms)
    dod = hist.day_over_day(d, RESORT_IDS, start, end, threshold, tt, orog, weight, 24, level, ms)
    any_s = next(iter(sums.values()))
    d1, d2 = d.dates[any_s["start"] - 1], d.dates[any_s["end"] - 1]
    best = max(sums.items(), key=lambda kv: kv[1]["total"]["p50"] or 0)
    bs = best[1]["total"]
    headline = (f"Highest median: {BY_ID[best[0]]['name']}, {_fmt_in(bs['p50'])}″ over {_span(d1, d2)} "
                f"(10–90%: {_fmt_in(bs['p10'])} to {_fmt_in(bs['p90'])}″)")
    rows = {k: _lite(v, d.horizon) for k, v in sums.items()}
    for rid, row in rows.items():
        rain = _rain(d.locs[rid], level, ms, start, end, d.horizon, weight, daily=False)
        if rain:
            row["rain"] = {"p50": rain["total"]["p50"], "p": rain["p_any"], "min_in": rain["min_in"]}
    return {"params": {"start": start, "end": end, "threshold": threshold, "tt": tt, "orog": orog, "weight": weight,
                       "level": level, "models": models},
            "window": [d1.isoformat(), d2.isoformat()], "headline": headline,
            "resorts": rows,
            "change": {"available": dod["available"], "window": dod.get("window"), "models": dod.get("models"),
                       "prev_init": dod.get("prev_init"), "reason": dod.get("reason"),
                       "by_resort": {k: v["delta"] for k, v in dod["by_loc"].items()}}}


def resort(d, hist, rid, start, end, threshold, tt, orog, weight, level, ms) -> dict:
    if rid not in BY_ID or rid not in d.locs:
        raise HTTPException(404, "unknown resort")
    rd = d.locs[rid]
    s = summaries(d, [rid], start, end, threshold, tt, orog, weight, level, ms)[rid]
    keep = np.ones(len(rd.model_idx), bool) if ms is None else np.isin(rd.model_idx, list(ms))
    ones = np.ones(int(keep.sum()))
    s["temp"] = {"hi": [stats._clean(stats.wquantile(rd.hi[keep][:, i], ones, 0.5)) for i in range(rd.hi.shape[1])],
                 "lo": [stats._clean(stats.wquantile(rd.lo[keep][:, i], ones, 0.5)) for i in range(rd.lo.shape[1])]}
    s["rain"] = _rain(rd, level, ms, start, end, d.horizon, weight)
    d1, d2 = d.dates[s["start"] - 1], d.dates[s["end"] - 1]
    dod = hist.day_over_day(d, [rid], start, end, threshold, tt, orog, weight, 24, level, ms)
    one = dod["by_loc"].get(rid)
    change = {"available": dod["available"], "reason": dod.get("reason"), "window": dod.get("window"),
              "prev_init": dod.get("prev_init"), "models": dod.get("models"),
              "delta": one["delta"] if one else None, "before": one["before"] if one else None}
    r = BY_ID[rid]
    return {"resort": {k: r[k] for k in ("id", "name", "elev_m", "elev_ft", "base_ft", "top_ft", "lat", "lon")}, "summary": s,
            "change": change, "window": [d1.isoformat(), d2.isoformat()], "horizon": d.horizon,
            "dates": [x.isoformat() for x in d.dates]}


def changes(d, hist, poll_s, start, end, threshold, tt, orog, weight, level, ms) -> dict:
    """Day-over-day change for every resort, plus a per-state median series for sparklines."""
    dod = hist.day_over_day(d, RESORT_IDS, start, end, threshold, tt, orog, weight, 24, level, ms)
    st = hist.states()
    spark = {}
    for rid in RESORT_IDS:
        sr = hist.series(d, rid, start, end, threshold, tt, orog, weight, 24, level, ms, only=RESORT_IDS)    # every resort: one dataset per state, shared
        spark[rid] = [{"t": c["t"], "p50": (c["total"] or {}).get("p50")} for c in sr["cycles"]]
    return {"dod": dod, "spark": spark, "stored": len(st), "first_init": st[0]["init"] if st else None,
            "last_init": st[-1]["init"] if st else None, "poll_s": poll_s}


def half_days(rd, d, loc, level) -> np.ndarray:
    """Snow per member per half day (AM = 00-12, PM = 12-24 local), orographic 1, at `level`: the arrays the map is summed from.
    A stitched dataset carries them; one built straight from payloads (`assemble`) has the hours and sums them here."""
    if rd.half_lv is not None:
        return rd.half_lv[level if level in rd.half_lv else "mid"]
    z = {"base": loc.get("base_m"), "mid": loc["elev_m"], "top": loc.get("top_m")}[level]
    t = rd.temp_h if (level == "mid" or z is None) else stats.temp_at(rd.temp_h, loc["elev_m"], z)
    return stats.slot_sum(stats.hourly_snow(rd.precip_h, t, 1.0), stats.half_day_index(rd.times, d.dates), len(d.dates) * 2, 11)


def frames(d, metric, start, end, tt, orog, weight, level, ms, region) -> dict:
    """Accumulated snow since the start of the window, at the end of every half day (AM = 00-12, PM = 12-24 local).
    Each member is accumulated first and the quantile is taken across members after, so the map at any step is the
    same joint-distribution number the totals use. Values are packed as little-endian uint16 (`scale` per unit)."""
    end = min(end, d.horizon)
    start = max(1, min(start, end))
    if d.horizon < 1:
        raise HTTPException(503, "no complete forecast days yet")
    lo, hi = (start - 1) * 2, end * 2
    scale = 10000 if metric == "p_total_ge" else 100
    coords, rows, ids = [], [], []
    for lid, rd in d.locs.items():
        loc = LOC_BY_ID[lid]
        if loc["region"] != region:                  # each grid blends only the points that lie on it
            continue
        keep = np.ones(len(rd.model_idx), bool) if ms is None else np.isin(rd.model_idx, list(ms))
        if not keep.any():
            raise HTTPException(422, "no runs left after filtering models")
        half = (half_days(rd, d, loc, level)[keep] * orog)[:, lo:hi]
        ok = ~np.isnan(half).any(axis=1)
        if not ok.any():
            continue
        cm, w = np.cumsum(half[ok], axis=1), stats.weights(rd.model_idx[keep][ok], weight)
        valid = np.ones(cm.shape[0], bool)
        row = []
        for j in range(cm.shape[1]):
            col = cm[:, j]
            row.append(stats.wquantile(col, w, 0.5) if metric == "median" else stats.wmean(col, w) if metric == "mean"
                       else stats.wprob(col >= tt, valid, w))
        coords.append((loc["lat"], loc["lon"])); rows.append(row); ids.append(lid)
    if not rows:                                      # e.g. a resort added to the registry that no stored run has data for yet
        raise HTTPException(404, "no forecast data for this region yet")
    vals = np.array(rows, dtype=float)
    g = geo.idw_frames(coords, vals, region=region)
    packed = np.where(np.isnan(g["frames"]), 65535, np.clip(np.round(g["frames"] * scale), 0, 65534)).astype("<u2")
    alpha = g.pop("alpha")
    g.pop("frames")
    steps = [{"date": d.dates[(lo + j) // 2].isoformat(), "half": (lo + j) % 2} for j in range(hi - lo)]
    return {"metric": metric, "grid": g, "scale": scale, "steps": steps,
            "alpha": base64.b64encode(alpha.tobytes()).decode(),
            "frames": base64.b64encode(packed.tobytes()).decode(),
            "values": {lid: [None if np.isnan(v) else round(float(v), 4) for v in vals[i]] for i, lid in enumerate(ids)}}
