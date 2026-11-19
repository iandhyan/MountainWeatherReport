"""
Colorado ski resort snow outlook (Open-Meteo ensembles, free, no API key)
Winter Park, Copper Mountain, Arapahoe Basin | next 15 days, starting tomorrow

Console: one-line headline per resort, daily median snow, totals by window.
Chart: one 2x2 figure comparing all resorts.
Values are medians of ~80 ensemble runs; shading/whiskers = likely range (10th-90th percentile).

Requires: pip install requests pandas matplotlib
"""
import os
from datetime import timedelta

import matplotlib.pyplot as plt
import numpy as np
import pandas as pd
import requests

# =============================== SETTINGS ===============================
RESORTS = {
    # Sunspot Lodge, 10,700 ft
    "Winter Park": {"latitude": 39.870, "longitude": -105.782, "elevation": 3261, "color": "tab:blue"},
    # Mid-mountain, ~11,000 ft
    "Copper Mountain": {"latitude": 39.485, "longitude": -106.160, "elevation": 3353, "color": "tab:orange"},
    # Black Mountain Lodge, ~11,900 ft
    "Arapahoe Basin": {"latitude": 39.633, "longitude": -105.879, "elevation": 3627, "color": "tab:purple"},
}

DAYS_AHEAD = 15
TZ = "America/Denver"
ENSEMBLE_MODELS = ["ecmwf_ifs025", "gfs_seamless"]   # ~80 runs combined

SNOW_MAX_TEMP_F = 34       # precip counts as snow at or below this temp
OROGRAPHIC_FACTOR = 1.0    # boost precip for mountain effects models miss (try 1.3-1.6)

SHOW_PLOTS = True
SAVE_DIR = None            # e.g. "snow_charts" to also save a PNG
# ========================================================================

ENSEMBLE_URL = "https://ensemble-api.open-meteo.com/v1/ensemble"
TODAY = pd.Timestamp.now(tz=TZ).date()
DATES = [TODAY + timedelta(days=i) for i in range(1, DAYS_AHEAD + 1)]
TICKS = [f"{d:%a}\n{d:%b} {d.day}" for d in DATES]

BUCKETS = {f"Days {a}-{min(a + 4, DAYS_AHEAD)}": (a, min(a + 4, DAYS_AHEAD)) for a in range(1, DAYS_AHEAD + 1, 5)}
TOTAL = "Total"
LABELS = list(BUCKETS) + [TOTAL]

plt.rcParams.update({
    "font.size": 9,
    "axes.titlesize": 10,
    "axes.titleweight": "bold",
    "axes.labelsize": 9,
    "xtick.labelsize": 8,
    "ytick.labelsize": 8,
    "legend.fontsize": 8,
    "legend.frameon": False,
    "axes.spines.top": False,
    "axes.spines.right": False,
})
pd.set_option("display.width", 200)


# =============================== DATA ===============================
def snow_ratio(temp_f: pd.Series) -> pd.Series:
    """Rough snow-to-liquid ratio: ~8:1 near 34F, ~16:1 at 20F, capped at 20:1."""
    return (10 + 0.5 * (32 - temp_f)).clip(8, 20)


def hourly_snow(precip_in: pd.Series, temp_f: pd.Series) -> pd.Series:
    return precip_in * OROGRAPHIC_FACTOR * snow_ratio(temp_f) * (temp_f <= SNOW_MAX_TEMP_F)


def get_hourly(model: str, cfg: dict) -> pd.DataFrame:
    params = {
        "latitude": cfg["latitude"],
        "longitude": cfg["longitude"],
        "elevation": cfg["elevation"],
        "hourly": "temperature_2m,precipitation",
        "models": model,
        "forecast_days": DAYS_AHEAD + 1,
        "timezone": TZ,
        "temperature_unit": "fahrenheit",
        "precipitation_unit": "inch",
    }
    resp = requests.get(ENSEMBLE_URL, params=params, timeout=60)
    resp.raise_for_status()
    df = pd.DataFrame(resp.json()["hourly"])
    df["date"] = pd.to_datetime(df["time"]).dt.date
    return df


def ensemble_daily(cfg: dict):
    """Daily high, low, snow per ensemble member (rows = DATES, cols = members)."""
    his, los, snows = [], [], []
    for model in ENSEMBLE_MODELS:
        try:
            h = get_hourly(model, cfg)
            t_cols = [c for c in h.columns if c.startswith("temperature_2m")]
            snow = pd.DataFrame({
                f"{model}:{c}": hourly_snow(h[c.replace("temperature_2m", "precipitation", 1)], h[c])
                for c in t_cols
            })
        except (requests.RequestException, KeyError, ValueError) as e:
            print(f"  ! {model} failed: {e}")
            continue
        g = h.groupby("date")
        his.append(g[t_cols].max().add_prefix(f"{model}:"))
        los.append(g[t_cols].min().add_prefix(f"{model}:"))
        snows.append(snow.groupby(h["date"]).sum(min_count=1))
    if not his:
        return None
    return {k: pd.concat(v, axis=1).reindex(DATES) for k, v in (("hi", his), ("lo", los), ("snow", snows))}


def chance(snow: pd.DataFrame, inches: float) -> pd.Series:
    n = snow.notna().sum(axis=1)
    return ((snow >= inches).sum(axis=1) / n * 100).fillna(0).round().astype(int)


def window_totals(snow: pd.DataFrame) -> pd.DataFrame:
    """Per-run totals per window; NaN where a run doesn't cover the full window."""
    lead = np.arange(1, len(snow) + 1)
    cols = {}
    for name, (a, b) in BUCKETS.items():
        sel = snow[(lead >= a) & (lead <= b)]
        tot = sel.sum(min_count=1)
        tot[sel.notna().sum() < (b - a + 1)] = np.nan
        cols[name] = tot
    out = pd.DataFrame(cols)
    out[TOTAL] = out[list(BUCKETS)].sum(axis=1, min_count=len(BUCKETS))
    return out


def summarize(name: str, cfg: dict, ens: dict) -> dict:
    s = ens["snow"]
    return {
        "name": name,
        "color": cfg["color"],
        "snow_med": s.median(axis=1),
        "cum": s.cumsum(),
        "hi": ens["hi"].median(axis=1),
        "lo": ens["lo"].median(axis=1),
        "chance1": chance(s, 1),
        "totals": window_totals(s).quantile([0.1, 0.5, 0.9]),   # rows: 0.1 / 0.5 / 0.9
    }


# =============================== CONSOLE ===============================
def fmt_range(t: pd.DataFrame, col: str) -> str:
    m, lo, hi = t.at[0.5, col], t.at[0.1, col], t.at[0.9, col]
    return "-" if pd.isna(m) else f'{m:.1f}" ({lo:.0f}-{hi:.0f})'


def print_summary(results: list) -> None:
    print(f"\nSnow outlook | next {DAYS_AHEAD} days from {TODAY:%b %d} | median (likely range)\n")
    for r in results:
        best, cold = r["chance1"].idxmax(), r["lo"].idxmin()
        print(f'{r["name"]:<16} {fmt_range(r["totals"], TOTAL):<18} | '
              f'best day {best:%a %b %d} ({r["chance1"].max()}% chance 1"+) | '
              f'coldest night {cold:%a %b %d} (~{r["lo"].min():.0f}F)')

    print("\nSnow totals by window (inches)")
    tot = pd.DataFrame({r["name"]: [fmt_range(r["totals"], c) for c in LABELS] for r in results}, index=LABELS).T
    print(tot.to_string())

    print("\nDaily snow, median (inches)")
    daily = pd.DataFrame({r["name"]: r["snow_med"].round(1) for r in results})
    daily.index = [f"{d:%a %b %d}" for d in DATES]
    print(daily.to_string(na_rep="-"))


# =============================== CHART ===============================
def plot(results: list):
    x = np.arange(len(DATES))
    n = len(results)
    w = 0.8 / n

    fig, ((ax_day, ax_cum), (ax_tmp, ax_tot)) = plt.subplots(2, 2, figsize=(14, 8.5), constrained_layout=True)
    fig.suptitle(f"Colorado snow outlook  |  next {DAYS_AHEAD} days from {TODAY:%b %d}",
                 fontsize=13, fontweight="bold")

    for i, r in enumerate(results):
        c = r["color"]
        off = (i - (n - 1) / 2) * w

        # Daily snow
        ax_day.bar(x + off, r["snow_med"].fillna(0), w, color=c, label=r["name"])

        # Accumulated snow
        cum = r["cum"]
        med = cum.median(axis=1)
        ax_cum.fill_between(x, cum.quantile(0.1, axis=1), cum.quantile(0.9, axis=1), color=c, alpha=0.12, lw=0)
        ax_cum.plot(x, med, color=c, lw=2)
        if pd.notna(med.iloc[-1]):
            ax_cum.annotate(f'{med.iloc[-1]:.0f}"', (x[-1], med.iloc[-1]), xytext=(4, 0),
                            textcoords="offset points", va="center", color=c, fontsize=8, fontweight="bold")

        # Temperature
        ax_tmp.plot(x, r["hi"], color=c, lw=1.8)
        ax_tmp.plot(x, r["lo"], color=c, lw=1.8, ls="--")

        # Totals by window
        t = r["totals"]
        m = t.loc[0.5, LABELS].to_numpy(dtype=float)
        lo = t.loc[0.1, LABELS].to_numpy(dtype=float)
        hi = t.loc[0.9, LABELS].to_numpy(dtype=float)
        xt = np.arange(len(LABELS)) + off
        yerr = np.nan_to_num(np.vstack([m - lo, hi - m]).clip(min=0))
        ax_tot.bar(xt, np.nan_to_num(m), w, color=c, yerr=yerr, capsize=2,
                   error_kw={"elinewidth": 0.8, "ecolor": "0.35"})
        for xi, v, top in zip(xt, m, hi):
            if pd.notna(v):
                ax_tot.annotate(f"{v:.0f}", (xi, np.nanmax([v, top])), xytext=(0, 2),
                                textcoords="offset points", ha="center", fontsize=7)

    for ax in (ax_day, ax_cum, ax_tmp):
        ax.set_xticks(x[::2])
        ax.set_xticklabels(TICKS[::2])
        ax.grid(axis="y", alpha=0.3)

    ax_day.set(title="Daily snowfall (median)", ylabel="inches")
    ax_day.set_ylim(bottom=0)
    ax_day.legend(loc="upper right")

    ax_cum.set(title="Accumulated snow (shaded = likely range)", ylabel="inches")
    ax_cum.set_ylim(bottom=0)
    ax_cum.set_xlim(-0.5, len(x) + 0.5)

    ax_tmp.axhline(32, color="0.5", lw=0.8, ls=":")
    ax_tmp.set(title="Temperature, median (solid = high, dashed = low)", ylabel="°F")

    ax_tot.set_xticks(np.arange(len(LABELS)))
    ax_tot.set_xticklabels(LABELS)
    ax_tot.set(title="Snow totals by window (median, whiskers = likely range)", ylabel="inches")
    ax_tot.grid(axis="y", alpha=0.3)
    ax_tot.margins(y=0.12)

    return fig


# =============================== MAIN ===============================
def main() -> None:
    results = []
    for name, cfg in RESORTS.items():
        print(f"Fetching {name}...")
        ens = ensemble_daily(cfg)
        if ens is None:
            print(f"  ! no data for {name}")
            continue
        results.append(summarize(name, cfg, ens))

    if not results:
        return

    print_summary(results)
    fig = plot(results)

    if SAVE_DIR:
        os.makedirs(SAVE_DIR, exist_ok=True)
        path = os.path.join(SAVE_DIR, f"snow_outlook_{TODAY}.png")
        fig.savefig(path, dpi=150, bbox_inches="tight")
        print(f"Saved {path}")

    if SHOW_PLOTS:
        plt.show()


if __name__ == "__main__":
    main()
