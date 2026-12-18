"""The solid tile: terrain on top, four walls, a flat underside. One watertight surface with texture coordinates."""
from __future__ import annotations

from dataclasses import dataclass

import numpy as np

from .frame import Frame
from .texture import TextureLayout


@dataclass
class Mesh:
    v: np.ndarray        # (n, 3) float64, millimetres
    uv: np.ndarray       # (n, 2)
    f: np.ndarray        # (m, 3) int, counter-clockwise seen from outside
    z_grid: np.ndarray   # (n+1, n+1) terrain surface height [j, i] in mm (the top face before any wall is added)
    size_mm: float


def vertical_scale(frame: Frame, exaggeration: float) -> float:
    """Millimetres of model height per metre of terrain."""
    return frame.size_mm / frame.side_m * exaggeration


def surface_z(heights: np.ndarray, frame: Frame, exaggeration: float, base_mm: float, floor_mm: float) -> np.ndarray:
    return base_mm + floor_mm + (heights - heights.min()) * vertical_scale(frame, exaggeration)


def build_mesh(heights: np.ndarray, frame: Frame, layout: TextureLayout, exaggeration: float = 1.6,
               base_mm: float = 6.0, floor_mm: float = 1.0) -> Mesh:
    n = heights.shape[0] - 1
    size = frame.size_mm
    z = surface_z(heights, frame, exaggeration, base_mm, floor_mm)
    xs = np.linspace(0.0, size, n + 1)
    X, Y = np.meshgrid(xs, xs)
    verts = [np.column_stack([X.ravel(), Y.ravel(), z.ravel()])]
    u, v = layout.uv_top(X.ravel() / size, Y.ravel() / size)
    uvs = [np.column_stack([u, v])]
    faces = []
    idx = lambda j, i: j * (n + 1) + i
    J, I = np.meshgrid(np.arange(n), np.arange(n), indexing="ij")
    a, b, c, d = idx(J, I).ravel(), idx(J, I + 1).ravel(), idx(J + 1, I + 1).ravel(), idx(J + 1, I).ravel()
    faces += [np.column_stack([a, b, c]), np.column_stack([a, c, d])]
    count = verts[0].shape[0]

    t = np.arange(n + 1)
    # perimeter, counter-clockwise from the south-west corner: south, east, north, west edges as (j, i) index pairs
    edges = [(np.zeros_like(t), t), (t, np.full_like(t, n)), (np.full_like(t, n), n - t), (n - t, np.zeros_like(t))]
    for e, (jj, ii) in enumerate(edges):
        x, y, zt = X[jj, ii], Y[jj, ii], z[jj, ii]
        xf = x / size
        if e == 0:                              # the front wall carries the printed band
            u0, v0 = layout.uv_text(xf, "bottom")
            u1, v1 = layout.uv_text(xf, "top")
            v0, v1 = np.full_like(xf, v0), np.full_like(xf, v1)
        else:
            pu, pv = layout.uv_plain()
            u0 = u1 = np.full_like(xf, pu)
            v0 = v1 = np.full_like(xf, pv)
        pu, pv = layout.uv_plain()
        zero, base = np.zeros_like(x), np.full_like(x, base_mm)
        blocks = [
            (np.column_stack([x, y, zero]), np.column_stack([u0, v0])),             # lower band, bottom
            (np.column_stack([x, y, base]), np.column_stack([u1, v1])),             # lower band, top
            (np.column_stack([x, y, base]), np.column_stack([np.full_like(xf, pu), np.full_like(xf, pv)])),   # upper band, bottom
            (np.column_stack([x, y, zt]), np.column_stack([np.full_like(xf, pu), np.full_like(xf, pv)])),     # upper band, top
        ]
        ids = []
        for bv, buv in blocks:
            verts.append(bv)
            uvs.append(buv)
            ids.append(count + np.arange(n + 1))
            count += n + 1
        b0, m1, m2, tp = ids
        s, s1 = slice(0, n), slice(1, n + 1)
        for lo, hi in ((b0, m1), (m2, tp)):
            faces += [np.column_stack([lo[s], lo[s1], hi[s1]]), np.column_stack([lo[s], hi[s1], hi[s]])]
    # underside: a fan from the centre, with the same corner vertices as the walls so the surface is closed
    rv = np.concatenate([verts[1 + 4 * e][:n] for e in range(4)])        # bottom points of each edge, without repeating the corner
    centre = np.array([[size / 2, size / 2, 0.0]])
    pu, pv = layout.uv_plain()
    verts.append(rv)
    uvs.append(np.full((rv.shape[0], 2), (pu, pv)))
    verts.append(centre)
    uvs.append(np.array([[pu, pv]]))
    bottom0 = count
    cid = bottom0 + rv.shape[0]
    k = np.arange(rv.shape[0])
    faces.append(np.column_stack([np.full_like(k, cid), bottom0 + (k + 1) % rv.shape[0], bottom0 + k]))
    return Mesh(np.vstack(verts), np.vstack(uvs), np.vstack(faces).astype(np.int64), z, size)


def weld(v: np.ndarray, f: np.ndarray, tol: float = 1e-4) -> tuple[np.ndarray, np.ndarray]:
    """Merge vertices at the same position (the texture seams) and drop faces that collapse. Positions only."""
    key = np.round(v / tol).astype(np.int64)
    _, first, inv = np.unique(key, axis=0, return_index=True, return_inverse=True)
    inv = np.asarray(inv).reshape(-1)
    nf = inv[f]
    keep = (nf[:, 0] != nf[:, 1]) & (nf[:, 1] != nf[:, 2]) & (nf[:, 0] != nf[:, 2])
    return v[first], nf[keep]


def is_watertight(f: np.ndarray) -> bool:
    """Every directed edge appears once and its reverse appears once: closed and consistently wound."""
    fwd = np.concatenate([f[:, [0, 1]], f[:, [1, 2]], f[:, [2, 0]]])
    k = int(f.max()) + 1
    a = np.sort(fwd[:, 0] * k + fwd[:, 1])
    b = np.sort(fwd[:, 1] * k + fwd[:, 0])
    return bool(np.array_equal(a, b) and np.all(np.diff(a) > 0))


def volume(v: np.ndarray, f: np.ndarray) -> float:
    """Enclosed volume in mm^3 (positive when the faces point outward)."""
    p0, p1, p2 = v[f[:, 0]], v[f[:, 1]], v[f[:, 2]]
    return float(np.einsum("ij,ij->i", p0, np.cross(p1, p2)).sum() / 6.0)
