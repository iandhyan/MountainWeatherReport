"""The mountain on a ticket of the daily post's cover (scripts/make_daily_post.py): a flat, cartoon block of the resort's own ground,
the footprint within 260 m of its runs and lifts with smoothed real elevation, a few solid tones, inked edges, little pines (made
up) and the runs that are open. Returns a transparent PNG. Reads only static/data/terrain (OpenStreetMap lines, USGS elevation)."""
import io
import json
import math
import random
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw
from scipy import ndimage

INK = (23, 33, 61)
TIERS = {"old": (23, 33, 61), "week": (242, 159, 5), "today": (18, 168, 79)}
TONES = np.array([(120, 152, 204), (163, 196, 234), (211, 231, 250), (255, 255, 255)])        # snow, shade to light
PINES = ((38, 128, 98), (27, 102, 82))
SS = 3


def heights(dem: Path, z: int = 13):
    """A sampler of a resort's elevation tiles: height(lon, lat) of arrays -> metres, bilinear, NaN where there is no tile."""
    tiles = {}

    def height(lon, lat):
        n = 2 ** z
        x = (lon + 180) / 360 * n * 256 - 0.5
        y = (1 - np.arcsinh(np.tan(np.radians(lat))) / math.pi) / 2 * n * 256 - 0.5
        x0, y0 = np.floor(x).astype(int), np.floor(y).astype(int)
        fx, fy = x - x0, y - y0

        def px(ix, iy):
            out = np.full(ix.shape, np.nan)
            tx, ty = ix // 256, iy // 256
            for key in set(zip(tx.ravel().tolist(), ty.ravel().tolist())):
                if key not in tiles:
                    f = dem / str(z) / str(key[0]) / f"{key[1]}.png"
                    a = np.asarray(Image.open(f).convert("RGB"), float) if f.exists() else None
                    tiles[key] = None if a is None else a[..., 0] * 256 + a[..., 1] + a[..., 2] / 256 - 32768
                if tiles[key] is not None:
                    m = (tx == key[0]) & (ty == key[1])
                    out[m] = tiles[key][iy[m] % 256, ix[m] % 256]
            return out

        return (px(x0, y0) * (1 - fx) * (1 - fy) + px(x0 + 1, y0) * fx * (1 - fy)
                + px(x0, y0 + 1) * (1 - fx) * fy + px(x0 + 1, y0 + 1) * fx * fy)

    return height


def render(repo: Path, rid: str, status: dict, today_ids: set, week_ids: set, bearing: float, w: int, h: int, side=(52, 36, 66)) -> bytes:
    geo = json.loads((repo / "static/data/terrain" / f"{rid}.geojson").read_text(encoding="utf-8"))["features"]
    lines = [(f["properties"], np.array(f["geometry"]["coordinates"], float)[:, :2]) for f in geo if f["geometry"]["type"] == "LineString"]
    every = np.vstack([p for _, p in lines])
    lon0, lat0 = every.mean(axis=0)
    mx, my = 111320 * math.cos(math.radians(lat0)), 110574
    height = heights(repo / "static/data/terrain/dem" / rid)

    if bearing:
        fx, fy = math.sin(math.radians(bearing)), math.cos(math.radians(bearing))
    else:
        xy = (every - [lon0, lat0]) * [mx, my]
        order = np.argsort(np.nan_to_num(height(every[:, 0], every[:, 1])))
        cut = max(len(order) // 10, 1)
        up = xy[order[-cut:]].mean(axis=0) - xy[order[:cut]].mean(axis=0)
        fx, fy = up / np.linalg.norm(up)
    rx, ry = fy, -fx
    to_uv = lambda p: np.column_stack([((p - [lon0, lat0]) * [mx, my]) @ [rx, ry], ((p - [lon0, lat0]) * [mx, my]) @ [fx, fy]])
    uv = [(props, to_uv(p)) for props, p in lines]
    allv = np.vstack([p for _, p in uv])
    lo, hi = allv.min(axis=0) - 420, allv.max(axis=0) + 420
    cell = max(hi - lo) / 240
    nu, nv = int((hi[0] - lo[0]) / cell) + 1, int((hi[1] - lo[1]) / cell) + 1
    U, V = np.meshgrid(lo[0] + np.arange(nu) * cell, lo[1] + np.arange(nv) * cell)
    Z = height(lon0 + (U * rx + V * fx) / mx, lat0 + (U * ry + V * fy) / my)

    near = Image.new("1", (nu, nv), 0)
    d = ImageDraw.Draw(near)
    for _, p in uv:
        d.line([tuple(q) for q in (p - lo) / cell], fill=1, width=1)
    mask = ndimage.distance_transform_edt(~np.array(near, bool)) * cell <= 260
    r = int(170 / cell) + 1
    yy, xx = np.mgrid[-r:r + 1, -r:r + 1]
    mask = ndimage.binary_closing(np.pad(mask, r), structure=(xx * xx + yy * yy) <= r * r)[r:-r, r:-r]
    mask = ndimage.binary_fill_holes(mask) & ~np.isnan(Z)
    mask = ndimage.gaussian_filter(mask.astype(float), 2.0) > 0.5            # a rounder outline
    Z = np.nan_to_num(Z, nan=float(np.nanmin(Z)))
    Z = ndimage.gaussian_filter(Z, 85 / cell)                                # big simple shapes, no gullies
    zlo, zhi = float(Z[mask].min()), float(Z[mask].max())
    base = zlo - 0.14 * (zhi - zlo)

    elev, exag = math.radians(36), 2.05
    sv, cz = math.sin(elev), math.cos(elev) * exag
    sx, sy, floor = U, -(V * sv + (Z - base) * cz), -(V * sv)
    xs, ys = sx[mask], np.concatenate([sy[mask], floor[mask]])
    W, H = w * SS, h * SS
    scale = min((W - 18 * SS) / (xs.max() - xs.min()), (H - 16 * SS) / (ys.max() - ys.min()))
    ox = (W - scale * (xs.max() - xs.min())) / 2 - scale * xs.min()
    oy = (H - scale * (ys.max() - ys.min())) / 2 - scale * ys.min() - 2 * SS
    X, Y, F = sx * scale + ox, sy * scale + oy, floor * scale + oy

    # four solid tones from a smoothed light: cel shading
    dv, du = np.gradient(Z, cell)
    nx_, ny_, nz_ = -du * 2.0, -dv * 2.0, np.ones_like(Z)
    light = (-0.66 * nx_ - 0.22 * ny_ + 0.72 * nz_) / np.sqrt(nx_ ** 2 + ny_ ** 2 + nz_ ** 2)
    light = ndimage.gaussian_filter(light, 1.6)
    tone = np.digitize(light, [0.28, 0.55, 0.8])
    colour = TONES[tone]

    img = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)
    depth = Image.new("I", (W, H), 0)                        # which row each pixel is: a jump is a ridge to ink
    ddraw = ImageDraw.Draw(depth)

    # pines below the tree line, away from the open runs
    opened = Image.new("1", (nu, nv), 0)
    od = ImageDraw.Draw(opened)
    for props, p in uv:
        if props["kind"] == "trail" and status.get(props["id"]) == "open":
            od.line([tuple(q) for q in (p - lo) / cell], fill=1, width=1)
    clear = ndimage.distance_transform_edt(~np.array(opened, bool)) * scale * cell / SS
    inside = ndimage.binary_erosion(mask, iterations=3)
    rng = random.Random(rid)
    step = max(int(11 * SS / (scale * cell)), 2)
    pines = [[] for _ in range(nv)]
    for j in range(2, nv - 2, step):
        for i in range(2, nu - 2, step):
            a, b = i + rng.randint(-step // 2, step // 2), j + rng.randint(-step // 2, step // 2)
            a, b = min(max(a, 0), nu - 1), min(max(b, 0), nv - 1)
            if inside[b, a] and Z[b, a] < zlo + (zhi - zlo) * (0.5 + rng.uniform(-0.12, 0.1)) and clear[b, a] > 6:
                pines[b].append((X[b, a], Y[b, a], rng.uniform(0.8, 1.25), rng.randrange(2)))

    bins = [[] for _ in range(nv)]
    order_of = {"old": 0, "week": 1, "today": 2}
    for props, p in uv:
        i = props["id"]
        if props["kind"] != "trail" or status.get(i) != "open":
            continue
        tier = "today" if i in today_ids else "week" if i in week_ids else "old"
        for a, s in zip(p[:-1], np.diff(p, axis=0)):
            n = max(int(np.hypot(*s) / cell) + 1, 1)
            pts = a + s * np.linspace(0, 1, n + 1)[:, None]
            g = (pts - lo) / cell
            zz = ndimage.map_coordinates(Z, [g[:, 1], g[:, 0]], order=1)
            px_, py_ = pts[:, 0] * scale + ox, -(pts[:, 1] * sv + (zz - base) * cz) * scale + oy
            for k in range(n):
                row = int(np.clip(min(g[k, 1], g[k + 1, 1]), 0, nv - 1))
                bins[row].append((order_of[tier], tier, (px_[k], py_[k]), (px_[k + 1], py_[k + 1])))

    def wall(j, i):
        poly = [(X[j, i], Y[j, i]), (X[j, i + 1], Y[j, i + 1]), (X[j, i + 1], F[j, i + 1]), (X[j, i], F[j, i])]
        draw.polygon(poly, fill=side + (255,), outline=side + (255,))
        ddraw.polygon(poly, fill=j + 1)

    def dot(p, rad, fill):
        draw.ellipse([p[0] - rad, p[1] - rad, p[0] + rad, p[1] + rad], fill=fill)

    for j in range(nv - 2, -1, -1):                          # far to near
        for i in range(nu - 1):
            if not (mask[j, i] and mask[j, i + 1] and mask[j + 1, i] and mask[j + 1, i + 1]):
                if mask[j + 1, i] and mask[j + 1, i + 1]:
                    wall(j + 1, i)
                continue
            quad = [(X[j + 1, i], Y[j + 1, i]), (X[j + 1, i + 1], Y[j + 1, i + 1]), (X[j, i + 1], Y[j, i + 1]), (X[j, i], Y[j, i])]
            fill = tuple(int(c) for c in colour[j, i]) + (255,)
            draw.polygon(quad, fill=fill, outline=fill)
            ddraw.polygon(quad, fill=j + 1)
            if j == 0 or not (mask[j - 1, i] and mask[j - 1, i + 1]):
                wall(j, i)
        for x, y, s, shade in pines[j]:
            tw, th = 4.2 * SS * s, 11 * SS * s
            tree = [(x, y - th), (x + tw, y), (x - tw, y)]
            draw.polygon(tree, fill=PINES[shade] + (255,))
            draw.line(tree + [tree[0]], fill=INK + (255,), width=SS - 1)
    # ink: ridges where the depth jumps, then a thick outline round the block and a hard shadow under it
    a = np.array(img)
    dep = np.array(depth)
    jump = np.zeros(dep.shape, bool)
    for axis in (0, 1):
        diff = np.abs(np.diff(dep, axis=axis)) > 7
        solid = (dep > 0) & (np.roll(dep, -1, axis) > 0)
        pad = [(0, 0), (0, 0)]
        pad[axis] = (0, 1)
        jump |= np.pad(diff, pad) & solid
    jump = ndimage.binary_dilation(jump, iterations=2) & (a[..., 3] > 0)
    a[jump] = INK + (255,)
    body = a[..., 3] > 0
    ring = ndimage.binary_dilation(body, iterations=int(2.6 * SS)) & ~body
    a[ring] = INK + (255,)
    block = Image.fromarray(a)
    # the runs last, whole and on top, but only where no nearer ground hides them
    draw = ImageDraw.Draw(block)
    segs = []
    for row, items in enumerate(bins):
        for rank_, tier, p0, p1 in items:
            mxp, myp = int((p0[0] + p1[0]) / 2), int((p0[1] + p1[1]) / 2)
            if 0 <= mxp < W and 0 <= myp < H and (dep[myp, mxp] == 0 or dep[myp, mxp] >= row - 5):
                segs.append((rank_, tier, p0, p1))
    segs.sort(key=lambda s: s[0])
    for _, _, p0, p1 in segs:                                  # a white casing first, so every run reads on any tone
        draw.line([p0, p1], fill=(255, 255, 255, 255), width=round(5.6 * SS))
        for p in (p0, p1):
            dot(p, 2.8 * SS, (255, 255, 255, 255))
    for _, tier, p0, p1 in segs:
        draw.line([p0, p1], fill=TIERS[tier] + (255,), width=round(2.8 * SS))
        for p in (p0, p1):
            dot(p, 1.4 * SS, TIERS[tier] + (255,))
    out = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    shadow = Image.new("RGBA", (W, H), INK + (0,))
    shadow.putalpha(block.getchannel("A").point(lambda v: 70 if v else 0))
    out.alpha_composite(shadow, (0, 7 * SS))
    out.alpha_composite(block)

    buf = io.BytesIO()
    out.resize((w, h), Image.LANCZOS).save(buf, "PNG")
    return buf.getvalue()
