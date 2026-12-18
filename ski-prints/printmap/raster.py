"""Draw the runs, lifts and label plates into one coverage image per layer.

The same drawing feeds two things at two sizes: the colour texture (about 13 px per mm, anti-aliased) and the lattice that
makes the raised 3MF bodies (about 3 px per mm). Row 0 of every image is the tile's north edge."""
from __future__ import annotations

import numpy as np
from PIL import Image, ImageDraw, ImageFont

from .features import Feature, Label, _font
from .style import EM_PER_CAP, LAYER_ORDER, LIFT_DASH_MM, LIFT_WIDTH_MM, RUN_WIDTH_MM, TEXT_CAP_MM


def dashes(pts: np.ndarray, on: float, off: float) -> list[np.ndarray]:
    """Cut a polyline into dashes of `on` mm separated by `off` mm of gap."""
    out, cur, drawing, left = [], [pts[0]], True, on
    for a, b in zip(pts[:-1], pts[1:]):
        a, b = np.asarray(a, float), np.asarray(b, float)
        length = float(np.hypot(*(b - a)))
        pos = 0.0
        while length - pos > left:
            pos += left
            p = a + (b - a) * (pos / length)
            if drawing:
                cur.append(p)
                out.append(np.array(cur))
                cur = []
            else:
                cur = [p]
            drawing = not drawing
            left = on if drawing else off
        left -= length - pos
        if drawing:
            cur.append(b)
    if drawing and len(cur) > 1:
        out.append(np.array(cur))
    return out


def centred_text(draw: ImageDraw.ImageDraw, cx: float, cy: float, text: str, font: ImageFont.FreeTypeFont, fill) -> None:
    """Draw `text` so the middle of its ink is at (cx, cy)."""
    x0, y0, x1, y1 = font.getbbox(text, anchor="ls")
    draw.text((cx - (x0 + x1) / 2, cy - (y0 + y1) / 2), text, font=font, fill=fill, anchor="ls")


def render_layers(feats: list[Feature], labels: list[Label], size_mm: float, npx: int, ss: int = 3) -> dict[str, np.ndarray]:
    """{layer: float32 coverage 0..1, shape (npx, npx)} for every layer in LAYER_ORDER.

    npx is the width in output pixels; drawing happens at ss times that and is averaged down."""
    big = npx * ss
    k = big / size_mm                    # drawing pixels per mm

    def xy(p):
        return [(float(x) * k, (size_mm - float(y)) * k) for x, y in p]

    imgs = {name: Image.new("L", (big, big), 0) for name in LAYER_ORDER}
    draws = {name: ImageDraw.Draw(im) for name, im in imgs.items()}
    for f in feats:
        pts = f.pts
        if f.closed:
            pts = np.vstack([pts, pts[:1]])
        if f.cls == "lift":
            w = max(1, int(round(LIFT_WIDTH_MM * k)))
            for seg in dashes(pts, *LIFT_DASH_MM):
                if len(seg) > 1:
                    draws["lift"].line(xy(seg), fill=255, width=w, joint="curve")
        else:
            w = max(1, int(round(RUN_WIDTH_MM[f.cls] * k)))
            draws[f.cls].line(xy(pts), fill=255, width=w, joint="curve")
    font = _font(TEXT_CAP_MM, k)
    for lb in labels:
        x0, y0, x1, y1 = lb.rect()
        r = min(lb.w, lb.h) * 0.35 * k
        draws["plate"].rounded_rectangle([x0 * k, (size_mm - y1) * k, x1 * k, (size_mm - y0) * k], radius=r, fill=255)
        centred_text(draws["text"], lb.x * k, (size_mm - lb.y) * k, lb.text, font, 255)
    out = {}
    for name, im in imgs.items():
        a = np.asarray(im, dtype=np.float32) / 255.0
        out[name] = a.reshape(npx, ss, npx, ss).mean(axis=(1, 3)) if ss > 1 else a
    return out


def owners(layers: dict[str, np.ndarray], threshold: float = 0.5) -> np.ndarray:
    """uint8 image: the index (1-based, into LAYER_ORDER) of the topmost layer that covers each pixel, 0 where none does."""
    first = next(iter(layers.values()))
    own = np.zeros(first.shape, dtype=np.uint8)
    for k, name in enumerate(LAYER_ORDER, start=1):
        own[layers[name] >= threshold] = k
    return own
