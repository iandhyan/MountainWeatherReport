"""HRRR short-range snowfall (NOAA, 3 km, hourly, 48 hours) at the forecast points.

Source: the HRRR files on AWS Open Data (free, no key). Each forecast hour is one GRIB2 file; only the single accumulated
snowfall message (ASNOW, metres of snow since the start of the run) is downloaded, by byte range, and sampled at the nearest
grid cell of every point. One run (4 a day: 00, 06, 12 and 18Z) is stored once, all or nothing, and never fetched again.

HRRR's snowfall uses its own snow-to-liquid ratio, so it can differ from the ensemble numbers because of the ratio as well as
the precipitation. The mountain boost is not applied to it: HRRR already resolves terrain at 3 km.
"""
from __future__ import annotations

import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone

import numpy as np

from . import radar as R
from .archive import Archive

SNOW_RX = re.compile(r":ASNOW:surface:0-\d+ (hour|day) acc fcst")
HGT_RX = re.compile(r":HGT:surface")
M_TO_IN = 39.3701
HOURS = 48
POLL_S = 7200                              # HRRR runs reach 48 h only at 00/06/12/18Z, so a look every 2 hours loses nothing
WORKERS = 4


def grib_message(url: str, rx: re.Pattern) -> bytes:
    """Byte-range download of the first message in a HRRR file whose index line matches `rx`."""
    lines = R._get(url + ".idx").text.splitlines()
    for i, ln in enumerate(lines):
        if rx.search(ln):
            start = int(ln.split(":")[1])
            end = int(lines[i + 1].split(":")[1]) - 1 if i + 1 < len(lines) else None
            return R._get(url, headers={"Range": f"bytes={start}-{end}" if end is not None else f"bytes={start}-"}).content
    raise LookupError(f"{rx.pattern} not in {url}.idx")


class Sampler:
    """Nearest HRRR grid cell for each point (built once per run from the grid's latitude and longitude)."""

    def __init__(self, lat: np.ndarray, lon: np.ndarray, locs: list[dict]):
        from scipy.spatial import cKDTree
        k = np.cos(np.radians(40.0))
        tree = cKDTree(np.column_stack([lat.ravel(), lon.ravel() * k]))
        d, self.idx = tree.query(np.array([[p["lat"], p["lon"] * k] for p in locs]))
        self.km = d * 111.2

    def sample(self, field: np.ndarray) -> np.ndarray:
        return field.ravel()[self.idx]


# ---- pure helpers (tested without any network) ----
def interp_cum(init_ts: float, cum_in: list[float], ts: float) -> float:
    """Cumulative snowfall (inches since the run started) at unix time `ts`, linear between hourly values."""
    h = (ts - init_ts) / 3600.0
    h = min(max(h, 0.0), len(cum_in) - 1)
    lo = int(np.floor(h))
    hi = min(lo + 1, len(cum_in) - 1)
    return float(cum_in[lo] + (cum_in[hi] - cum_in[lo]) * (h - lo))


def day_totals(init_ts: float, cum_in: list[float], days: list, midnight) -> list[dict]:
    """Snowfall for each local calendar day that the run covers completely. `midnight(date)` -> unix time of local 00:00."""
    out = []
    end_ts = init_ts + (len(cum_in) - 1) * 3600
    for d in days:
        t0, t1 = midnight(d), midnight(_next(d))
        if t0 >= init_ts and t1 <= end_ts:
            out.append({"date": d.isoformat(), "snow_in": round(interp_cum(init_ts, cum_in, t1) - interp_cum(init_ts, cum_in, t0), 3)})
    return out


def _next(d):
    from datetime import timedelta
    return d + timedelta(days=1)


class Hrrr:
    def __init__(self, archive: Archive, locs: list[dict], poll_s: float = POLL_S):
        self.archive, self.locs, self.poll_s = archive, locs, poll_s
        self.state = "idle"                    # idle | fetching | ready | error
        self.progress = {"done": 0, "total": HOURS}
        self.last_error: str | None = None
        self.last_ok: float | None = None
        self.next_check: float | None = None
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._busy = threading.Lock()

    # ---- one run ----
    def fetch_run(self, run: datetime) -> dict[str, dict]:
        """All 48 hours for every point, or an exception. Nothing partial is ever returned."""
        urls = {f: R.HRRR_URL.format(d=run, f=f) for f in range(1, HOURS + 1)}
        lat, lon, hgt = R.decode(grib_message(urls[1], HGT_RX))
        smp = Sampler(lat, lon, self.locs)
        terrain = smp.sample(hgt)
        cum = np.zeros((HOURS + 1, len(self.locs)))
        self.progress = {"done": 0, "total": HOURS}

        def one(f: int):
            _, _, v = R.decode(grib_message(urls[f], SNOW_RX))
            self.progress["done"] += 1
            return f, smp.sample(v)

        with ThreadPoolExecutor(WORKERS) as pool:
            for f, vals in pool.map(one, range(1, HOURS + 1)):
                cum[f] = vals
        cum = np.maximum.accumulate(np.clip(cum, 0.0, None) * M_TO_IN, axis=0)      # inches, never decreasing
        iso = run.strftime("%Y-%m-%dT%H:%MZ")
        return {p["id"]: {"run": iso, "cum_in": [round(float(x), 3) for x in cum[:, i]], "terrain_m": round(float(terrain[i]), 1),
                          "grid_km": round(float(smp.km[i]), 2)} for i, p in enumerate(self.locs)}

    def latest_run(self, now: datetime | None = None) -> datetime | None:
        now = now or datetime.now(timezone.utc)
        return next((t for t in R._synoptic_candidates(now) if R._exists(R.HRRR_URL.format(d=t, f=HOURS) + ".idx")), None)

    def check_once(self) -> str:
        if not self._busy.acquire(blocking=False):
            return "busy"
        try:
            run = self.latest_run()
            if run is None:
                raise RuntimeError("no HRRR run with all 48 hours published in the last 30 hours")
            key = run.strftime("%Y%m%dT%H")
            if {p["id"] for p in self.locs} <= self.archive.hrrr_points(key):
                self.state, self.last_error, self.last_ok = "ready", None, time.time()
                return "have"
            self.state = "fetching"
            payloads = self.fetch_run(run)
            self.archive.hrrr_put(key, int(run.timestamp()), payloads)
            self.archive.log("hrrr", key, 200)
            self.state, self.last_error, self.last_ok = "ready", None, time.time()
            return "stored"
        except Exception as e:
            self.last_error = f"{type(e).__name__}: {e}"[:200]
            self.state = "ready" if self.archive.hrrr_summary()["runs"] else "error"
            self.archive.log("error", "hrrr", None, self.last_error)
            return "error"
        finally:
            self._busy.release()

    # ---- background ----
    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._loop, daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()

    def _loop(self) -> None:
        while not self._stop.is_set():
            self.check_once()
            wait = self.poll_s if self.last_error is None else 900
            self.next_check = time.time() + wait
            self._stop.wait(wait)
