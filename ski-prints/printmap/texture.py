"""The colour texture: shaded snow, runs, lifts and numbered plates on the top, and a strip below for the walls."""
from __future__ import annotations

import math
from dataclasses import dataclass

import numpy as np
from PIL import Image, ImageDraw

from . import CREDIT
from .frame import Frame
from .raster import centred_text
from .features import _font
from .style import INK_RGB, LAYER_ORDER, LAYER_RGB, PLAIN_RGB, SHADOW_RGB, SNOW_RGB


@dataclass(frozen=True)
class TextureLayout:
    """Rows of the texture image: the terrain on top, then a plain band for walls, then the band printed on the front wall."""
    top: int
    plain: int
    text: int

    @property
    def height(self) -> int:
        return self.top + self.plain + self.text

    @classmethod
    def for_tile(cls, top: int, size_mm: float, base_mm: float) -> "TextureLayout":
        return cls(top=top, plain=16, text=max(24, int(round(top * base_mm / size_mm))))

    def v_of_row(self, row: float) -> float:
        """OBJ v (0 = bottom of the image) of an image row."""
        return 1.0 - row / self.height

    def uv_top(self, x_frac, y_frac):
        """(u, v) on the terrain for a point x_frac east and y_frac north across the tile."""
        return x_frac, self.v_of_row((1.0 - np.asarray(y_frac)) * self.top)

    def uv_plain(self):
        return 0.5, self.v_of_row(self.top + self.plain / 2)

    def uv_text(self, x_frac, level: str):
        """On the front wall's lower band: level 'bottom' (z = 0) or 'top' (z = base thickness)."""
        row = self.height - 0.5 if level == "bottom" else self.top + self.plain + 0.5
        return x_frac, self.v_of_row(row)


def hillshade(heights: np.ndarray, cell_m: float, azimuth: float = 315.0, altitude: float = 42.0, vexag: float = 1.8) -> np.ndarray:
    """0..1 brightness of the terrain for a light from the north-west. heights[row 0 = north]."""
    gy, gx = np.gradient(heights * vexag, cell_m)
    slope = np.arctan(np.hypot(gx, gy))
    aspect = np.arctan2(-gx, gy)
    zen, az = math.radians(90 - altitude), math.radians(azimuth)
    s = math.cos(zen) * np.cos(slope) + math.sin(zen) * np.sin(slope) * np.cos(az - aspect)
    flat = math.cos(zen)
    return np.clip(0.88 + 1.1 * (s - flat), 0.05, 1.0)


def _lerp(a, b, t):
    a, b = np.asarray(a, float), np.asarray(b, float)
    return a + (b - a) * t[..., None]


def paint_terrain(heights: np.ndarray, frame: Frame, layers: dict[str, np.ndarray]) -> np.ndarray:
    """RGB float array (T, T, 3) of the top face. heights[j, i] has row 0 = south; layers share the output size T."""
    t = next(iter(layers.values())).shape[0]
    h = np.flipud(heights).astype(np.float32)                       # row 0 = north
    big = np.asarray(Image.fromarray(h, "F").resize((t, t), Image.BILINEAR))
    shade = hillshade(big, frame.side_m / t)
    rgb = _lerp(SHADOW_RGB, SNOW_RGB, shade)
    for name in LAYER_ORDER:
        a = layers[name][..., None]
        rgb = rgb * (1 - a) + np.asarray(LAYER_RGB[name], float) * a
    return rgb


def paint_band(layout: TextureLayout, title: str, scale: int, base_mm: float, size_mm: float) -> Image.Image:
    """The strip under the terrain: a plain band for walls, then the front wall's printed band."""
    t = layout.top
    img = Image.new("RGB", (t, layout.plain + layout.text), PLAIN_RGB)
    d = ImageDraw.Draw(img)
    y0 = layout.plain
    k = t / size_mm                                                   # pixels per mm
    title_font = _font(base_mm * 0.46, k)
    small = _font(base_mm * 0.24, k)
    d.text((2.5 * k, y0 + layout.text * 0.5), title.upper(), font=title_font, fill=INK_RGB, anchor="lm")
    right = f"1:{scale:,}   {CREDIT.split('.')[0]}"
    d.text((t - 2.5 * k, y0 + layout.text * 0.5), right, font=small, fill=INK_RGB, anchor="rm")
    return img


def build_texture(heights: np.ndarray, frame: Frame, layers: dict[str, np.ndarray], layout: TextureLayout,
                  title: str, base_mm: float) -> Image.Image:
    top = Image.fromarray(np.clip(paint_terrain(heights, frame, layers), 0, 255).astype(np.uint8), "RGB")
    band = paint_band(layout, title, frame.scale, base_mm, frame.size_mm)
    out = Image.new("RGB", (layout.top, layout.height), PLAIN_RGB)
    out.paste(top, (0, 0))
    out.paste(band, (0, layout.top))
    return out
