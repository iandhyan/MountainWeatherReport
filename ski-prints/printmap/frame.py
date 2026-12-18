"""The square patch of the world that becomes the tile, and the map between degrees and millimetres on the tile."""
from __future__ import annotations

import math
from dataclasses import dataclass

import numpy as np


def metres_per_degree(lat: float) -> tuple[float, float]:
    """(metres per degree of longitude, metres per degree of latitude) at this latitude (WGS84 series)."""
    p = math.radians(lat)
    lon = 111412.84 * math.cos(p) - 93.5 * math.cos(3 * p) + 0.118 * math.cos(5 * p)
    la = 111132.92 - 559.82 * math.cos(2 * p) + 1.175 * math.cos(4 * p) - 0.0023 * math.cos(6 * p)
    return lon, la


@dataclass(frozen=True)
class Frame:
    lat0: float          # centre
    lon0: float
    side_m: float        # ground length of one side
    size_mm: float = 152.0

    @property
    def m_per_mm(self) -> float:
        return self.side_m / self.size_mm

    @property
    def scale(self) -> int:
        """Map scale denominator (1:scale)."""
        return int(round(self.m_per_mm * 1000))

    def to_mm(self, lon, lat):
        """Degrees -> (x, y) millimetres from the tile's south-west corner (x east, y north). Accepts arrays."""
        kx, ky = metres_per_degree(self.lat0)
        x = ((np.asarray(lon, dtype=float) - self.lon0) * kx + self.side_m / 2) / self.m_per_mm
        y = ((np.asarray(lat, dtype=float) - self.lat0) * ky + self.side_m / 2) / self.m_per_mm
        return x, y

    def to_lonlat(self, x_mm, y_mm):
        kx, ky = metres_per_degree(self.lat0)
        lon = self.lon0 + (np.asarray(x_mm, dtype=float) * self.m_per_mm - self.side_m / 2) / kx
        lat = self.lat0 + (np.asarray(y_mm, dtype=float) * self.m_per_mm - self.side_m / 2) / ky
        return lon, lat

    def bbox_lonlat(self) -> tuple[float, float, float, float]:
        """(lon_min, lat_min, lon_max, lat_max)"""
        lo, la = self.to_lonlat(np.array([0.0, self.size_mm]), np.array([0.0, self.size_mm]))
        return float(lo[0]), float(la[0]), float(lo[1]), float(la[1])


def fit_frame(lonlat, size_mm: float = 152.0, margin: float = 0.06) -> Frame:
    """The smallest square (plus a margin on each side) that holds every (lon, lat) point."""
    pts = np.asarray(lonlat, dtype=float).reshape(-1, 2)
    lon_min, lat_min = pts.min(axis=0)
    lon_max, lat_max = pts.max(axis=0)
    lat0 = (lat_min + lat_max) / 2
    lon0 = (lon_min + lon_max) / 2
    kx, ky = metres_per_degree(lat0)
    side = max((lon_max - lon_min) * kx, (lat_max - lat_min) * ky) * (1 + 2 * margin)
    return Frame(lat0=float(lat0), lon0=float(lon0), side_m=float(side), size_mm=float(size_mm))
