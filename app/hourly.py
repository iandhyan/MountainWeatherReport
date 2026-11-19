"""Hourly profile for the current day and the next four: temperature, chance of precipitation, rain/snow mix, snowfall.

Everything comes from the hourly member arrays the live dataset already holds, so it needs no forecast request.

Two resolutions, on purpose. Temperature is smooth hourly data. Precipitation is not: the models report it in 3 hour blocks
(IFS, GFS, GEM) or 6 hour blocks (AIGEFS) and the API spreads each block evenly over its hours. So the hourly chance of
precipitation is a share of members, and amounts are summed in 3 hour blocks that end where the model blocks end (UTC multiples
of 3 hours), never cutting through one.

Same statistical rule as stats.py: hours are summed WITHIN a member first, then quantiles are taken ACROSS members.
"""
from __future__ import annotations

from datetime import date, datetime, timezone
from zoneinfo import ZoneInfo

import numpy as np

from . import stats

TZ = "America/Denver"
DAYS = 5
BLOCK_H = 3                          # model precipitation blocks are 3 h (or 6 h), aligned to UTC
SNOW_MAX_F = 32.0                    # at or below: snow
MIX_MAX_F = stats.SNOW_MAX_TEMP_F    # above SNOW_MAX_F up to here: mix (still counted as snow in every total); above: rain
WET_HOUR_IN = 0.003                  # liquid in one hour that counts as precipitation: the 0.01 in per 3 h pace
Q5 = (0.1, 0.25, 0.5, 0.75, 0.9)


def _q(col: np.ndarray, w: np.ndarray, qs) -> list:
    return [stats._clean(stats.wquantile(col, w, q)) for q in qs]


def _utc_hours(stamps: np.ndarray, tz: ZoneInfo) -> np.ndarray:
    """Local wall-clock hour stamps (datetime64[h]) -> whole hours since the Unix epoch (UTC)."""
    return np.array([int(s.replace(tzinfo=tz).timestamp() // 3600) for s in stamps.astype("datetime64[s]").astype(object)])


def profile(times: np.ndarray, precip_h: np.ndarray, temp_h: np.ndarray, w: np.ndarray, *, today: date, now: datetime | None = None,
            days: int = DAYS, orog: float = 1.0, threshold: float = 3.0) -> dict | None:
    """Members x hours arrays (temperature already at the wanted elevation, `w` the member weights) -> the profile of
    the local days today .. today + days - 1, or None when `times` does not cover them.

    Hour i is the clock hour [today 00:00 + i, +i + 1). Temperature is read at its start; precipitation of that hour is the
    value stamped at its end (Open-Meteo stamps a total at the end of the hour), paired with the temperature at that same stamp,
    exactly as stats.hourly_snow pairs them for every total in the app."""
    n = days * 24
    start = np.datetime64(datetime(today.year, today.month, today.day), "h")
    ts_t = start + np.arange(n)
    ts_p = ts_t + 1
    pos_t, pos_p = np.searchsorted(times, ts_t), np.searchsorted(times, ts_p)
    if pos_p[-1] >= len(times) or not (np.array_equal(times[pos_t], ts_t) and np.array_equal(times[pos_p], ts_p)):
        return None
    tz = ZoneInfo(TZ)
    utc_p = _utc_hours(ts_p, tz)                                  # whole UTC hour of each precipitation stamp (hour end)
    hour_start = (utc_p - 1) * 3600                               # Unix time of the start of every hour in the window

    liq = np.maximum(precip_h[:, pos_p], 0.0)                     # tiny negative values are rounding noise; NaN stays NaN
    tp = temp_h[:, pos_p]
    td = temp_h[:, pos_t]
    snow = stats.hourly_snow(liq, tp, orog)

    ok = ~np.isnan(liq)
    wet = ok & (liq >= WET_HOUR_IN) & ~np.isnan(tp)
    w2 = w[:, None]
    seen = (w2 * ok).sum(axis=0)
    wet_w = (w2 * wet).sum(axis=0)
    p_precip = np.where(seen > 0, wet_w / np.where(seen > 0, seen, 1.0), np.nan)
    kinds = {"snow": tp <= SNOW_MAX_F, "mix": (tp > SNOW_MAX_F) & (tp <= MIX_MAX_F), "rain": tp > MIX_MAX_F}
    mix = {k: np.where(wet_w > 0, (w2 * (wet & m)).sum(axis=0) / np.where(wet_w > 0, wet_w, 1.0), np.nan) for k, m in kinds.items()}

    temp = [_q(td[:, i], w, Q5) for i in range(n)]

    # 3 hour amount blocks, aligned to where the models' own blocks end
    key = (utc_p - 1) // BLOCK_H
    edges = [0] + [i for i in range(1, n) if key[i] != key[i - 1]] + [n]
    bins = []
    for a, b in zip(edges[:-1], edges[1:]):
        s_sum, l_sum = snow[:, a:b].sum(axis=1), liq[:, a:b].sum(axis=1)       # NaN if any hour in the block is missing for the member
        bins.append({"i0": a, "i1": b, "t0": int(hour_start[a]), "t1": int(hour_start[b - 1] + 3600),
                     "snow": dict(zip(("p25", "p50", "p75"), _q(s_sum, w, Q5[1:4])), mean=stats._clean(stats.wmean(s_sum, w))),
                     "liquid": dict(zip(("p25", "p50", "p75"), _q(l_sum, w, Q5[1:4])), mean=stats._clean(stats.wmean(l_sum, w)))})

    cm = np.cumsum(snow, axis=1)                                  # per member from today 00:00, then quantiles across members
    cum = {k: [] for k in ("p10", "p25", "p50", "p75", "p90", "mean")}
    for i in range(n):
        for k, v in zip(("p10", "p25", "p50", "p75", "p90"), _q(cm[:, i], w, Q5)):
            cum[k].append(v)
        cum["mean"].append(stats._clean(stats.wmean(cm[:, i], w)))

    now_i = now_temp = next24 = None
    if now is not None:
        x = (now.astimezone(timezone.utc).timestamp() - hour_start[0]) / 3600.0
        if 0 <= x < n:
            now_i = int(x)
            lo, hi = temp[now_i][2], temp[min(now_i + 1, n - 1)][2]
            now_temp = None if lo is None or hi is None else round(lo + (hi - lo) * (x - now_i), 1)
            tot = snow[:, now_i:now_i + 24].sum(axis=1)                # the next 24 hours from the current hour, summed within each member
            okm = ~np.isnan(tot)
            next24 = {"hours": min(24, n - now_i), **dict(zip(("p10", "p50", "p90"), _q(tot, w, (0.1, 0.5, 0.9)))), "mean": stats._clean(stats.wmean(tot, w)),
                      "p_ge": stats._clean(stats.wprob(tot >= threshold, okm, w)), "threshold": threshold}
    return {"start": int(hour_start[0]), "n": n, "now_index": now_i, "now_temp": now_temp, "next24": next24, "members": int(ok.all(axis=1).sum()),
            "hours": {"t": [int(t) for t in hour_start],
                      "temp": {k: [r[j] for r in temp] for j, k in enumerate(("p10", "p25", "p50", "p75", "p90"))},
                      "p_precip": [stats._clean(v) for v in p_precip],
                      "mix": {k: [stats._clean(v) for v in vals] for k, vals in mix.items()}},
            "bins": bins, "cum": cum}
