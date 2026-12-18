"""Snow-geography field: a smooth blend between forecast points, faded out far from any of them.

Honest scope: this blends values between the forecast points (no terrain model). Each point's influence falls off as a Gaussian,
so a point's own value holds near it and neighbouring points mix smoothly between. Beyond RADIUS_KM from every point the cell is
left empty (alpha 0), and the last FEATHER_KM of that reach fades out.
"""
from __future__ import annotations

import numpy as np

# One blend grid per area, because California and New England are too far from the Rockies for one grid to cover them at this resolution.
# Each reaches RADIUS_KM past its outermost resorts (tests/test_regions.py checks it). Cells are about 3.7 km in every grid.
REGIONS = {
    "rockies": {"lat_min": 37.65, "lat_max": 45.85, "lon_min": -112.25, "lon_max": -104.75},
    "california": {"lat_min": 33.75, "lat_max": 39.75, "lon_min": -121.0, "lon_max": -116.25},
    "northeast": {"lat_min": 42.5, "lat_max": 45.45, "lon_min": -73.5, "lon_max": -69.75},
}
BOUNDS = REGIONS["rockies"]
GRID = {"rockies": (170, 246), "california": (113, 180), "northeast": (81, 89)}      # (nx, ny)
NX, NY = GRID["rockies"]
SIGMA_KM = 12.0
RADIUS_KM = 35.0
FEATHER_KM = 15.0


def idw_frames(coords: list[tuple[float, float]], values: np.ndarray, nx: int | None = None, ny: int | None = None,
               region: str = "rockies") -> dict:
    """The same blend as `idw_field`, for many time steps at once. coords: (lat, lon) per point; values: points x frames.
    Returns the grid description plus `alpha` (0-100, uint8) and `frames` (frames x cells, float, NaN where empty)."""
    b = REGIONS[region]
    nx, ny = nx or GRID[region][0], ny or GRID[region][1]
    lats = np.linspace(b["lat_max"], b["lat_min"], ny)
    lons = np.linspace(b["lon_min"], b["lon_max"], nx)
    glon, glat = np.meshgrid(lons, lats)
    km_lat, km_lon = 111.2, 111.32 * np.cos(np.deg2rad((b["lat_min"] + b["lat_max"]) / 2))
    d = np.stack([np.hypot((glat - la) * km_lat, (glon - lo) * 111.32 * np.cos(np.deg2rad((glat + la) / 2))).ravel() for la, lo in coords])     # points x cells
    w = np.exp(-0.5 * (d / SIGMA_KM) ** 2)
    wsum = w.sum(axis=0)
    alpha = np.clip((RADIUS_KM - d.min(axis=0)) / FEATHER_KM, 0.0, 1.0)
    with np.errstate(invalid="ignore", divide="ignore"):
        out = (values.T @ w) / wsum                                                                        # frames x cells
    out = np.where((alpha > 0) & (wsum > 0), out, np.nan)
    return {"nx": nx, "ny": ny, **b, "radius_km": RADIUS_KM, "feather_km": FEATHER_KM, "sigma_km": SIGMA_KM,
            "km_per_deg_lat": km_lat, "km_per_deg_lon": round(float(km_lon), 2),
            "alpha": np.round(alpha * 100).astype(np.uint8), "frames": out}


def idw_field(points: list[tuple[float, float, float]], nx: int | None = None, ny: int | None = None, region: str = "rockies") -> dict:
    """points: (lat, lon, value). Returns row-major grid, north row first.
    `alpha` is 1 inside the reach, easing to 0 over FEATHER_KM, and 0 beyond it (value None)."""
    b = REGIONS[region]
    nx, ny = nx or GRID[region][0], ny or GRID[region][1]
    lats = np.linspace(b["lat_max"], b["lat_min"], ny)
    lons = np.linspace(b["lon_min"], b["lon_max"], nx)
    glon, glat = np.meshgrid(lons, lats)
    km_lat = 111.2
    km_lon = 111.32 * np.cos(np.deg2rad((b["lat_min"] + b["lat_max"]) / 2))
    vals = np.zeros_like(glat)
    wsum = np.zeros_like(glat)
    dmin = np.full_like(glat, np.inf)
    for lat, lon, v in points:
        if v is None or np.isnan(v):
            continue
        d = np.hypot((glat - lat) * km_lat, (glon - lon) * 111.32 * np.cos(np.deg2rad((glat + lat) / 2)))
        dmin = np.minimum(dmin, d)
        w = np.exp(-0.5 * (d / SIGMA_KM) ** 2)
        vals += w * v
        wsum += w
    with np.errstate(invalid="ignore", divide="ignore"):
        vals = np.where(wsum > 0, vals / wsum, np.nan)
    alpha = np.clip((RADIUS_KM - dmin) / FEATHER_KM, 0.0, 1.0)
    vals = np.where(alpha > 0, vals, np.nan)
    return {
        "nx": nx, "ny": ny, **b, "radius_km": RADIUS_KM, "feather_km": FEATHER_KM, "sigma_km": SIGMA_KM,
        "values": [None if np.isnan(v) else round(float(v), 3) for v in vals.ravel()],
        "alpha": [round(float(a), 2) for a in alpha.ravel()],
        "dist_km": [None if not np.isfinite(d) else round(float(d), 1) for d in dmin.ravel()],
        "km_per_deg_lat": km_lat, "km_per_deg_lon": round(float(km_lon), 2),
    }
