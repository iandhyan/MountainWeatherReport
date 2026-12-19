"""How the daily video's camera moves round each resort (scripts/make_daily_post.py): side to side in front of it, or all the way
round for a resort with a real part of its runs out of sight from the front. Decided from the run lines and the elevation alone,
so no resort needs settings of its own."""
import json
import math
from pathlib import Path

import numpy as np

import ticket_art

HIDDEN_SHARE = 0.07            # this much of the run length out of sight from the front: turn all the way round
SWING_DEG = 45                 # otherwise swing this far to each side of the front
ELEV_DEG = 28                  # how far the camera looks down: 90 less the share page's pitch (TSHARE_PITCH in terrain.js)
EXAG = 1.5                     # how much taller than real the page draws the ground (T3EXAG)
STEP_M, SPAN_M = 40, 60        # a point every so many metres of run; the slope is read this far each way
RAY_M = range(50, 5000, 30)    # how far toward the camera ground is looked for, and how often
CLEAR_M = 6                    # ground must stand this far above the line of sight to block it


def plan(geo: list[dict], height, published: int = 0) -> tuple[int, int | None, float]:
    """(front bearing, swing each side in degrees or None for a full turn, share of run length hidden from the front).

    `geo` is the resort's map features, `height(lon, lat)` its ground in metres. The front is the angle of the resort's published
    map (`published`; 0 = none), else looking the way the runs climb. A run is hidden where the ground stands between it and that
    camera; a slope that only faces away is still seen when it is gentler than the camera looks down."""
    lines = [np.array(f["geometry"]["coordinates"], float)[:, :2] for f in geo
             if f["geometry"]["type"] == "LineString" and f["properties"]["kind"] == "trail"]
    if not lines:
        return published, SWING_DEG, 0.0
    lon0, lat0 = np.vstack(lines).mean(axis=0)
    mx, my = 111320 * math.cos(math.radians(lat0)), 110574
    pts = []
    for line in lines:
        xy = (line - [lon0, lat0]) * [mx, my]
        for a, b in zip(xy[:-1], xy[1:]):
            n = max(1, int(np.hypot(*(b - a)) / STEP_M))
            pts.append(a + (b - a) * ((np.arange(n) + 0.5) / n)[:, None])
    pts = np.vstack(pts)

    def at(dx, dy):
        return height(lon0 + (pts[:, 0] + dx) / mx, lat0 + (pts[:, 1] + dy) / my)

    slope = np.nan_to_num(np.stack([at(SPAN_M, 0) - at(-SPAN_M, 0), at(0, SPAN_M) - at(0, -SPAN_M)], 1) / (2 * SPAN_M))   # uphill
    up = (slope / np.maximum(np.linalg.norm(slope, axis=1), 1e-9)[:, None]).mean(axis=0)
    front = int(published) or int(round(math.degrees(math.atan2(up[0], up[1])) / 5) * 5) % 360

    back = math.radians(front + 180)                                        # from a run toward the camera
    ground, rise = at(0, 0), math.tan(math.radians(ELEV_DEG)) / EXAG
    hidden = np.zeros(len(pts), bool)
    for t in RAY_M:
        hidden |= at(t * math.sin(back), t * math.cos(back)) > ground + t * rise + CLEAR_M      # no tile (NaN) blocks nothing
    share = float(hidden.mean())
    return front, None if share >= HIDDEN_SHARE else SWING_DEG, share


def plan_resort(repo: Path, rid: str, published: int = 0) -> tuple[int, int | None, float]:
    geo = json.loads((repo / "static/data/terrain" / f"{rid}.geojson").read_text(encoding="utf-8"))["features"]
    return plan(geo, ticket_art.heights(repo / "static/data/terrain/dem" / rid), published)
