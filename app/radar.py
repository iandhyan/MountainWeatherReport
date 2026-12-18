"""NOAA simulated radar (model composite reflectivity) -> transparent PNG frames + FastAPI router.

Sources (free, no API key, AWS Open Data):
  * HRRR 3 km  - latest 00/06/12/18Z run, forecast hours 0..48   (noaa-hrrr-bdp-pds)
  * GFS 0.25   - latest run, hourly to f120 then 3-hourly to f360 (15 days)  (noaa-gfs-bdp-pds)
Only the single REFC message is downloaded (byte range from the .idx sidecar, ~1 MB/frame).
HRRR covers the start of the window, GFS takes over after HRRR's last hour.

Frames are regridded to two grids, one per `Domain`: WEST (mid-Pacific -> Colorado's eastern border) and EAST (the Great
Lakes -> the Atlantic, for New England). Each GRIB message is downloaded and decoded once and rendered onto both, and each
area has its own manifest. The grids are spaced evenly in Web-Mercator Y (not latitude) so a Leaflet ImageOverlay lines up
exactly with the basemap.

    python -m app.radar build    # fetch + render everything into radar_cache/
    python -m app.radar serve [port]   # refresh in background, serve API + demo page (default :8000)
"""
from __future__ import annotations

import hashlib
import io
import json
import math
import os
import re
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Literal

import numpy as np
import requests

from .blobstore import LOCAL_DIRS, BlobStore, LocalStore

# ---- configuration -------------------------------------------------------------------------
GRID_STEP_DEG = 0.05                       # ~5 km; also the pixel size at the equator-equivalent
MIN_DBZ = 10.0                             # below this -> fully transparent
HRRR_MAX_FXX = 48
GFS_HOURLY_FXX = 120                       # GFS publishes hourly to here, 3-hourly after
GFS_STEP = 4                               # frames beyond HRRR's 48 hours are about 4 hours apart
PLAN = "gfs-4h"                            # part of the manifest: a change of frame spacing rebuilds the list
GFS_MAX_FXX = 360                          # 15 days
CACHE_DIR = LOCAL_DIRS["radar"]
PREFIX = "/api/radar"
FRAME_CACHE = "max-age=31536000"           # a frame name embeds model, run and grid, so its bytes never change
MANIFEST_CACHE = "max-age=60"              # the manifest is replaced in place; a CDN in front of a bucket may hold it this long
MANIFEST_REFRESH_S = 60                    # a web-only process re-reads the manifest from the store at most this often

HRRR_URL = "https://noaa-hrrr-bdp-pds.s3.amazonaws.com/hrrr.{d:%Y%m%d}/conus/hrrr.t{d:%H}z.wrfsfcf{f:02d}.grib2"
GFS_URL = "https://noaa-gfs-bdp-pds.s3.amazonaws.com/gfs.{d:%Y%m%d}/{d:%H}/atmos/gfs.t{d:%H}z.pgrb2.0p25.f{f:03d}"

# NWS-style reflectivity ramp: (lower dBZ edge, hex)
LEGEND = [(10, "#04e9e7"), (15, "#019ff4"), (20, "#0300f4"), (25, "#02fd02"), (30, "#01c501"),
          (35, "#008e00"), (40, "#fdf802"), (45, "#e5bc00"), (50, "#fd9500"), (55, "#fd0000"),
          (60, "#d40000"), (65, "#bc0000"), (70, "#f800fd"), (75, "#9854c6")]
ALPHA = 200

FRAME_RE = re.compile(r"^(east_)?(hrrr|gfs)_\d{8}T\d{2}_f\d{3}_[0-9a-f]{6}\.png$")


# ---- grid ---------------------------------------------------------------------------------
def _merc_y(lat_deg):
    return np.log(np.tan(np.pi / 4 + np.radians(lat_deg) / 2))


def _merc_lat(y):
    return np.degrees(2 * np.arctan(np.exp(y)) - np.pi / 2)


def make_grid(bounds: tuple):
    """-> lats[rows] (north->south), lons[cols]; evenly spaced in Mercator Y / longitude."""
    s, w, n, e = bounds
    step = math.radians(GRID_STEP_DEG)
    ncols = int(round((e - w) / GRID_STEP_DEG)) + 1
    ys, yn = float(_merc_y(s)), float(_merc_y(n))
    nrows = int(round((yn - ys) / step)) + 1
    lats = _merc_lat(np.linspace(yn, ys, nrows))
    lons = np.linspace(w, e, ncols)
    return lats, lons


class Domain:
    """One area with its own frames and manifest."""

    def __init__(self, id: str, bounds: tuple, tz: str, utc_offset: int, prefix: str, manifest: str):
        self.id, self.bounds, self.tz = id, bounds, tz       # bounds: south, west, north, east
        self.utc_offset = utc_offset                         # used only where the time zone database is missing
        self.prefix, self.manifest = prefix, manifest        # the prefix keeps one area's cleanup away from another's frames
        # Identifies the grid + rendering recipe. It is part of every frame filename, so changing the bounds, the step or the
        # HRRR/GFS blending never reuses stale files and never hits the browser's immutable cache. Bump the "v" when the
        # pixel output changes without the grid changing.
        self.tag = hashlib.md5(repr((bounds, GRID_STEP_DEG, "v2-gfs-offshore-fill")).encode()).hexdigest()[:6]
        self.lats, self.lons = make_grid(bounds)
        self.tlat, self.tlon = np.meshgrid(self.lats, self.lons, indexing="ij")


WEST = Domain("west", (30.0, -150.0, 52.0, -102.0), "America/Denver", -7, "", "manifest.json")          # mid-Pacific -> CO east
EAST = Domain("east", (32.0, -100.0, 50.0, -62.0), "America/New_York", -5, "east_", "manifest_east.json")
DOMAINS = {d.id: d for d in (WEST, EAST)}
BOUNDS, LATS, LONS, GRID_TAG = WEST.bounds, WEST.lats, WEST.lons, WEST.tag


# ---- download -----------------------------------------------------------------------------
_session = requests.Session()


def _get(url: str, headers: dict | None = None, tries: int = 3) -> requests.Response:
    last: Exception | None = None
    for i in range(tries):
        try:
            r = _session.get(url, headers=headers, timeout=60)
            if r.status_code in (200, 206):
                return r
            if r.status_code == 404:
                raise FileNotFoundError(url)
            last = RuntimeError(f"HTTP {r.status_code} for {url}")
        except FileNotFoundError:
            raise
        except requests.RequestException as ex:
            last = ex
        time.sleep(1.5 * (i + 1))
    raise RuntimeError(str(last))


def _exists(url: str) -> bool:
    try:
        r = _session.head(url, timeout=30)
        return r.status_code == 200
    except requests.RequestException:
        return False


def fetch_refc(grib_url: str) -> bytes:
    """Byte-range download of the single REFC message using the .idx sidecar."""
    lines = _get(grib_url + ".idx").text.splitlines()
    for i, ln in enumerate(lines):
        if ":REFC:entire atmosphere:" in ln:
            start = int(ln.split(":")[1])
            end = int(lines[i + 1].split(":")[1]) - 1 if i + 1 < len(lines) else None
            rng = f"bytes={start}-{end}" if end is not None else f"bytes={start}-"
            return _get(grib_url, headers={"Range": rng}).content
    raise LookupError("REFC not in " + grib_url + ".idx")


_decode_lock = threading.Lock()     # eccodes' definition parser is not thread-safe (crashes the process)


def decode(msg: bytes):
    """GRIB2 bytes -> (lat, lon in -180..180, dbz). lat/lon are 1-D (GFS) or 2-D (HRRR)."""
    import xarray as xr
    fd, path = tempfile.mkstemp(suffix=".grib2")
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(msg)
        with _decode_lock:
            ds = xr.open_dataset(path, engine="cfgrib", backend_kwargs={"indexpath": ""})
            try:
                da = ds[list(ds.data_vars)[0]]
                vals = np.asarray(da.values, dtype=np.float32)
                lat = np.asarray(ds["latitude"].values)
                lon = np.asarray(ds["longitude"].values)
            finally:
                ds.close()
    finally:
        try:
            os.remove(path)
        except OSError:
            pass
    lon = ((lon + 180) % 360) - 180
    return lat, lon, np.nan_to_num(vals, nan=-30.0)


# ---- regridding ---------------------------------------------------------------------------
class _HrrrRegrid:
    """Nearest-neighbour map from the HRRR Lambert grid onto the target grid (built once)."""

    def __init__(self, lat2d: np.ndarray, lon2d: np.ndarray, domain: Domain):
        from scipy.spatial import cKDTree
        s, w, n, e = domain.bounds
        self.shape = domain.tlat.shape
        m = (lat2d > s - 1) & (lat2d < n + 1) & (lon2d > w - 1) & (lon2d < e + 1)
        self.src = np.flatnonzero(m.ravel())
        k = math.cos(math.radians(40.0))
        pts = np.column_stack([lat2d.ravel()[self.src], lon2d.ravel()[self.src] * k])
        tree = cKDTree(pts)
        d, i = tree.query(np.column_stack([domain.tlat.ravel(), domain.tlon.ravel() * k]))
        self.idx = self.src[i]
        self.inside = (d < 0.08).reshape(self.shape)    # target cells HRRR actually covers

    def apply(self, dbz2d: np.ndarray) -> np.ndarray:
        out = dbz2d.ravel()[self.idx].reshape(self.shape)
        return np.where(self.inside, out, -30.0)


_hrrr_regrids: dict[str, _HrrrRegrid] = {}
_hrrr_lock = threading.Lock()


def regrid_hrrr(lat, lon, dbz, fill=None, domain: Domain = WEST):
    """HRRR onto a domain's grid. HRRR only covers the continental US, so cells outside its
    domain (the open ocean) come from `fill` (a GFS grid for the same valid time) if given."""
    with _hrrr_lock:
        reg = _hrrr_regrids.get(domain.id)
        if reg is None:
            reg = _hrrr_regrids[domain.id] = _HrrrRegrid(lat, lon, domain)
    out = reg.apply(dbz)
    return out if fill is None else np.where(reg.inside, out, fill)


def regrid_gfs(lat, lon, dbz, domain: Domain = WEST):
    from scipy.interpolate import RegularGridInterpolator
    if lat[0] > lat[-1]:
        lat, dbz = lat[::-1], dbz[::-1]
    order = np.argsort(lon)
    lon, dbz = lon[order], dbz[:, order]
    f = RegularGridInterpolator((lat, lon), dbz, method="linear", bounds_error=False, fill_value=-30.0)
    return f(np.column_stack([domain.tlat.ravel(), domain.tlon.ravel()])).reshape(domain.tlat.shape)


# ---- rendering ----------------------------------------------------------------------------
def _palette():
    pal = [0, 0, 0]                                           # index 0 = transparent
    for _, hx in LEGEND:
        pal += [int(hx[i:i + 2], 16) for i in (1, 3, 5)]
    return pal + [0] * (768 - len(pal))


_EDGES = np.array([d for d, _ in LEGEND], dtype=np.float32)


def render_png_bytes(grid: np.ndarray) -> bytes:
    from PIL import Image
    idx = np.where(grid < MIN_DBZ, 0, np.digitize(grid, _EDGES)).astype(np.uint8)   # 0 or 1..14
    im = Image.fromarray(idx, "P")
    im.putpalette(_palette())
    buf = io.BytesIO()
    im.save(buf, format="PNG", transparency=0, optimize=True)
    return buf.getvalue()


def render_png(grid: np.ndarray, path: Path) -> None:
    path = Path(path)
    tmp = path.with_suffix(".tmp")
    tmp.write_bytes(render_png_bytes(grid))
    os.replace(tmp, path)


# ---- run discovery ------------------------------------------------------------------------
def _synoptic_candidates(now: datetime, n: int = 6):
    t = now.replace(minute=0, second=0, microsecond=0)
    t = t.replace(hour=(t.hour // 6) * 6)
    return [t - timedelta(hours=6 * i) for i in range(n)]


def latest_runs(now: datetime | None = None) -> tuple[datetime, datetime]:
    """Newest HRRR (f48 published) and GFS (f360 published) synoptic runs."""
    now = now or datetime.now(timezone.utc)
    hrrr = next((t for t in _synoptic_candidates(now)
                 if _exists(HRRR_URL.format(d=t, f=HRRR_MAX_FXX) + ".idx")), None)
    gfs = next((t for t in _synoptic_candidates(now)
                if _exists(GFS_URL.format(d=t, f=GFS_MAX_FXX) + ".idx")), None)
    if hrrr is None or gfs is None:
        raise RuntimeError("no published HRRR/GFS run found in the last 30 hours")
    return hrrr, gfs


def _local_midnight_utc(now: datetime, domain: Domain = WEST) -> datetime:
    try:
        from zoneinfo import ZoneInfo
        loc = now.astimezone(ZoneInfo(domain.tz))
    except Exception:
        loc = now.astimezone(timezone(timedelta(hours=domain.utc_offset)))
    return loc.replace(hour=0, minute=0, second=0, microsecond=0).astimezone(timezone.utc)


def gfs_fxx_hours() -> list[int]:
    """Forecast hours used for the long range: every 4 hours while GFS publishes hourly (to f120). After that it only publishes
    every 3 hours, so each 4-hour mark takes the nearest published hour (gaps alternate 3 and 6 hours, 4 on average); the
    frame is labelled with its real valid time."""
    out: list[int] = []
    for f in range(0, GFS_MAX_FXX + 1, GFS_STEP):
        g = f if f <= GFS_HOURLY_FXX else int(f / 3 + 0.5) * 3
        if not out or g != out[-1]:
            out.append(g)
    return out


def plan_frames(hrrr_run: datetime, gfs_run: datetime, now: datetime, domain: Domain = WEST):
    """-> list of (model, run, fxx, valid) in time order, from local 'today' to GFS_MAX_FXX."""
    start = max(hrrr_run, _local_midnight_utc(now, domain))
    out = []
    hrrr_end = hrrr_run + timedelta(hours=HRRR_MAX_FXX)
    for f in range(HRRR_MAX_FXX + 1):
        v = hrrr_run + timedelta(hours=f)
        if v >= start:
            out.append(("hrrr", hrrr_run, f, v))
    for f in gfs_fxx_hours():
        v = gfs_run + timedelta(hours=f)
        if v > hrrr_end:
            out.append(("gfs", gfs_run, f, v))
    return out


def frame_name(model: str, run: datetime, fxx: int, domain: Domain = WEST) -> str:
    return f"{domain.prefix}{model}_{run:%Y%m%dT%H}_f{fxx:03d}_{domain.tag}.png"


def _iso(t: datetime) -> str:
    return t.strftime("%Y-%m-%dT%H:%M:%SZ")


# ---- service ------------------------------------------------------------------------------
class RadarService:
    def __init__(self, cache_dir: Path = CACHE_DIR, workers: int = 6, store: BlobStore | None = None, follow: bool = False):
        """`store` holds frames and the manifest (default: the local `cache_dir`). `follow=True` is for a process that never
        builds (the web tier): it re-reads the manifest from the store now and then, since another process replaces it."""
        self.store = store or LocalStore(cache_dir)
        self.follow = follow
        self.workers = workers
        self.state = "idle"                    # idle | loading | ready | error
        self.error: str | None = None
        self.progress = {"done": 0, "total": 0}
        self._manifests: dict[str, dict] = {}        # domain id -> manifest
        self._manifest_checked = 0.0
        self._lock = threading.Lock()
        self._thread: threading.Thread | None = None
        self._load_manifest()

    @property
    def _manifest(self) -> dict | None:
        return self._manifests.get(WEST.id)

    # -- persistence
    def _load_manifest(self) -> None:
        self._manifest_checked = time.time()
        for d in DOMAINS.values():
            try:
                raw = self.store.get(d.manifest)
                if raw is not None:
                    self._manifests[d.id] = json.loads(raw)
                    self.state = "ready"
            except Exception as ex:                # unreachable store or a torn file: keep what is loaded
                self.error = f"{type(ex).__name__}: {ex}"

    def frame_url(self, name: str) -> str:
        """Where a browser gets a frame: straight from the bucket's public URL, or from this app's own route."""
        return self.store.public_url(name) or f"{PREFIX}/frames/{name}"

    # -- one forecast hour
    @staticmethod
    def _message(url: str):
        return decode(fetch_refc(url))

    def _make_frames(self, model: str, run: datetime, fxx: int, gfs_run: datetime, domains: list) -> dict[str, str]:
        """Render one forecast hour for each of `domains`, downloading and decoding every message once.
        -> {domain id: error} for the ones that failed."""
        if not domains:
            return {}
        failed: dict[str, str] = {}
        try:
            fill_msg = None
            if model == "gfs":
                msg = self._message(GFS_URL.format(d=run, f=fxx))
            else:
                msg = self._message(HRRR_URL.format(d=run, f=fxx))
                gf = int((run + timedelta(hours=fxx) - gfs_run).total_seconds() // 3600)
                if 0 <= gf <= GFS_HOURLY_FXX:          # same valid hour from GFS, for the ocean beyond HRRR's domain
                    fill_msg = self._message(GFS_URL.format(d=gfs_run, f=gf))
        except Exception as ex:
            return {d.id: f"{type(ex).__name__}: {ex}" for d in domains}
        for d in domains:
            try:
                if model == "gfs":
                    grid = regrid_gfs(*msg, domain=d)
                else:
                    fill = None if fill_msg is None else regrid_gfs(*fill_msg, domain=d)
                    grid = regrid_hrrr(*msg, fill=fill, domain=d)
                self.store.put(frame_name(model, run, fxx, d), render_png_bytes(grid), "image/png", cache=FRAME_CACHE)
            except Exception as ex:
                failed[d.id] = f"{type(ex).__name__}: {ex}"
        return failed

    # -- full build (blocking)
    def build(self, now: datetime | None = None) -> dict:
        """Render what is missing and write every domain's manifest. -> the western manifest."""
        now = now or datetime.now(timezone.utc)
        hrrr_run, gfs_run = latest_runs(now)
        plans = {d.id: plan_frames(hrrr_run, gfs_run, now, d) for d in DOMAINS.values()}
        existing = frozenset(n for n in self.store.list() if FRAME_RE.match(n))      # frames of earlier builds are reused
        jobs: dict[tuple, list] = {}                           # (model, run, fxx) -> the domains that still need it
        for did, plan in plans.items():
            d = DOMAINS[did]
            for model, run, fxx, _ in plan:
                need = jobs.setdefault((model, run, fxx), [])
                if frame_name(model, run, fxx, d) not in existing:
                    need.append(d)
        self.progress = {"done": 0, "total": len(jobs)}
        failed: dict[str, str] = {}                            # frame name -> error

        def work(item):
            (model, run, fxx), domains = item
            try:
                for did, err in self._make_frames(model, run, fxx, gfs_run, domains).items():
                    failed[frame_name(model, run, fxx, DOMAINS[did])] = err
            except Exception as ex:  # one bad hour must not sink the loop
                for d in domains:
                    failed[frame_name(model, run, fxx, d)] = f"{type(ex).__name__}: {ex}"
            self.progress["done"] += 1

        with ThreadPoolExecutor(self.workers) as pool:
            list(pool.map(work, jobs.items()))

        floor_now = now.replace(minute=0, second=0, microsecond=0)
        manifests, keep = {}, {}
        for did, plan in plans.items():
            d = DOMAINS[did]
            names = [frame_name(m, r, f, d) for m, r, f, _ in plan]
            errors = [f"{n}: {failed[n]}" for n in names if n in failed]
            frames = [{"time": _iso(v), "model": m.upper(), "run": _iso(r), "fxx": f, "url": self.frame_url(n)}
                      for (m, r, f, v), n in zip(plan, names) if n not in failed]
            if len(frames) < max(1, int(0.8 * len(plan))):
                raise RuntimeError(f"only {len(frames)}/{len(plan)} {did} frames built; first errors: {errors[:2]}")
            now_index = max((i for i, fr in enumerate(frames) if fr["time"] <= _iso(floor_now)), default=0)
            manifests[did] = {"area": did, "bounds": [[d.bounds[0], d.bounds[1]], [d.bounds[2], d.bounds[3]]],
                              "projection": "image rows are evenly spaced in Web-Mercator Y; use L.imageOverlay(url, bounds)",
                              "image_size": [int(d.lons.size), int(d.lats.size)],
                              "generated_at": _iso(now), "runs": {"HRRR": _iso(hrrr_run), "GFS": _iso(gfs_run)},
                              "gfs_max_fxx": GFS_MAX_FXX, "plan": PLAN, "grid": d.tag, "min_dbz": MIN_DBZ,
                              "now_index": now_index, "frames": frames, "failed_frames": errors,
                              "legend": [{"dbz": z, "color": c} for z, c in LEGEND]}
            keep[did] = {n for n in names if n not in failed}
        # order matters for readers: every frame a manifest names is already stored, and only then is the old set removed
        for did, manifest in manifests.items():
            self.store.put(DOMAINS[did].manifest, json.dumps(manifest).encode(), "application/json", cache=MANIFEST_CACHE)
        self.store.delete(sorted(existing - set().union(*keep.values())))
        self._manifests = manifests
        return manifests[WEST.id]

    # -- background
    def start(self, force: bool = False) -> bool:
        with self._lock:
            if self._thread and self._thread.is_alive():
                return False
            self._thread = threading.Thread(target=self._run, args=(force,), daemon=True)
            self._thread.start()
            return True

    def run_once(self, force: bool = False) -> str:
        """One pass: rebuild when a newer HRRR/GFS run exists. -> "have" (up to date) | "built" | "error" (see self.error)."""
        self.state = "ready" if self._manifest else "loading"
        try:
            now = datetime.now(timezone.utc)
            if not force and all(d in self._manifests for d in DOMAINS):
                hrrr, gfs = latest_runs(now)
                runs = {"HRRR": _iso(hrrr), "GFS": _iso(gfs)}
                if all(m.get("runs") == runs and m.get("gfs_max_fxx") == GFS_MAX_FXX and m.get("plan") == PLAN
                       and m.get("grid") == DOMAINS[did].tag for did, m in self._manifests.items()):
                    return "have"                     # same runs, horizon and grid: nothing to do
            self.state = "ready" if self._manifest else "loading"
            self.build(now)
            self.state, self.error = "ready", None
            return "built"
        except Exception as ex:
            self.error = f"{type(ex).__name__}: {ex}"
            self.state = "ready" if self._manifest else "error"
            return "error"

    def _run(self, force: bool) -> None:
        self.run_once(force)

    def schedule(self, interval_s: float = 1800) -> None:
        def loop():
            while True:
                self.start()
                time.sleep(interval_s)
        threading.Thread(target=loop, daemon=True).start()

    def snapshot(self, area: str = WEST.id) -> dict:
        from .resorts import RESORTS
        if self.follow and time.time() - self._manifest_checked > MANIFEST_REFRESH_S:
            self._load_manifest()
        base = {"state": self.state, "error": self.error, "progress": self.progress,
                "resorts": [{"id": r["id"], "name": r["name"], "lat": r["lat"], "lon": r["lon"]} for r in RESORTS]}
        m = self._manifests.get(area) or {"frames": []}
        if getattr(self.store, "file_path", None) is not None and m.get("frames"):
            # the manifest was written by the ingest job with the bucket's URLs; this machine serves the frames itself (from its disk,
            # fetched from the bucket once), so a visitor's browser never costs the bucket a download
            m = {**m, "frames": [{**f, "url": f"{PREFIX}/frames/{f['url'].rsplit('/', 1)[-1]}"} for f in m["frames"]]}
        return {**m, **base}


# ---- FastAPI ------------------------------------------------------------------------------
def make_router(service: RadarService, refresh_guard=None, public: bool = False):
    """`refresh_guard`: an optional FastAPI dependency run before POST /refresh (it raises to refuse). `public`: the site is open to
    strangers, so the manifest says only that an error happened, never its text (it can name hosts and buckets)."""
    from fastapi import APIRouter, Depends, HTTPException
    from fastapi.responses import FileResponse, RedirectResponse

    router = APIRouter(prefix=PREFIX, tags=["radar"])

    @router.get("/manifest")
    def manifest(area: Literal["west", "east"] = "west"):
        out = service.snapshot(area)
        if public:
            if out.get("error"):
                out["error"] = "unavailable"
            if out.get("failed_frames"):
                out["failed_frames"] = ["unavailable"] * len(out["failed_frames"])
        return out

    @router.get("/frames/{name}")
    def frame(name: str):
        if not FRAME_RE.match(name):
            raise HTTPException(404, "no such frame")
        fetch = getattr(service.store, "file_path", None)
        if fetch is not None:                          # a bucket behind a disk cache: serve the file from this machine
            p = fetch(name)
            if p is None:
                raise HTTPException(404, "no such frame")
        elif not service.store.local:                  # frames live in a bucket: send the browser there
            return RedirectResponse(service.store.public_url(name), status_code=307)
        else:
            p = service.store.path(name)
            if not p.exists():
                raise HTTPException(404, "no such frame")
        # filename embeds model + run, so the content never changes
        return FileResponse(p, media_type="image/png", headers={"Cache-Control": "public, max-age=86400, immutable"})

    @router.post("/refresh", dependencies=[Depends(refresh_guard)] if refresh_guard else [])
    def refresh():
        return {"started": service.start(force=True)}

    return router


# ---- CLI ----------------------------------------------------------------------------------
def _main(argv: list[str]) -> None:
    cmd = argv[0] if argv else "build"
    svc = RadarService()
    if cmd == "build":
        t0 = time.time()
        m = svc.build()
        n = len(m["frames"])
        print(f"built {n} frames in {time.time() - t0:.0f}s  runs={m['runs']}  failed={len(m['failed_frames'])}")
        print(f"first {m['frames'][0]['time']} ({m['frames'][0]['model']})  last {m['frames'][-1]['time']} ({m['frames'][-1]['model']})")
    elif cmd == "serve":
        import uvicorn
        from fastapi import FastAPI
        from fastapi.responses import FileResponse
        app = FastAPI()
        app.include_router(make_router(svc))
        demo = Path(__file__).parent / "static" / "radar_demo.html"
        app.get("/")(lambda: FileResponse(demo))
        svc.schedule()
        uvicorn.run(app, host="127.0.0.1", port=int(argv[1]) if len(argv) > 1 else 8000)
    else:
        raise SystemExit("usage: python -m app.radar [build | serve [port]]")


if __name__ == "__main__":
    import sys
    _main(sys.argv[1:])
