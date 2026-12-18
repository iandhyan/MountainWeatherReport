"""Runs and lifts of a resort (static OpenStreetMap extract in the repository), placed on the tile, plus numbered labels."""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np
from PIL import ImageFont

from . import TERRAIN_DIR
from .frame import Frame
from .style import DIFFICULTY_CLASS, EM_PER_CAP, PLATE_PAD_MM, TEXT_CAP_MM

LAYOUT_PPM = 40          # pixels per mm used only to measure text


@dataclass
class Feature:
    kind: str                    # "run" or "lift"
    name: str | None
    difficulty: str | None
    pts: np.ndarray              # (n, 2) millimetres from the tile's south-west corner
    closed: bool = False

    @property
    def cls(self) -> str:
        """Drawing class: green / blue / black / unknown for runs, lift for lifts."""
        if self.kind == "lift":
            return "lift"
        return DIFFICULTY_CLASS.get((self.difficulty or "").lower(), "unknown")

    @property
    def length(self) -> float:
        if len(self.pts) < 2:
            return 0.0
        return float(np.hypot(*np.diff(self.pts, axis=0).T).sum())


@dataclass
class Label:
    text: str
    name: str
    kind: str
    x: float
    y: float
    w: float
    h: float

    def rect(self, pad: float = 0.0):
        return (self.x - self.w / 2 - pad, self.y - self.h / 2 - pad, self.x + self.w / 2 + pad, self.y + self.h / 2 + pad)


def resort_ids(terrain_dir: Path = TERRAIN_DIR) -> list[str]:
    return sorted(p.stem for p in terrain_dir.glob("*.geojson"))


def load_lonlat(resort_id: str, terrain_dir: Path = TERRAIN_DIR):
    """[(kind, name, difficulty, closed, [(lon, lat)...])] straight from the geojson."""
    path = Path(terrain_dir) / f"{resort_id}.geojson"
    if not path.exists():
        raise FileNotFoundError(f"no trail geometry for {resort_id!r}: {path}")
    out = []
    for f in json.loads(path.read_text(encoding="utf-8"))["features"]:
        p, g = f.get("properties", {}), f.get("geometry", {})
        if g.get("type") == "LineString":
            coords, closed = g["coordinates"], False
        elif g.get("type") == "Polygon":
            coords, closed = g["coordinates"][0], True
        else:
            continue
        if len(coords) < 2:
            continue
        out.append(("lift" if p.get("kind") == "lift" else "run", p.get("name") or None, p.get("difficulty"), closed,
                    [(float(x), float(y)) for x, y in coords]))
    return out


def load_features(resort_id: str, frame: Frame, terrain_dir: Path = TERRAIN_DIR) -> list[Feature]:
    feats = []
    for kind, name, diff, closed, coords in load_lonlat(resort_id, terrain_dir):
        a = np.asarray(coords)
        x, y = frame.to_mm(a[:, 0], a[:, 1])
        feats.append(Feature(kind, name, diff, np.column_stack([x, y]), closed))
    return feats


def _font(cap_mm: float, ppm: float):
    return ImageFont.load_default(size=max(6, int(round(cap_mm * EM_PER_CAP * ppm))))


def text_size_mm(text: str, cap_mm: float = TEXT_CAP_MM) -> tuple[float, float]:
    """Width and height of the ink of `text`, in mm."""
    x0, y0, x1, y1 = _font(cap_mm, LAYOUT_PPM).getbbox(text, anchor="ls")
    return (x1 - x0) / LAYOUT_PPM, (y1 - y0) / LAYOUT_PPM


def point_along(pts: np.ndarray, frac: float) -> tuple[float, float]:
    """The point `frac` (0..1) of the way along a polyline, by length."""
    seg = np.hypot(*np.diff(pts, axis=0).T)
    total = seg.sum()
    if total <= 0:
        return float(pts[0][0]), float(pts[0][1])
    d = frac * total
    c = np.concatenate([[0.0], np.cumsum(seg)])
    k = int(np.clip(np.searchsorted(c, d, side="right") - 1, 0, len(seg) - 1))
    t = (d - c[k]) / seg[k] if seg[k] else 0.0
    p = pts[k] + (pts[k + 1] - pts[k]) * t
    return float(p[0]), float(p[1])


def place_labels(feats: list[Feature], size_mm: float, max_labels: int = 60, edge_mm: float = 2.0,
                 gap_mm: float = 0.6) -> list[Label]:
    """Give the longest named lifts and runs a numbered plate each, without overlaps.

    Lifts come first ("L1", "L2", ...), then runs (1, 2, ...). Several OSM pieces with one name share one number and the
    plate sits on its longest piece. Numbers follow alphabetical order of the names that got a plate."""
    groups: dict[tuple[str, str], list[Feature]] = {}
    for f in feats:
        if f.name and f.length > 0:
            groups.setdefault((f.kind, f.name.strip()), []).append(f)
    ranked = sorted(groups.items(), key=lambda kv: (kv[0][0] != "lift", -sum(f.length for f in kv[1]), kv[0][1]))
    placed: list[tuple[str, str, float, float]] = []
    rects: list[tuple[float, float, float, float]] = []
    for (kind, name), fs in ranked:
        if len(placed) >= max_labels:
            break
        piece = max(fs, key=lambda f: f.length)
        # a plate is as wide as a 3-character number for runs, 4 for lifts; the real text is measured below, this reserves room
        w, h = text_size_mm("L88" if kind == "lift" else "88")
        w, h = w + 2 * PLATE_PAD_MM, h + 2 * PLATE_PAD_MM
        for frac in (0.5, 0.3, 0.7, 0.15, 0.85):
            x, y = point_along(piece.pts, frac)
            r = (x - w / 2, y - h / 2, x + w / 2, y + h / 2)
            if r[0] < edge_mm or r[1] < edge_mm or r[2] > size_mm - edge_mm or r[3] > size_mm - edge_mm:
                continue
            if any(r[0] < q[2] + gap_mm and q[0] < r[2] + gap_mm and r[1] < q[3] + gap_mm and q[1] < r[3] + gap_mm for q in rects):
                continue
            rects.append(r)
            placed.append((kind, name, x, y))
            break
    labels: list[Label] = []
    for kind in ("lift", "run"):
        for k, (_, name, x, y) in enumerate(sorted((p for p in placed if p[0] == kind), key=lambda p: p[1].lower()), start=1):
            text = f"L{k}" if kind == "lift" else str(k)
            tw, th = text_size_mm(text)
            labels.append(Label(text, name, kind, x, y, tw + 2 * PLATE_PAD_MM, th + 2 * PLATE_PAD_MM))
    return labels
