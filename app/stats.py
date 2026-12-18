"""Snow statistics computed on the JOINT (per-ensemble-member) distribution.

Rule that prevents double counting under timing uncertainty:
    never combine per-day marginals. Sum days WITHIN a member first, then take
    quantiles / probabilities ACROSS members.

Why it matters: if half the runs put a storm on Friday and half on Saturday, then
    - median of Friday is ~0 and median of Saturday is ~0, yet the median storm total is the full storm
    - P(>=1" Fri) = 50% and P(>=1" Sat) = 50% are NOT chances to be added or compared
      with P(at least one day) = 100%. The "first snow day" distribution IS mutually
      exclusive and sums to 100%.
    - means ARE additive: sum of daily means == mean of totals. Medians are not.

Quantiles use the inverse-CDF definition (smallest x with cumulative weight >= q), so
they are weight-aware and always return an observed value.
"""
from __future__ import annotations

import numpy as np

# ---- snow model (carried over from basefile.py; same constants) ----
SNOW_MAX_TEMP_F = 34.0
RATIO_BASE, RATIO_SLOPE, RATIO_REF_F, RATIO_MIN, RATIO_MAX = 10.0, 0.5, 32.0, 8.0, 20.0


# Open-Meteo adjusts temperature to the requested elevation with a fixed lapse rate (verified: 0.65 K per
# 100 m, exactly), so temperature at any other elevation is the stored value minus this per metre.
LAPSE_F_PER_M = 0.0065 * 1.8


def temp_at(temp_f, z_from_m, z_to_m):
    return temp_f - LAPSE_F_PER_M * (z_to_m - z_from_m)


def snow_line_m(temp_f, z_from_m):
    """Elevation (m) where the temperature equals the snow cutoff, given temperature at z_from_m."""
    return z_from_m + (temp_f - SNOW_MAX_TEMP_F) / LAPSE_F_PER_M


def snow_ratio(temp_f):
    """Snow-to-liquid ratio: ~8:1 near 34F, ~16:1 at 20F, capped at 20:1."""
    return np.clip(RATIO_BASE + RATIO_SLOPE * (RATIO_REF_F - temp_f), RATIO_MIN, RATIO_MAX)


def hourly_eligible_liquid(precip_in, temp_f):
    """Liquid precip that falls as snow (temperature gate only)."""
    # ECMWF IFS occasionally reports tiny negative hourly precipitation (to about -0.01 in); that is rounding noise, not snow melting away
    return np.where(temp_f <= SNOW_MAX_TEMP_F, np.maximum(precip_in, 0.0), 0.0) * np.where(np.isnan(temp_f), np.nan, 1.0)


def hourly_snow(precip_in, temp_f, orographic=1.0):
    return hourly_eligible_liquid(precip_in, temp_f) * snow_ratio(temp_f) * orographic


# ---- hourly -> daily ----
def day_index(times: np.ndarray, dates: list, shift_hours: int) -> np.ndarray:
    """Map each hourly timestamp to an index into `dates` (-1 if outside).

    Open-Meteo precipitation at time t is the sum over the PRECEDING hour, so the value
    stamped 00:00 belongs to the previous calendar day (shift_hours=1). Temperature is
    instantaneous (shift_hours=0).
    """
    t = times - np.timedelta64(shift_hours, "h")
    days = t.astype("datetime64[D]")
    d0 = np.array(dates, dtype="datetime64[D]")
    idx = np.searchsorted(d0, days)
    ok = (idx < len(d0)) & (d0[np.clip(idx, 0, len(d0) - 1)] == days)
    return np.where(ok, idx, -1)


def daily_sum(hourly: np.ndarray, didx: np.ndarray, n_days: int, min_hours: int) -> np.ndarray:
    """Per-member daily sums. A day is NaN for a member if it has any NaN hour or fewer
    than `min_hours` hours present. This is deliberate: a partial day must not be
    reported as a (too small) total."""
    m = hourly.shape[0]
    out = np.full((m, n_days), np.nan)
    for d in range(n_days):
        cols = np.where(didx == d)[0]
        if len(cols) < min_hours:
            continue
        block = hourly[:, cols]
        ok = ~np.isnan(block).any(axis=1)
        out[ok, d] = block[ok].sum(axis=1)
    return out


def half_day_index(times: np.ndarray, dates: list) -> np.ndarray:
    """Hourly timestamp -> half-day slot (2*day + 0 for AM, 2*day + 1 for PM), -1 outside `dates`.
    Precipitation stamped t covers the hour before t, so it is shifted one hour first (as in `day_index`):
    AM is 00:00-12:00 local, PM is 12:00-24:00."""
    t = times - np.timedelta64(1, "h")
    day = day_index(times, dates, 1)
    pm = (t.astype("datetime64[h]").astype(int) % 24) >= 12
    return np.where(day >= 0, day * 2 + pm.astype(int), -1)


def slot_sum(hourly: np.ndarray, sidx: np.ndarray, n_slots: int, min_hours: int) -> np.ndarray:
    """Per-member sums into half-day slots; a member's slot is NaN if any hour is missing (same rule as `daily_sum`)."""
    return daily_sum(hourly, sidx, n_slots, min_hours)


def daily_extreme(hourly: np.ndarray, didx: np.ndarray, n_days: int, fn, min_hours: int) -> np.ndarray:
    m = hourly.shape[0]
    out = np.full((m, n_days), np.nan)
    for d in range(n_days):
        cols = np.where(didx == d)[0]
        if len(cols) < min_hours:
            continue
        block = hourly[:, cols]
        ok = ~np.isnan(block).any(axis=1)
        out[ok, d] = fn(block[ok], axis=1)
    return out


def daily_snow_line(precip_h: np.ndarray, temp_h: np.ndarray, z_mid_m: float, didx: np.ndarray, n_days: int,
                    min_liquid: float = 0.01) -> np.ndarray:
    """Per member and day: precipitation-weighted mean elevation (m) of the rain/snow line. NaN on days
    with less than `min_liquid` inches of liquid, where there is no precipitation to place a line under."""
    line = snow_line_m(temp_h, z_mid_m)
    m = precip_h.shape[0]
    out = np.full((m, n_days), np.nan)
    for d in range(n_days):
        cols = np.where(didx == d)[0]
        if not len(cols):
            continue
        p, l = precip_h[:, cols], line[:, cols]
        ok = ~(np.isnan(p).any(axis=1) | np.isnan(l).any(axis=1))
        tot = p.sum(axis=1)
        good = ok & (tot >= min_liquid)
        out[good, d] = (p[good] * l[good]).sum(axis=1) / tot[good]
    return out


def daily_mean_snow_line(temp_h: np.ndarray, z_mid_m: float, didx: np.ndarray, n_days: int, min_hours: int = 24) -> np.ndarray:
    """Per member and day: mean elevation (m) where the temperature equals the snow cutoff, over all hours of the
    calendar day. It exists every day, wet or dry; the precipitation-weighted version above only exists on wet days."""
    line = snow_line_m(temp_h, z_mid_m)
    out = np.full((temp_h.shape[0], n_days), np.nan)
    for d in range(n_days):
        cols = np.where(didx == d)[0]
        if len(cols) < min_hours:
            continue
        block = line[:, cols]
        ok = ~np.isnan(block).any(axis=1)
        out[ok, d] = block[ok].mean(axis=1)
    return out


def common_horizon(snow_daily: np.ndarray) -> int:
    """Largest H such that days 1..H are complete for EVERY member (constant member set)."""
    complete = ~np.isnan(snow_daily).any(axis=0)
    h = 0
    while h < len(complete) and complete[h]:
        h += 1
    return h


# ---- weights & quantiles ----
def weights(model_idx: np.ndarray, mode: str) -> np.ndarray:
    """'run'   : every ensemble member counts once (ECMWF 51 vs GFS 31 -> ECMWF ~62%).
       'model' : each model counts equally regardless of how many members it has."""
    if mode == "model":
        w = np.zeros(len(model_idx))
        for k in np.unique(model_idx):
            sel = model_idx == k
            w[sel] = 1.0 / sel.sum()
        return w
    return np.ones(len(model_idx))


def wquantile(x: np.ndarray, w: np.ndarray, q: float) -> float:
    ok = ~np.isnan(x)
    if not ok.any():
        return float("nan")
    x, w = x[ok], w[ok]
    order = np.argsort(x, kind="stable")
    xs, ws = x[order], w[order]
    cw = np.cumsum(ws) / ws.sum()
    i = int(np.searchsorted(cw, q - 1e-12))
    return float(xs[min(i, len(xs) - 1)])


def wmean(x: np.ndarray, w: np.ndarray) -> float:
    ok = ~np.isnan(x)
    if not ok.any():
        return float("nan")
    return float((x[ok] * w[ok]).sum() / w[ok].sum())


def wprob(mask: np.ndarray, valid: np.ndarray, w: np.ndarray) -> float:
    if not valid.any():
        return float("nan")
    return float((w[valid & mask]).sum() / w[valid].sum())


def _clean(v):
    """JSON-safe float: NaN -> None, rounded."""
    if v is None:
        return None
    v = float(v)
    return None if np.isnan(v) else round(v, 4)


def first_snow_day(snow_win: np.ndarray, threshold: float) -> np.ndarray:
    """Per member: 0-based index (within the window) of the first day >= threshold; -1 if none."""
    hit = snow_win >= threshold
    any_hit = hit.any(axis=1)
    return np.where(any_hit, hit.argmax(axis=1), -1)


# ---- main summary ----
def summarize(snow1: np.ndarray, model_idx: np.ndarray, horizon: int, start: int, end: int,
              threshold: float, orographic: float, weight_mode: str,
              total_threshold: float | None = None) -> dict:
    """All headline numbers for one resort. `snow1` is members x days at orographic=1.

    start/end are 1-based inclusive day numbers and are clamped to the common horizon,
    so every number below uses the same constant set of members and days.
    `threshold` defines a snow DAY (per-day chances, first snow day, P(any day)).
    `total_threshold` defines a big WINDOW (P(window total >= x)); defaults to `threshold`.
    """
    if total_threshold is None:
        total_threshold = threshold
    snow = snow1 * orographic
    w = weights(model_idx, weight_mode)
    n_days = snow.shape[1]
    end = min(end, horizon)
    start = max(1, min(start, end))
    win = snow[:, start - 1:end]
    valid = ~np.isnan(win).any(axis=1)
    total = np.where(valid, win.sum(axis=1), np.nan)

    # per-day marginals (what the original code showed; kept so the contrast is explicit)
    daily = {"mean": [], "median": [], "p10": [], "p90": [], "p_ge": [], "n": []}
    for d in range(n_days):
        col = snow[:, d]
        v = ~np.isnan(col)
        daily["n"].append(int(v.sum()))
        daily["mean"].append(_clean(wmean(col, w)))
        daily["median"].append(_clean(wquantile(col, w, 0.5)))
        daily["p10"].append(_clean(wquantile(col, w, 0.1)))
        daily["p90"].append(_clean(wquantile(col, w, 0.9)))
        daily["p_ge"].append(_clean(wprob(col >= threshold, v, w)))

    # cumulative per member (constant member set: days 1..horizon only)
    cum = {"p10": [], "p50": [], "p90": [], "mean": []}
    if horizon:
        cm = np.cumsum(snow[:, :horizon], axis=1)      # NaN propagates: a member whose data ends early leaves from that day on
        for d in range(horizon):
            cum["p10"].append(_clean(wquantile(cm[:, d], w, 0.1)))
            cum["p50"].append(_clean(wquantile(cm[:, d], w, 0.5)))
            cum["p90"].append(_clean(wquantile(cm[:, d], w, 0.9)))
            cum["mean"].append(_clean(wmean(cm[:, d], w)))

    # timing: first day >= threshold. Mutually exclusive across days (+ none) => sums to 1.
    fsd = first_snow_day(np.nan_to_num(win, nan=-1), threshold)
    fsd = np.where(valid, fsd, -2)
    vw = w[valid].sum() or 1.0
    pmf = [_clean(w[valid & (fsd == k)].sum() / vw) for k in range(win.shape[1])]
    p_none = _clean(w[valid & (fsd == -1)].sum() / vw)
    started, run = [], 0.0
    for p in pmf:
        run += p or 0.0
        started.append(_clean(run))

    p_ge_win = [daily["p_ge"][d] for d in range(start - 1, end)]
    sum_p = float(np.nansum([p or 0 for p in p_ge_win]))
    p_any = wprob((np.nan_to_num(win, nan=-1) >= threshold).any(axis=1), valid, w)

    med_total, mean_total = wquantile(total, w, 0.5), wmean(total, w)
    naive_sum_median = float(np.nansum([daily["median"][d] or 0 for d in range(start - 1, end)]))
    naive_sum_mean = float(np.nansum([daily["mean"][d] or 0 for d in range(start - 1, end)]))

    return {
        "n_members": int(valid.sum()),
        "start": start, "end": end,
        "total": {"p10": _clean(wquantile(total, w, 0.1)), "p50": _clean(med_total),
                  "p90": _clean(wquantile(total, w, 0.9)), "mean": _clean(mean_total)},
        "p_total_ge": _clean(wprob(total >= total_threshold, valid, w)),
        "p_any_ge": _clean(p_any),
        "daily": daily,
        "cum": cum,
        "timing": {"pmf": pmf, "p_none": p_none, "started_by": started},
        "naive": {
            "sum_daily_median": _clean(naive_sum_median),
            "median_total": _clean(med_total),
            "sum_daily_mean": _clean(naive_sum_mean),
            "mean_total": _clean(mean_total),
            "sum_daily_p": _clean(sum_p),
            "p_any": _clean(p_any),
        },
    }


RAIN_MIN_IN = 0.1          # inches of liquid: the amount the chance of rain or mix is quoted for


def rain_summary(rain: np.ndarray, model_idx: np.ndarray, horizon: int, start: int, end: int, weight_mode: str,
                 daily: bool = True) -> dict:
    """Precipitation that does not fall as snow (rain or mix, inches of liquid), members x days. The same rule as
    `summarize`: days are summed within a member first, then quantiles and chances are taken across members."""
    w = weights(model_idx, weight_mode)
    end = min(end, horizon)
    start = max(1, min(start, end))
    win = rain[:, start - 1:end]
    valid = ~np.isnan(win).any(axis=1)
    total = np.where(valid, win.sum(axis=1), np.nan)
    out = {"min_in": RAIN_MIN_IN,
           "total": {"p10": _clean(wquantile(total, w, 0.1)), "p50": _clean(wquantile(total, w, 0.5)),
                     "p90": _clean(wquantile(total, w, 0.9)), "mean": _clean(wmean(total, w))},
           "p_any": _clean(wprob(total >= RAIN_MIN_IN, valid, w))}
    if daily:
        days = {"mean": [], "median": [], "p10": [], "p90": [], "p_ge": []}
        for d in range(rain.shape[1]):
            col = rain[:, d]
            days["mean"].append(_clean(wmean(col, w)))
            days["median"].append(_clean(wquantile(col, w, 0.5)))
            days["p10"].append(_clean(wquantile(col, w, 0.1)))
            days["p90"].append(_clean(wquantile(col, w, 0.9)))
            days["p_ge"].append(_clean(wprob(col >= RAIN_MIN_IN, ~np.isnan(col), w)))
        out["daily"] = days
    return out


def member_strip(snow1: np.ndarray,model_idx: np.ndarray, horizon: int, start: int, end: int,
                 threshold: float, orographic: float) -> list[dict]:
    """Rows for the member-by-day heat strip, sorted by first snow day then by total."""
    end = min(end, horizon)
    start = max(1, min(start, end))
    snow = snow1[:, :horizon] * orographic
    win = snow[:, start - 1:end]
    fsd = first_snow_day(np.nan_to_num(win, nan=-1), threshold)
    total = win.sum(axis=1)
    key = np.where(fsd < 0, 10_000, fsd)
    order = np.lexsort((-total, key))
    return [{"model": int(model_idx[i]), "first": int(fsd[i]) if fsd[i] >= 0 else None,
             "total": _clean(total[i]), "snow": [_clean(v) for v in snow[i]]} for i in order]
