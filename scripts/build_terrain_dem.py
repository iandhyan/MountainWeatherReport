"""Build static elevation tiles for the Terrain page's 3D view.

One-time (re-run now and then) script, never run by the app or the data job:

    python scripts/build_terrain_dem.py                # every resort with a settings file
    python scripts/build_terrain_dem.py winter-park    # one resort

Source: Terrain Tiles on AWS Open Data (Terrarium-encoded PNG; in the US the heights come from USGS 3DEP/NED). They are
fetched here, at build time only: a visitor's browser reads our own copy under /static, never the bucket.

Writes static/data/terrain/dem/<resort-id>/{z}/{x}/{y}.png and meta.json. Fine tiles cover the ski area, coarse ones reach out
to the horizon a tilted view can see (RINGS). Heights are rounded to a quarter metre before re-saving, which roughly halves the
PNGs and cannot be seen at the page's 1.5x exaggeration.
"""
from __future__ import annotations

import io
import json
import math
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "static" / "data" / "terrain" / "dem"
SOURCE = "https://s3.amazonaws.com/elevation-tiles-prod/terrarium/{z}/{x}/{y}.png"
CREDIT = "Terrain Tiles on AWS Open Data (USGS 3DEP and others)"

# zoom -> km of margin around the resort's bbox. z14 is ~7 m a pixel at these latitudes, z9 ~230 m.
RINGS = {14: 0.5, 13: 2, 12: 6, 11: 15, 10: 30, 9: 60}
BUDGET_MB = 8.0          # per resort; over it, z14 is dropped (z13 is ~15 m a pixel and the hillshade drape carries the detail)
STEP = 0.25              # metres: heights are rounded to this


def _x(lon: float, z: int) -> float:
    return (lon + 180.0) / 360.0 * 2 ** z


def _y(lat: float, z: int) -> float:
    r = math.radians(lat)
    return (1.0 - math.log(math.tan(r) + 1.0 / math.cos(r)) / math.pi) / 2.0 * 2 ** z


def widen(bbox, margin_km: float):
    """(south, west, north, east) grown by margin_km on every side."""
    s, w, n, e = bbox
    dlat = margin_km / 111.32
    dlon = margin_km / (111.32 * math.cos(math.radians((s + n) / 2)))
    return (s - dlat, w - dlon, n + dlat, e + dlon)


def tile_range(bbox, z: int, margin_km: float = 0.0):
    """Inclusive tile ranges (x0, x1, y0, y1) at zoom z covering bbox plus margin."""
    s, w, n, e = widen(bbox, margin_km)
    return int(_x(w, z)), int(_x(e, z)), int(_y(n, z)), int(_y(s, z))


def tile_of(lat: float, lon: float, z: int):
    return int(_x(lon, z)), int(_y(lat, z))


def heights(rgb):
    """Terrarium RGB (H x W x 3 uint8) -> metres."""
    import numpy as np
    a = rgb.astype(np.float64)
    return a[..., 0] * 256.0 + a[..., 1] + a[..., 2] / 256.0 - 32768.0


def quantize(rgb):
    """Round a Terrarium tile's heights to STEP metres and encode them again (blue becomes a multiple of 64)."""
    import numpy as np
    v = np.round(heights(rgb) / STEP) * STEP + 32768.0
    v = np.clip(v, 0.0, 65535.75)
    whole = np.floor(v)
    out = np.empty(rgb.shape[:2] + (3,), dtype=np.uint8)
    out[..., 0] = (whole // 256).astype(np.uint8)
    out[..., 1] = (whole % 256).astype(np.uint8)
    out[..., 2] = np.round((v - whole) * 256.0).astype(np.uint8)
    return out


def _fetch(session, z: int, x: int, y: int) -> bytes:
    for attempt in range(5):
        r = session.get(SOURCE.format(z=z, x=x, y=y), timeout=60)
        if r.status_code == 200:
            return r.content
        if r.status_code in (429, 500, 502, 503, 504):
            time.sleep(2 + 3 * attempt)
            continue
        r.raise_for_status()
    raise RuntimeError(f"tile {z}/{x}/{y}: gave up after retries")


def build(rid: str, session) -> dict:
    import numpy as np
    from PIL import Image
    from app import terrain

    bbox = tuple(terrain.load_config(rid)["bbox"])
    dest = OUT / rid
    sizes: dict[int, int] = {}
    count: dict[int, int] = {}
    for z, km in sorted(RINGS.items()):
        x0, x1, y0, y1 = tile_range(bbox, z, km)
        for x in range(x0, x1 + 1):
            for y in range(y0, y1 + 1):
                path = dest / str(z) / str(x) / f"{y}.png"
                if not path.exists():
                    rgb = np.asarray(Image.open(io.BytesIO(_fetch(session, z, x, y))).convert("RGB"))
                    path.parent.mkdir(parents=True, exist_ok=True)
                    buf = io.BytesIO()
                    Image.fromarray(quantize(rgb), "RGB").save(buf, "PNG", optimize=True)
                    path.write_bytes(buf.getvalue())
                    time.sleep(0.05)
                sizes[z] = sizes.get(z, 0) + path.stat().st_size
                count[z] = count.get(z, 0) + 1
    maxzoom = max(RINGS)
    if sum(sizes.values()) / 1e6 > BUDGET_MB:
        for p in (dest / str(maxzoom)).rglob("*.png"):
            p.unlink()
        for d in sorted((dest / str(maxzoom)).glob("*"), reverse=True):
            d.rmdir()
        (dest / str(maxzoom)).rmdir()
        sizes.pop(maxzoom)
        count.pop(maxzoom)
        maxzoom -= 1
    s, w, n, e = widen(bbox, RINGS[min(RINGS)])
    meta = {"minzoom": min(RINGS), "maxzoom": maxzoom, "bounds": [round(w, 4), round(s, 4), round(e, 4), round(n, 4)],
            "encoding": "terrarium", "credit": CREDIT, "tiles": sum(count.values())}
    (dest / "meta.json").write_text(json.dumps(meta, indent=1) + "\n", encoding="utf-8")
    mb = sum(sizes.values()) / 1e6
    print(f"{rid}: {meta['tiles']} tiles, {mb:.1f} MB, z{meta['minzoom']}-{maxzoom}  "
          + "  ".join(f"z{z}:{count[z]}/{sizes[z] / 1e6:.1f}MB" for z in sorted(count)))
    return meta


def main(argv: list[str]) -> None:
    import requests
    sys.path.insert(0, str(ROOT))
    from app import terrain

    ids = argv or list(terrain.RESORT_IDS)
    unknown = [i for i in ids if i not in terrain.RESORT_IDS]
    if unknown:
        raise SystemExit(f"no settings file for: {', '.join(unknown)}")
    session = requests.Session()
    session.headers["User-Agent"] = "rockies-snow-terrain-build (open-source; one-time elevation extract)"
    for rid in ids:
        build(rid, session)


if __name__ == "__main__":
    main(sys.argv[1:])
