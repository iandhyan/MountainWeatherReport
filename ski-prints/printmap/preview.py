"""Software-rendered pictures of the tile (no GPU, no viewer needed): for checking the result and for listing photos."""
from __future__ import annotations

import math

import numpy as np
from PIL import Image, ImageDraw

from .mesh import surface_z
from .style import PLAIN_RGB


def render_iso(texture: Image.Image, top_rows: int, z_grid: np.ndarray, size_mm: float, base_mm: float,
               azimuth: float = 28.0, elevation: float = 38.0, width: int = 1500, grid: int = 320) -> Image.Image:
    """A view of the tile from the south (azimuth turns it), terrain and the two walls facing the viewer.

    The terrain is drawn as shaded quads, back to front, coloured from the texture's top rows."""
    top = texture.crop((0, 0, texture.width, top_rows)).convert("RGB")
    n = z_grid.shape[0] - 1
    g = min(grid, n * 2)
    zi = np.asarray(Image.fromarray(z_grid.astype(np.float32), "F").resize((g + 1, g + 1), Image.BILINEAR)).astype(np.float64)
    col = np.asarray(top.resize((g, g), Image.LANCZOS), dtype=np.float64)       # row 0 = north
    xs = np.linspace(0, size_mm, g + 1)
    X, Y = np.meshgrid(xs, xs)
    th, el = math.radians(azimuth), math.radians(elevation)
    cx = cy = size_mm / 2

    def project(x, y, z):
        dx, dy = x - cx, y - cy
        sx = dx * math.cos(th) + dy * math.sin(th)
        depth = -dx * math.sin(th) + dy * math.cos(th)
        sy = depth * math.sin(el) + z * math.cos(el)
        return sx, sy, depth

    SX, SY, D = project(X, Y, zi)
    wall = [project(np.array([0, size_mm]), np.array([0.0, 0.0]), np.zeros(2))]
    xmin, xmax = SX.min() - size_mm * 0.15, SX.max() + size_mm * 0.15
    ymin = min(SY.min(), project(0, 0, 0)[1], project(size_mm, 0, 0)[1], project(0, size_mm, 0)[1], project(size_mm, size_mm, 0)[1]) - 4
    ymax = SY.max() + 4
    k = width / (xmax - xmin)
    h = int((ymax - ymin) * k) + 1
    img = Image.new("RGB", (width, h), (250, 250, 252))
    dr = ImageDraw.Draw(img)
    px = lambda sx, sy: ((sx - xmin) * k, (ymax - sy) * k)

    # light from the north-west, for shading
    gy, gx = np.gradient(zi, size_mm / g)
    lx, ly, lz = -0.55, 0.55, 0.63
    nrm = np.sqrt(gx ** 2 + gy ** 2 + 1)
    shade = np.clip((-gx * lx - gy * ly + lz) / nrm, 0, 1.2)
    shade = np.clip(1.0 + 0.45 * (shade - 0.63), 0.8, 1.08)   # the texture already carries a hillshade: only a light touch here

    def wall_poly(x0, y0, x1, y1, colour):
        pts = [project(x0, y0, 0), project(x1, y1, 0)]
        tops = [project(x0, y0, base_mm), project(x1, y1, base_mm)]
        dr.polygon([px(*p[:2]) for p in (pts[0], pts[1], tops[1], tops[0])], fill=colour)

    def cross_section(edge):
        """Terrain's cut face along one side, in the plain wall colour."""
        if edge == "south":
            ii, jj, xe, ye = np.arange(g + 1), np.zeros(g + 1, int), xs, np.zeros(g + 1)
        elif edge == "east":
            ii, jj, xe, ye = np.full(g + 1, g), np.arange(g + 1), np.full(g + 1, size_mm), xs
        elif edge == "west":
            ii, jj, xe, ye = np.zeros(g + 1, int), np.arange(g + 1), np.zeros(g + 1), xs
        else:
            ii, jj, xe, ye = np.arange(g + 1), np.full(g + 1, g), xs, np.full(g + 1, size_mm)
        ze = zi[jj, ii]
        poly = [px(*project(xe[0], ye[0], 0)[:2])]
        poly += [px(*project(xe[t], ye[t], ze[t])[:2]) for t in range(g + 1)]
        poly += [px(*project(xe[-1], ye[-1], 0)[:2])]
        dr.polygon(poly, fill=tuple(int(c * 0.9) for c in PLAIN_RGB))

    sa = math.sin(th)
    ca = math.cos(th)
    # walls that face the viewer: a wall faces the viewer when its outward normal has a negative depth component
    for edge, normal in (("south", (0, -1)), ("east", (1, 0)), ("north", (0, 1)), ("west", (-1, 0))):
        if -normal[0] * sa + normal[1] * ca < 0:
            cross_section(edge)
    order = np.argsort(-(D[:-1, :-1] + D[1:, 1:] + D[:-1, 1:] + D[1:, :-1]).ravel(), kind="stable")
    for flat in order:
        j, i = divmod(int(flat), g)
        s = float(shade[j, i])
        c = col[g - 1 - j, i] * s
        poly = [px(SX[j, i], SY[j, i]), px(SX[j, i + 1], SY[j, i + 1]), px(SX[j + 1, i + 1], SY[j + 1, i + 1]), px(SX[j + 1, i], SY[j + 1, i])]
        dr.polygon(poly, fill=tuple(int(v) for v in np.clip(c, 0, 255)))
    return img
