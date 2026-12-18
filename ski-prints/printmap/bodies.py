"""Raised colour bodies for multicolour FDM: one solid per colour, standing on the terrain surface.

Each body is built from a square lattice (the same one the label/run masks were drawn on). Every occupied lattice cell becomes a
small column whose top follows the terrain plus the layer's raise and whose bottom sinks a little into the terrain, so a slicer
sees the colour body overlap the base slightly and never a gap. Cells that touch share vertices, so each body is a closed surface."""
from __future__ import annotations

import numpy as np


def surface_sampler(z_grid: np.ndarray, size_mm: float):
    """f(x_mm, y_mm) -> terrain surface height by bilinear interpolation of z_grid[j, i]."""
    n = z_grid.shape[0] - 1

    def f(x, y):
        u = np.clip(np.asarray(x, float) / size_mm * n, 0, n - 1e-9)
        v = np.clip(np.asarray(y, float) / size_mm * n, 0, n - 1e-9)
        i, j = np.floor(u).astype(int), np.floor(v).astype(int)
        fu, fv = u - i, v - j
        a = z_grid[j, i] * (1 - fu) + z_grid[j, i + 1] * fu
        b = z_grid[j + 1, i] * (1 - fu) + z_grid[j + 1, i + 1] * fu
        return a * (1 - fv) + b * fv

    return f


def close_diagonals(occ: np.ndarray) -> np.ndarray:
    """Fill one cell of every 2 x 2 block whose only occupied cells touch corner to corner.

    Two such cells would share one vertical edge between four walls (not a valid solid), so the join is made solid."""
    occ = occ.copy()
    for _ in range(8):
        a, b, c, d = occ[:-1, :-1], occ[:-1, 1:], occ[1:, :-1], occ[1:, 1:]
        fix_b = a & d & ~b & ~c
        fix_c = b & c & ~a & ~d
        if not (fix_b.any() or fix_c.any()):
            break
        occ[:-1, 1:] |= fix_b
        occ[:-1, :-1] |= fix_c
    return occ


def _quad(a, b, c, d):
    return np.concatenate([np.column_stack([a, b, c]), np.column_stack([a, c, d])])


def lattice_body(occ: np.ndarray, size_mm: float, z_at, raise_mm: float, sink_mm: float = 0.2):
    """Closed solid for the occupied cells of occ[j, i] (row 0 = south). Returns (vertices, faces) or None when empty."""
    if not occ.any():
        return None
    occ = close_diagonals(occ)
    m = occ.shape[0]
    cell = size_mm / m
    w = m + 1
    jj, ii = np.nonzero(occ)
    top = lambda j, i: j * w + i
    bot = lambda j, i: w * w + j * w + i
    faces = [
        _quad(top(jj, ii), top(jj, ii + 1), top(jj + 1, ii + 1), top(jj + 1, ii)),
        _quad(bot(jj, ii), bot(jj + 1, ii), bot(jj + 1, ii + 1), bot(jj, ii + 1)),
    ]
    q = np.pad(occ, 1)
    for need, ca, cb, (da, db) in (
        (occ & ~q[0:m, 1:m + 1], (0, 0), (0, 1), (0, 0)),           # south wall, runs west -> east
        (occ & ~q[1:m + 1, 2:m + 2], (0, 1), (1, 1), (0, 0)),       # east wall, south -> north
        (occ & ~q[2:m + 2, 1:m + 1], (1, 1), (1, 0), (0, 0)),       # north wall, east -> west
        (occ & ~q[1:m + 1, 0:m], (1, 0), (0, 0), (0, 0)),           # west wall, north -> south
    ):
        j, i = np.nonzero(need)
        if len(j) == 0:
            continue
        a = (j + ca[0], i + ca[1])
        b = (j + cb[0], i + cb[1])
        faces.append(_quad(bot(*a), bot(*b), top(*b), top(*a)))
    f = np.concatenate(faces)
    used, inv = np.unique(f, return_inverse=True)
    f = inv.reshape(f.shape)
    is_top = used < w * w
    idx = np.where(is_top, used, used - w * w)
    j, i = idx // w, idx % w
    x, y = i * cell, j * cell
    z = z_at(x, y) + np.where(is_top, raise_mm, -sink_mm)
    return np.column_stack([x, y, z]), f
