"""Large-scale weather pattern, day 0 to 15: NOAA GEFS ensemble-mean and spread fields.

Source: GEFS on AWS Open Data (free, no key). For each 6-hourly step, from the analysis (f000) to day 16 (f384), only the few
GRIB2 messages needed are downloaded by byte range (the .idx sidecar gives the offsets):
  500 mb height, mean sea-level pressure, 850 mb temperature, 250 mb and 700 mb wind (ensemble mean)
  500 mb height and sea-level pressure spread (ensemble standard deviation)
A cycle is stored once, all or nothing, as one compressed file (data/pattern/ locally, or the "pattern/" folder of a Supabase
bucket, see app/blobstore.py) and never fetched again. `latest.json` names the newest one, so a reader that cannot list the
bucket (the web tier) still finds it.

Honest scope: these are ensemble MEANS. The mean smooths features that the members disagree about, so a day-12 low is a
blur, not a storm; the spread layer shows where members disagree. Fronts are not model output; the "front proxy" is the
horizontal gradient of 850 mb temperature, where warm and cold air sit side by side.
The anomaly is against the NCEP/NCAR 1991-2020 daily 500 mb height climatology (NOAA PSL), downloaded once and cut to the region.
"""
from __future__ import annotations

import io
import json
import re
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path

import numpy as np

from . import radar as R
from .blobstore import LOCAL_DIRS, BlobStore, LocalStore

ROOT = Path(__file__).resolve().parent.parent
DIR = LOCAL_DIRS["pattern"]
CYCLE_RE = re.compile(r"^gefs_\d{10}\.npz$")
CLIM_NAME = "clim500.npz"
LATEST = "latest.json"
REFRESH_S = 60                                      # how often a store without cheap stat() is re-checked for a newer cycle
BASE = "https://noaa-gefs-pds.s3.amazonaws.com/gefs.{d:%Y%m%d}/{d:%H}/atmos/pgrb2ap5/{kind}.t{d:%H}z.pgrb2a.0p50.f{f:03d}"
CLIM_URL = "https://downloads.psl.noaa.gov/Datasets/ncep.reanalysis.derived/pressure/hgt.day.ltm.1991-2020.nc"
HOURS = list(range(0, 385, 6))                      # 65 steps: analysis to day 16
LAST_HOUR = HOURS[-1]
LAT_N, LAT_S, LON_W, LON_E = 65.0, 20.0, 190.0, 300.0      # lon 0-360: 170W to 60W
POLL_S = 1800
WORKERS = 6
KEEP = 6                                            # stored cycles kept (default; SNOW_PATTERN_KEEP overrides)

# (kind, variable, level) -> key in the stored arrays
MEAN_MSGS = {("geavg", "HGT", "500 mb"): "z500", ("geavg", "PRMSL", "mean sea level"): "mslp",
             ("geavg", "TMP", "850 mb"): "t850", ("geavg", "UGRD", "250 mb"): "u250", ("geavg", "VGRD", "250 mb"): "v250",
             ("geavg", "UGRD", "700 mb"): "u700", ("geavg", "VGRD", "700 mb"): "v700",
             ("gespr", "HGT", "500 mb"): "z500_sd", ("gespr", "PRMSL", "mean sea level"): "mslp_sd"}
KEYS = ["z500", "mslp", "t850", "u250", "v250", "u700", "v700", "z500_sd", "mslp_sd"]

# how each layer is packed for the browser: value -> round((value + offset) * scale) as uint16, 65535 = missing
LAYERS = {
    "z500": {"scale": 10, "offset": 0, "unit": "m"},
    "z500_anom": {"scale": 20, "offset": 1000, "unit": "m"},
    "z500_sd": {"scale": 100, "offset": 0, "unit": "m"},
    "mslp": {"scale": 20, "offset": 0, "unit": "hPa"},
    "mslp_sd": {"scale": 100, "offset": 0, "unit": "hPa"},
    "jet": {"scale": 100, "offset": 0, "unit": "m/s"},
    "front": {"scale": 1000, "offset": 0, "unit": "K per 100 km"},
    "u700": {"scale": 100, "offset": 100, "unit": "m/s"},
    "v700": {"scale": 100, "offset": 100, "unit": "m/s"},
}

# ---------------------------------------------------------------------------- download
_session = R._session


def cycle_url(cycle: datetime, kind: str, f: int) -> str:
    return BASE.format(d=cycle, kind=kind, f=f)


def parse_idx(text: str) -> list[tuple[int, str, str]]:
    """-> [(byte offset, variable, level)] in file order (the index line format is  n:offset:d=...:VAR:LEVEL:...)."""
    out = []
    for ln in text.splitlines():
        p = ln.split(":")
        if len(p) >= 6:
            out.append((int(p[1]), p[3], p[4]))
    return out


def byte_range(entries: list[tuple[int, str, str]], var: str, level: str) -> str | None:
    """HTTP Range value of one message (it ends where the next one starts; the last runs to the end of the file)."""
    for i, (off, v, lv) in enumerate(entries):
        if v == var and lv == level:
            return f"bytes={off}-{entries[i + 1][0] - 1}" if i + 1 < len(entries) else f"bytes={off}-"
    return None


def decode(msg: bytes):
    """One GRIB2 message -> (lat[nj] descending, lon[ni] in 0-360, values[nj, ni]), cut to the region."""
    import eccodes as ec
    with R._decode_lock:                              # eccodes' definition parser is not thread-safe
        gid = ec.codes_new_from_message(msg)
        try:
            ni, nj = ec.codes_get(gid, "Ni"), ec.codes_get(gid, "Nj")
            vals = np.asarray(ec.codes_get_values(gid), dtype=np.float32).reshape(nj, ni)
            lat0 = ec.codes_get(gid, "latitudeOfFirstGridPointInDegrees")
            lon0 = ec.codes_get(gid, "longitudeOfFirstGridPointInDegrees")
            dj, di = ec.codes_get(gid, "jDirectionIncrementInDegrees"), ec.codes_get(gid, "iDirectionIncrementInDegrees")
            up = bool(ec.codes_get(gid, "jScansPositively"))
        finally:
            ec.codes_release(gid)
    lat = lat0 + (dj if up else -dj) * np.arange(nj)
    lon = (lon0 + di * np.arange(ni)) % 360.0
    return crop(lat, lon, vals)


def crop(lat: np.ndarray, lon: np.ndarray, vals: np.ndarray):
    """Keep LAT_S..LAT_N (north row first) and LON_W..LON_E (west to east, 0-360 degrees)."""
    j = np.where((lat <= LAT_N + 1e-6) & (lat >= LAT_S - 1e-6))[0]
    i = np.where((lon >= LON_W - 1e-6) & (lon <= LON_E + 1e-6))[0]
    la, lo, v = lat[j], lon[i], vals[np.ix_(j, i)]
    if la[0] < la[-1]:
        la, v = la[::-1], v[::-1]
    order = np.argsort(lo)
    return la, lo[order], v[:, order]


def _fetch_step(cycle: datetime, f: int) -> tuple[dict, tuple | None]:
    """All messages of one forecast hour -> ({key: values[ny, nx]}, (lat, lon))."""
    out: dict[str, np.ndarray] = {}
    grid = None
    for kind in ("geavg", "gespr"):
        url = cycle_url(cycle, kind, f)
        try:
            entries = parse_idx(R._get(url + ".idx").text)
        except FileNotFoundError:
            continue
        for (k, var, level), key in MEAN_MSGS.items():
            if k != kind:
                continue
            rng = byte_range(entries, var, level)
            if rng is None:                           # e.g. the spread is not stored for the analysis hour
                continue
            lat, lon, v = decode(R._get(url, headers={"Range": rng}).content)
            if key == "mslp" or key == "mslp_sd":
                v = v / 100.0                          # Pa -> hPa
            elif key == "t850":
                v = v - 273.15                         # K -> C
            out[key] = v
            grid = (lat, lon)
    return out, grid


def latest_cycle(now: datetime | None = None) -> datetime | None:
    """Newest GEFS cycle (00/06/12/18Z) whose last forecast hour is already published."""
    now = (now or datetime.now(timezone.utc)).replace(minute=0, second=0, microsecond=0)
    t = now.replace(hour=now.hour - now.hour % 6)
    for _ in range(8):
        if R._exists(cycle_url(t, "geavg", LAST_HOUR) + ".idx"):
            return t
        t -= timedelta(hours=6)
    return None


# ---------------------------------------------------------------------------- climatology (for the anomaly)
def _npz_bytes(**arrays) -> bytes:
    buf = io.BytesIO()
    np.savez_compressed(buf, **arrays)
    return buf.getvalue()


def load_cycle(source) -> dict:
    """Arrays of a stored cycle (or climatology) from bytes or a file path."""
    with np.load(io.BytesIO(source) if isinstance(source, (bytes, bytearray)) else source) as z:
        return {k: z[k] for k in z.files}


def ensure_climatology(store: BlobStore | None = None) -> dict | None:
    """500 mb daily climatology cut to the region -> {"z", "lat", "lon"}. It is kept in the store; if missing it is built once from
    the NOAA PSL 256 MB file (downloaded to a temp folder, then deleted). None if unavailable."""
    store = store or LocalStore(DIR)
    try:
        have = store.get(CLIM_NAME)
        if have is not None:
            return load_cycle(have)
    except Exception:
        return None
    try:
        with tempfile.TemporaryDirectory() as tmp:
            big = Path(tmp) / "hgt_ltm.nc"
            with _session.get(CLIM_URL, stream=True, timeout=120) as r:
                r.raise_for_status()
                with open(big, "wb") as f:
                    for chunk in r.iter_content(1 << 20):
                        f.write(chunk)
            import h5py
            with h5py.File(big, "r") as f:
                lat, lon, lev = f["lat"][:], f["lon"][:], f["level"][:]
                k = int(np.argmin(np.abs(lev - 500)))
                j = np.where((lat <= LAT_N + 1e-6) & (lat >= LAT_S - 1e-6))[0]
                i = np.where((lon >= LON_W - 1e-6) & (lon <= LON_E + 1e-6))[0]
                z = np.asarray(f["hgt"][:, k, j[0]:j[-1] + 1, i[0]:i[-1] + 1], dtype=np.float32)
        out = {"z": z, "lat": lat[j], "lon": lon[i]}
        store.put(CLIM_NAME, _npz_bytes(**out), "application/octet-stream")
        return out
    except Exception:
        return None


def climatology_on_grid(clim: dict, lat: np.ndarray, lon: np.ndarray, valid: list[datetime]) -> np.ndarray:
    """Daily climatology interpolated onto the model grid -> [len(valid), ny, nx]."""
    from scipy.interpolate import RegularGridInterpolator
    cl_lat, cl_lon = clim["lat"], clim["lon"]
    order = np.argsort(cl_lat)
    glat, glon = np.meshgrid(lat, lon, indexing="ij")
    pts = np.column_stack([glat.ravel(), glon.ravel()])
    out = np.empty((len(valid), len(lat), len(lon)), dtype=np.float32)
    cache: dict[int, np.ndarray] = {}
    for n, t in enumerate(valid):
        doy = min(t.timetuple().tm_yday, 365) - 1
        if doy not in cache:
            f = RegularGridInterpolator((cl_lat[order], cl_lon), clim["z"][doy][order], bounds_error=False, fill_value=None)
            cache[doy] = f(pts).reshape(len(lat), len(lon)).astype(np.float32)
        out[n] = cache[doy]
    return out


# ---------------------------------------------------------------------------- build / load
def cycle_name(cycle: datetime) -> str:
    return f"gefs_{cycle:%Y%m%d%H}.npz"


def build_cycle(cycle: datetime, progress=None, workers: int = WORKERS, store: BlobStore | None = None,
                keep: int = KEEP) -> str:
    """Download one cycle and store it; returns its object name. Raises if any hour is missing a required field (all or nothing).
    Order matters for readers: the cycle is written first, then `latest.json` points at it, then older cycles are removed."""
    store = store or LocalStore(DIR)
    done = [0]

    def work(f: int):
        r = _fetch_step(cycle, f)
        done[0] += 1
        if progress:
            progress(done[0], len(HOURS))
        return r

    with ThreadPoolExecutor(workers) as ex:
        steps = list(ex.map(work, HOURS))
    grid = next(g for _, g in steps if g is not None)
    lat, lon = grid
    arrays = {}
    for key in KEYS:
        have = [s.get(key) for s, _ in steps]
        if key.endswith("_sd"):
            fill = np.full((len(lat), len(lon)), np.nan, np.float32)
            arrays[key] = np.stack([h if h is not None else fill for h in have])    # spread can be absent at f000
        else:
            if any(h is None for h in have):
                raise LookupError(f"{key} missing for some hours of cycle {cycle:%Y%m%d%H}")
            arrays[key] = np.stack(have)
    valid = [cycle + timedelta(hours=h) for h in HOURS]
    clim = ensure_climatology(store)
    if clim is not None:
        arrays["z500_anom"] = arrays["z500"] - climatology_on_grid(clim, lat, lon, valid)
    name = cycle_name(cycle)
    store.put(name, _npz_bytes(lat=lat, lon=lon, hours=np.array(HOURS), init=np.array([cycle.timestamp()]), **arrays),
              "application/octet-stream", cache="max-age=31536000")      # the name never maps to other bytes
    store.put(LATEST, json.dumps({"name": name, "init": cycle.timestamp(), "stored_at": time.time()}).encode(),
              "application/json", cache="max-age=60")                    # replaced in place: keep any CDN copy short-lived
    stale = [n for n in store.list() if CYCLE_RE.match(n)]
    store.delete(sorted(stale)[:-max(1, keep)])
    return name


def latest_stored(store: BlobStore | None = None) -> str | None:
    """Name of the newest stored cycle: the pointer file if there is one, else the newest name the store lists."""
    store = store or LocalStore(DIR)
    raw = store.get(LATEST)
    if raw is not None:
        try:
            name = json.loads(raw)["name"]
            if CYCLE_RE.match(name):
                return name
        except (ValueError, KeyError, TypeError):
            pass
    names = [n for n in store.list() if CYCLE_RE.match(n)]
    return max(names) if names else None


# ---------------------------------------------------------------------------- derived layers + packing
def gradient_km(field: np.ndarray, lat: np.ndarray, lon: np.ndarray) -> np.ndarray:
    """Magnitude of the horizontal gradient of `field` [..., ny, nx], per 100 km."""
    dy = 111.2 * abs(float(lat[1] - lat[0]))
    dx = 111.32 * float(lon[1] - lon[0]) * np.cos(np.deg2rad(lat))[:, None]
    gy = np.gradient(field, axis=-2) / dy
    gx = np.gradient(field, axis=-1) / dx
    return np.hypot(gx, gy) * 100.0


def layer(data: dict, name: str) -> np.ndarray | None:
    """[T, ny, nx] float array of a named layer (None if it is not available)."""
    if name == "jet":
        return np.hypot(data["u250"], data["v250"])
    if name == "front":
        from scipy.ndimage import gaussian_filter
        t = gaussian_filter(data["t850"], sigma=(0, 2, 2), mode="nearest")      # about 1 degree: the 0.5 degree field is noisy, and 850 mb is underground over the Rockies
        return gradient_km(t, data["lat"], data["lon"])
    return data.get(name)


def pack(values: np.ndarray, name: str) -> np.ndarray:
    p = LAYERS[name]
    return np.where(np.isnan(values), 65535, np.clip(np.round((values + p["offset"]) * p["scale"]), 0, 65534)).astype("<u2")


def unpack(packed: np.ndarray, name: str) -> np.ndarray:
    p = LAYERS[name]
    v = packed.astype(np.float32) / p["scale"] - p["offset"]
    return np.where(packed == 65535, np.nan, v)


def point_series(data: dict, lat: float, lon360: float) -> dict:
    """Series at the nearest grid cell for the Colorado readout."""
    j = int(np.argmin(np.abs(data["lat"] - lat)))
    i = int(np.argmin(np.abs(data["lon"] - lon360)))
    pick = lambda a: None if a is None else [None if np.isnan(x) else round(float(x), 2) for x in a[:, j, i]]
    return {"lat": float(data["lat"][j]), "lon": float(data["lon"][i]) - 360.0,
            "z500": pick(data["z500"]), "z500_sd": pick(data["z500_sd"]), "z500_anom": pick(data.get("z500_anom")),
            "mslp": pick(data["mslp"]), "t850": pick(data["t850"]), "jet": pick(layer(data, "jet"))}


# ---------------------------------------------------------------------------- storm tracks (surface lows, ensemble mean)
LOW_MAX_HPA = 1010.0           # a low must be below this
LOW_DEPTH_HPA = 3.0            # and this much lower than the average of the surrounding ~5 degrees
LINK_KM = 650.0                # farthest a low moves between two 6-hourly steps and still counts as the same storm
MIN_TRACK_STEPS = 5            # a track must last at least 24 hours
MIN_TRACK_HPA = 1006.0         # and get below this at some point
RELIABLE_HOURS = 168           # beyond this the ensemble mean is too smoothed for a track to mean much (the page draws it dashed)


def find_lows(mslp: np.ndarray, lat: np.ndarray, lon: np.ndarray) -> list[list[tuple[float, float, float]]]:
    """Per step, the centers of surface lows in the ensemble-mean field: [(lat, lon -180..180, hPa)], deepest first."""
    from scipy.ndimage import gaussian_filter, minimum_filter, uniform_filter
    sm = gaussian_filter(mslp, sigma=(0, 2, 2), mode="nearest")                      # about 1 degree
    is_min = sm == minimum_filter(sm, size=(1, 17, 17), mode="nearest")              # lowest within +-4 degrees
    deep = (uniform_filter(sm, size=(1, 21, 21), mode="nearest") - sm) >= LOW_DEPTH_HPA
    ok = is_min & deep & (sm < LOW_MAX_HPA)
    ok[:, :4, :] = ok[:, -4:, :] = False
    ok[:, :, :4] = ok[:, :, -4:] = False                                             # not on the edge of the region
    out = []
    for t in range(mslp.shape[0]):
        pts = [(float(lat[j]), float(lon[i]) - 360.0 if lon[i] > 180 else float(lon[i]), float(sm[t, j, i])) for j, i in np.argwhere(ok[t])]
        out.append(sorted(pts, key=lambda p: p[2]))
    return out


def _km(a: tuple[float, float], b: tuple[float, float]) -> float:
    return float(np.hypot((a[0] - b[0]) * 111.2, (a[1] - b[1]) * 111.32 * np.cos(np.deg2rad((a[0] + b[0]) / 2))))


def link_tracks(lows: list[list[tuple[float, float, float]]], hours: list[int]) -> list[dict]:
    """Join lows of consecutive steps into storm tracks: the nearest unclaimed low within LINK_KM continues a track
    (one missed step is allowed). Short or shallow tracks are dropped. -> [{"points": [[hour, lat, lon, hPa], ...]}]"""
    tracks: list[dict] = []
    active: list[dict] = []
    for t, found in enumerate(lows):
        pairs = sorted(((_km((tr["last"][0], tr["last"][1]), (p[0], p[1])) / (1.0 + (t - tr["t"] - 1)), ti, pi)
                        for ti, tr in enumerate(active) for pi, p in enumerate(found)
                        if t - tr["t"] <= 2 and _km((tr["last"][0], tr["last"][1]), (p[0], p[1])) <= LINK_KM * (t - tr["t"])),
                       key=lambda x: x[0])
        used_t, used_p = set(), set()
        for _, ti, pi in pairs:
            if ti in used_t or pi in used_p:
                continue
            used_t.add(ti); used_p.add(pi)
            tr = active[ti]
            tr["points"].append([hours[t], round(found[pi][0], 2), round(found[pi][1], 2), round(found[pi][2], 1)])
            tr["last"], tr["t"] = found[pi], t
        for pi, p in enumerate(found):
            if pi not in used_p:
                tr = {"points": [[hours[t], round(p[0], 2), round(p[1], 2), round(p[2], 1)]], "last": p, "t": t}
                tracks.append(tr); active.append(tr)
        active = [tr for tr in active if t - tr["t"] < 2]
    keep = [tr for tr in tracks if len(tr["points"]) >= MIN_TRACK_STEPS and min(p[3] for p in tr["points"]) < MIN_TRACK_HPA]
    return [{"points": tr["points"]} for tr in keep]


def storm_tracks(data: dict) -> list[dict]:
    return link_tracks(find_lows(data["mslp"], data["lat"], data["lon"]), [int(h) for h in data["hours"]])


class Pattern:
    """Background poller: stores each new GEFS cycle once."""

    def __init__(self, poll_s: float = POLL_S, store: BlobStore | None = None, keep: int = KEEP):
        self.poll_s = poll_s
        self.store = store or LocalStore(DIR)
        self.keep = keep
        self.state = "idle"
        self.error: str | None = None
        self.progress = {"done": 0, "total": 0}
        self.next_check: float | None = None
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._cache: tuple[str, float | None, dict] | None = None
        self._checked = 0.0
        self._tracks: tuple[str, list] | None = None

    def tracks(self) -> list[dict] | None:
        d = self.data()
        if d is None or self._cache is None:
            return None
        if self._tracks is None or self._tracks[0] != self._cache[0]:
            self._tracks = (self._cache[0], storm_tracks(d))
        return self._tracks[1]

    def check_once(self) -> str:
        self.state = "checking"
        try:
            cyc = latest_cycle()
            if cyc is None:
                return "no complete cycle"
            if self.store.exists(cycle_name(cyc)):
                return "have"
            self.state = "downloading"
            build_cycle(cyc, lambda d, n: self.progress.update(done=d, total=n), store=self.store, keep=self.keep)
            self.error = None
            return "stored"
        except Exception as e:
            self.error = f"{type(e).__name__}: {e}"
            return "error"
        finally:
            self.state = "waiting"

    def data(self) -> dict | None:
        """The newest stored cycle, cached. A local store is checked on every call (a stat); a remote one at most every REFRESH_S
        seconds, so a request never waits on the network once a cycle is loaded."""
        if self._cache is not None and not self.store.local and time.time() - self._checked < REFRESH_S:
            return self._cache[2]
        try:
            name = latest_stored(self.store)
            if name is None:
                return self._cache[2] if self._cache else None
            stamp = self.store.stamp(name)
            if self._cache is None or self._cache[0] != name or self._cache[1] != stamp:
                raw = self.store.get(name)
                if raw is None:                                   # pointer ahead of the object, or it was just pruned
                    return self._cache[2] if self._cache else None
                self._cache = (name, stamp, load_cycle(raw))
            self._checked = time.time()
        except Exception as e:                                    # store unreachable: keep serving what is loaded
            self.error = f"{type(e).__name__}: {e}"
            self._checked = time.time()
            return self._cache[2] if self._cache else None
        return self._cache[2]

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
            self.next_check = time.time() + self.poll_s
            self._stop.wait(self.poll_s)
