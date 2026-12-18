"""Read the repository's stored elevation tiles (Terrarium PNGs) into a height grid for the tile."""
from __future__ import annotations

import json
import math
from pathlib import Path

import numpy as np
from PIL import Image

from . import DEM_DIR
from .frame import Frame


class DemCoverageError(RuntimeError):
    """The stored tiles do not reach over the requested area."""


def _tx(lon, z: int):
    return (np.asarray(lon, dtype=float) + 180.0) / 360.0 * 2 ** z


def _ty(lat, z: int):
    r = np.radians(np.asarray(lat, dtype=float))
    return (1.0 - np.log(np.tan(r) + 1.0 / np.cos(r)) / math.pi) / 2.0 * 2 ** z


def decode_terrarium(rgb: np.ndarray) -> np.ndarray:
    """Terrarium RGB (H x W x 3 uint8) -> metres."""
    a = rgb.astype(np.float64)
    return a[..., 0] * 256.0 + a[..., 1] + a[..., 2] / 256.0 - 32768.0


def _mosaic(dem_dir: Path, lon_min, lat_min, lon_max, lat_max):
    """Stitch the tiles that cover the box at the finest zoom that is complete. Returns (array, zoom, x_px0, y_px0)."""
    meta = json.loads((dem_dir / "meta.json").read_text(encoding="utf-8"))
    for z in range(int(meta["maxzoom"]), int(meta["minzoom"]) - 1, -1):
        px0 = int(math.floor(_tx(lon_min, z) * 256)) - 2
        px1 = int(math.floor(_tx(lon_max, z) * 256)) + 2
        py0 = int(math.floor(_ty(lat_max, z) * 256)) - 2
        py1 = int(math.floor(_ty(lat_min, z) * 256)) + 2
        tx0, tx1, ty0, ty1 = px0 // 256, px1 // 256, py0 // 256, py1 // 256
        paths = {(x, y): dem_dir / str(z) / str(x) / f"{y}.png" for x in range(tx0, tx1 + 1) for y in range(ty0, ty1 + 1)}
        if not all(p.exists() for p in paths.values()):
            continue
        out = np.zeros(((ty1 - ty0 + 1) * 256, (tx1 - tx0 + 1) * 256), dtype=np.float32)
        for (x, y), p in paths.items():
            rgb = np.asarray(Image.open(p).convert("RGB"))
            out[(y - ty0) * 256:(y - ty0 + 1) * 256, (x - tx0) * 256:(x - tx0 + 1) * 256] = decode_terrarium(rgb)
        return out, z, tx0 * 256, ty0 * 256
    raise DemCoverageError(f"no complete set of stored tiles under {dem_dir} covers {lon_min:.4f},{lat_min:.4f} to {lon_max:.4f},{lat_max:.4f}")


def _bilinear(arr: np.ndarray, u: np.ndarray, v: np.ndarray) -> np.ndarray:
    """Sample arr at fractional (column u, row v)."""
    u0 = np.clip(np.floor(u).astype(int), 0, arr.shape[1] - 2)
    v0 = np.clip(np.floor(v).astype(int), 0, arr.shape[0] - 2)
    fu = np.clip(u - u0, 0.0, 1.0)
    fv = np.clip(v - v0, 0.0, 1.0)
    top = arr[v0, u0] * (1 - fu) + arr[v0, u0 + 1] * fu
    bot = arr[v0 + 1, u0] * (1 - fu) + arr[v0 + 1, u0 + 1] * fu
    return top * (1 - fv) + bot * fv


def sample_heights(resort_id: str, frame: Frame, n: int, dem_dir: Path | None = None) -> tuple[np.ndarray, int]:
    """Heights in metres on an (n+1) x (n+1) grid over the tile: result[j, i] with i east and j north (row 0 = south edge).

    Returns (grid, zoom used)."""
    dem_dir = Path(dem_dir) if dem_dir else DEM_DIR / resort_id
    lon_min, lat_min, lon_max, lat_max = frame.bbox_lonlat()
    mosaic, z, x0, y0 = _mosaic(dem_dir, lon_min, lat_min, lon_max, lat_max)
    xs = np.linspace(0.0, frame.size_mm, n + 1)
    lon, lat = frame.to_lonlat(*np.meshgrid(xs, xs))
    u = _tx(lon, z) * 256 - x0 - 0.5
    v = _ty(lat, z) * 256 - y0 - 0.5
    return _bilinear(mosaic, u, v).astype(np.float64), z
