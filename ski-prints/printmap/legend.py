"""A printable key card (6 x 6 in at 300 dpi) and a plain-text list: which number is which run or lift."""
from __future__ import annotations

from PIL import Image, ImageDraw

from . import CREDIT
from .features import Label, _font
from .style import INK_RGB, LAYER_RGB, SNOW_RGB

CARD_PX = 1800


def legend_text(title: str, labels: list[Label], scale: int) -> str:
    out = [f"{title} - key to the numbered plates (map scale 1:{scale:,})", ""]
    for kind, head in (("lift", "Lifts"), ("run", "Runs")):
        out.append(head)
        out += [f"  {lb.text:>4}  {lb.name}" for lb in labels if lb.kind == kind]
        out.append("")
    out.append(CREDIT)
    return "\n".join(out) + "\n"


def legend_card(title: str, labels: list[Label], scale: int) -> Image.Image:
    img = Image.new("RGB", (CARD_PX, CARD_PX), SNOW_RGB)
    d = ImageDraw.Draw(img)
    px_mm = CARD_PX / 152.0
    m = 120
    d.text((m, m), title.upper(), font=_font(9.5, px_mm), fill=INK_RGB, anchor="la")
    d.text((m, m + 150), f"Key to the numbered plates   1:{scale:,}", font=_font(4.2, px_mm), fill=INK_RGB, anchor="la")
    # colour key
    y = m + 250
    x = m
    for name, label in (("green", "Easy"), ("blue", "Intermediate"), ("black", "Advanced / expert"), ("lift", "Lift")):
        d.line([(x, y + 14), (x + 90, y + 14)], fill=LAYER_RGB[name], width=14)
        d.text((x + 110, y + 14), label, font=_font(3.6, px_mm), fill=INK_RGB, anchor="lm")
        x += 110 + int(d.textlength(label, font=_font(3.6, px_mm))) + 70
    lifts = [lb for lb in labels if lb.kind == "lift"]
    runs = [lb for lb in labels if lb.kind == "run"]
    rows = [("head", "Lifts")] + [("item", lb) for lb in lifts] + [("head", "Runs")] + [("item", lb) for lb in runs]
    top, bottom = y + 90, CARD_PX - 190
    cols = 2
    per_col = (len(rows) + cols - 1) // cols
    row_h = min(52, (bottom - top) / max(per_col, 1))
    cap = row_h / px_mm * 0.62
    f_item = _font(cap, px_mm)
    f_head = _font(cap * 1.15, px_mm)
    col_w = (CARD_PX - 2 * m) / cols
    for k, (kind, item) in enumerate(rows):
        c, r = divmod(k, per_col)
        x0, y0 = m + c * col_w, top + r * row_h
        if kind == "head":
            d.text((x0, y0), item, font=f_head, fill=INK_RGB, anchor="la")
        else:
            d.text((x0, y0), item.text, font=f_item, fill=INK_RGB, anchor="la")
            d.text((x0 + 120, y0), item.name, font=f_item, fill=INK_RGB, anchor="la")
    d.text((m, CARD_PX - 120), CREDIT, font=_font(2.6, px_mm), fill=INK_RGB, anchor="ls")
    return img
