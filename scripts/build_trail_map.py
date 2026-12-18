"""Build the data behind the Terrain page's "Published map" view: the resort's own trail map image plus where each
run and lift NAME sits on it (image pixels only, no geography).

One-off per resort and map season; never part of the daily job. No API key and no network service is used for the reading:
the names are read off the rendered tiles by a person or by Claude in a Claude Code session, and written to a small JSON file.

    python scripts/build_trail_map.py render  winter-park          # PDF -> maps_cache/winter-park.jpg
    python scripts/build_trail_map.py tiles   winter-park          # gridded tiles to read -> maps_cache/tiles/winter-park/
    python scripts/build_trail_map.py names   winter-park --db X   # the names to look for (status feed + OpenStreetMap)
    #   ... read the tiles, write maps_cache/winter-park_tiles.json (format below) ...
    python scripts/build_trail_map.py merge   winter-park          # -> app/terrain_data/winter-park_labels.json
    python scripts/build_trail_map.py preview winter-park --db X   # QA picture: matched names green, unmatched red
    python scripts/build_trail_map.py bearing winter-park          # which way the painting faces -> map.bearing in the labels file

tiles.json:  {"r0c0": [{"t": "Sleepers", "k": "trail", "x": 410, "y": 220, "w": 120, "h": 22, "a": -35}, ...], ...}
  t = the name as printed, k = trail | lift, x,y = centre of the name in TILE pixels (see the ruler on the tile),
  w,h = size of the name along / across its direction, a = angle in degrees (0 = left-to-right, positive = clockwise).

Needs poppler's `pdftoppm` on PATH (render only) and Pillow. The map is the resort's copyrighted artwork: the rendered image
stays in the git-ignored maps_cache/ until `upload_trail_maps.py` puts it in the private bucket; credit the resort on the page.
"""
from __future__ import annotations

import argparse
import json
import math
import shutil
import subprocess
import sys
import tempfile
from datetime import date
from pathlib import Path

import requests
from PIL import Image, ImageDraw, ImageFont

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

WORK = ROOT / "maps_cache"
LABELS = ROOT / "app" / "terrain_data"

# Where each resort publishes its winter trail map (a PDF), the width we serve it at, and the part of the page with the map
# (fractions of the width; a legend column is not map): the "map" block of app/terrain_data/resorts/<id>.json.
from app import terrain  # noqa: E402

MAPS = {rid: terrain.load_config(rid)["map"] for rid in terrain.RESORT_IDS if "map" in terrain.load_config(rid)}
TILE_W, TILE_H, OVERLAP = 1100, 800, 130


def cfg(rid: str) -> dict:
    if rid not in MAPS:
        raise SystemExit(f"no published map set up for {rid!r} (the \"map\" block of app/terrain_data/resorts/{rid}.json); have: {', '.join(MAPS)}")
    return MAPS[rid]


def image_path(rid: str) -> Path:
    return WORK / f"{rid}.jpg"


# ---------------------------------------------------------------- render
def render(rid: str) -> None:
    c = cfg(rid)
    if not shutil.which("pdftoppm"):
        raise SystemExit("pdftoppm (poppler) is needed to render the PDF")
    WORK.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory() as td:
        pdf = Path(td) / "map.pdf"
        r = requests.get(c["url"], timeout=120, headers={"User-Agent": "snow-outlook trail-map build (one-off)"})
        r.raise_for_status()
        pdf.write_bytes(r.content)
        out = Path(td) / "page"
        subprocess.run(["pdftoppm", "-png", "-singlefile", "-scale-to-x", str(c["width"]), "-scale-to-y", "-1", str(pdf), str(out)],
                       check=True, capture_output=True)
        im = Image.open(str(out) + ".png").convert("RGB")
    im.save(image_path(rid), quality=82, optimize=True)
    print(f"{rid}: {im.width}x{im.height} px, {image_path(rid).stat().st_size / 1e6:.1f} MB -> {image_path(rid)}")


# ---------------------------------------------------------------- tiles (with a ruler so positions can be read off them)
def grid(rid: str, size: tuple[int, int]) -> list[dict]:
    c = cfg(rid)
    w, h = size
    x1 = int(w * c["map_x1"])
    xs = list(range(0, max(1, x1 - OVERLAP), TILE_W - OVERLAP))
    ys = list(range(0, max(1, h - OVERLAP), TILE_H - OVERLAP))
    return [{"id": f"r{r}c{k}", "x0": x, "y0": y, "x1": min(x + TILE_W, x1 if x + TILE_W >= x1 - 40 else w), "y1": min(y + TILE_H, h)}
            for r, y in enumerate(ys) for k, x in enumerate(xs)]


def font(size: int):
    for f in ("arial.ttf", "DejaVuSans.ttf"):
        try:
            return ImageFont.truetype(f, size)
        except OSError:
            continue
    return ImageFont.load_default()


def tiles(rid: str) -> None:
    im = Image.open(image_path(rid)).convert("RGB")
    out = WORK / "tiles" / rid
    shutil.rmtree(out, ignore_errors=True)
    out.mkdir(parents=True)
    g = grid(rid, im.size)
    f = font(13)
    for t in g:
        crop = im.crop((t["x0"], t["y0"], t["x1"], t["y1"]))
        d = ImageDraw.Draw(crop, "RGBA")
        for x in range(0, crop.width, 100):                       # a faint 100 px grid, numbered along the top and left edge
            d.line([(x, 0), (x, crop.height)], fill=(255, 0, 255, 55), width=1)
            d.text((x + 2, 1), str(x), fill=(255, 0, 255, 255), font=f)
        for y in range(0, crop.height, 100):
            d.line([(0, y), (crop.width, y)], fill=(255, 0, 255, 55), width=1)
            d.text((2, y + 1), str(y), fill=(255, 0, 255, 255), font=f)
        crop.save(out / f"{t['id']}.png")
    (WORK / f"{rid}_grid.json").write_text(json.dumps({"image": [im.width, im.height], "tiles": g}), encoding="utf-8")
    print(f"{rid}: {len(g)} tiles in {out} (image {im.width}x{im.height})")


# ---------------------------------------------------------------- the names to look for
def known_names(rid: str, db: str | None) -> dict[str, list[str]]:
    from app import terrain
    names = {"trail": set(), "lift": set()}
    geo = terrain.load_geo(rid)
    for f in (geo or {}).get("features", []):
        if f["properties"].get("name"):
            names[f["properties"]["kind"]].add(f["properties"]["name"])
    if db:
        from app.archive import Archive
        doc = terrain.load(Archive(db), rid)
        for it in (doc or {}).get("items", []):
            names[it["kind"]].add(it["name"])
    return {k: sorted(v, key=str.lower) for k, v in names.items()}


def names(rid: str, db: str | None) -> None:
    for kind, lst in known_names(rid, db).items():
        print(f"## {kind}s ({len(lst)})")
        print("; ".join(lst))


# ---------------------------------------------------------------- merge the tile transcriptions into one labels file
def merge(rid: str) -> None:
    from app import terrain
    g = json.loads((WORK / f"{rid}_grid.json").read_text(encoding="utf-8"))
    read = json.loads((WORK / f"{rid}_tiles.json").read_text(encoding="utf-8"))
    origin = {t["id"]: (t["x0"], t["y0"]) for t in g["tiles"]}
    out: list[dict] = []
    for tid, items in read.items():
        if tid not in origin:
            raise SystemExit(f"unknown tile {tid!r}")
        ox, oy = origin[tid]
        for it in items:
            lab = {"text": it["t"].strip(), "kind": it["k"], "cx": round(ox + it["x"]), "cy": round(oy + it["y"]),
                   "w": round(it["w"]), "h": round(it["h"]), "angle": round(it.get("a", 0), 1)}
            if lab["kind"] not in ("trail", "lift") or not lab["text"]:
                raise SystemExit(f"bad label {it!r}")
            # the same name seen in two overlapping tiles: keep one when the centres are close
            dup = next((o for o in out if terrain.norm(o["text"]) == terrain.norm(lab["text"]) and o["kind"] == lab["kind"]
                        and math.hypot(o["cx"] - lab["cx"], o["cy"] - lab["cy"]) < max(o["w"], lab["w"], 60)), None)
            if dup is None:
                out.append(lab)
    out.sort(key=lambda o: (o["cy"] // 200, o["cx"]))
    for i, o in enumerate(out, 1):
        o["id"] = i
    w, h = g["image"]
    c = cfg(rid)
    doc = {"map": {"file": f"{rid}.jpg", "w": w, "h": h, "source_url": c["url"], "page": c["page"], "credit": c["credit"],
                   "retrieved": date.today().isoformat()}, "labels": out}
    old = LABELS / f"{rid}_labels.json"
    if old.exists() and "bearing" in json.loads(old.read_text(encoding="utf-8"))["map"]:
        print("note: the map was re-read; run `bearing` again to refresh map.bearing")
    LABELS.mkdir(exist_ok=True)
    (LABELS / f"{rid}_labels.json").write_text(json.dumps(doc, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
    kinds = {k: sum(1 for o in out if o["kind"] == k) for k in ("trail", "lift")}
    print(f"{rid}: {len(out)} labels {kinds} -> {LABELS / (rid + '_labels.json')}")


# ---------------------------------------------------------------- which way the painting faces
def fit_bearing(labels: list[dict], features: list[dict]) -> tuple[float, int]:
    """The compass direction at the TOP of the painted map, so the Topo view can open turned the same way.

    Pairs each printed name with the one OpenStreetMap line of that name and kind (names that occur on several lines are
    skipped), then fits the single rotation (plus scale and shift) that best carries the lines' midpoints onto the names,
    three times, dropping the worst-fitting fifth each time (paintings bend the terrain, and a name is not at the midpoint).
    Returns (bearing in degrees, pairs used in the last fit). Only this one number leaves the function: the labels themselves
    stay in image pixels.
    """
    from app import terrain
    lines: dict[tuple[str, str], list] = {}
    for f in features:
        p, g = f["properties"], f["geometry"]
        if p.get("name") and g["type"] in ("LineString", "Polygon"):
            lines.setdefault((terrain.norm(p["name"]), p["kind"]), []).append(g["coordinates"] if g["type"] == "LineString" else g["coordinates"][0])
    k = math.cos(math.radians(sum(c[0][0][1] for c in lines.values()) / max(len(lines), 1)))
    pairs = []
    for lab in labels:
        found = lines.get((terrain.norm(lab["text"]), lab["kind"]))
        if found and len(found) == 1:
            lon, lat = found[0][len(found[0]) // 2][:2]
            pairs.append(((lon * k, -lat), (lab["cx"], lab["cy"])))      # both with y growing DOWN the page
    if len(pairs) < 10:
        raise SystemExit(f"only {len(pairs)} names pair up with a map line; not enough to tell which way the map faces")
    theta = 0.0
    for _ in range(3):
        n = len(pairs)
        ax, ay = sum(a[0] for a, _ in pairs) / n, sum(a[1] for a, _ in pairs) / n
        bx, by = sum(b[0] for _, b in pairs) / n, sum(b[1] for _, b in pairs) / n
        cross = sum((a[0] - ax) * (b[1] - by) - (a[1] - ay) * (b[0] - bx) for a, b in pairs)
        dot = sum((a[0] - ax) * (b[0] - bx) + (a[1] - ay) * (b[1] - by) for a, b in pairs)
        theta = math.atan2(cross, dot)
        scale = math.hypot(cross, dot) / sum((a[0] - ax) ** 2 + (a[1] - ay) ** 2 for a, _ in pairs)
        c, s = math.cos(theta), math.sin(theta)
        miss = [math.hypot(scale * ((a[0] - ax) * c - (a[1] - ay) * s) + bx - b[0], scale * ((a[0] - ax) * s + (a[1] - ay) * c) + by - b[1])
                for a, b in pairs]
        cut = sorted(miss)[int(n * 0.8)]
        last, pairs = n, [p for p, m in zip(pairs, miss) if m <= cut]
    # the page shows the map turned clockwise by theta; the direction now at the top is the bearing -theta
    return round(-math.degrees(theta)) % 360, last


def bearing(rid: str) -> None:
    path = LABELS / f"{rid}_labels.json"
    doc = json.loads(path.read_text(encoding="utf-8"))
    geo = json.loads((ROOT / "static" / "data" / "terrain" / f"{rid}.geojson").read_text(encoding="utf-8"))
    deg, used = fit_bearing(doc["labels"], geo["features"])
    doc["map"]["bearing"] = deg
    path.write_text(json.dumps(doc, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
    print(f"{rid}: the top of the published map faces {deg} degrees (from {used} names) -> {path}")


# ---------------------------------------------------------------- QA picture
def box(l: dict, pad: float = 0) -> list[tuple[float, float]]:
    a = math.radians(l.get("angle", 0))
    ca, sa = math.cos(a), math.sin(a)
    hw, hh = l["w"] / 2 + pad, l["h"] / 2 + pad
    return [(l["cx"] + dx * ca - dy * sa, l["cy"] + dx * sa + dy * ca) for dx, dy in ((-hw, -hh), (hw, -hh), (hw, hh), (-hw, hh))]


def preview(rid: str, db: str | None, scale: float = 0.5, crop: tuple[int, int, int, int] | None = None) -> None:
    from app import terrain
    doc = json.loads((LABELS / f"{rid}_labels.json").read_text(encoding="utf-8"))
    status = {}
    if db:
        from app.archive import Archive
        feed = terrain.load(Archive(db), rid)
        if feed:
            geo = {"features": [{"properties": {"id": l["id"], "name": l["text"], "kind": l["kind"]}} for l in doc["labels"]]}
            v = terrain.build_view(rid, feed["items"], geo, terrain.load_aliases(rid))
            status = {f["id"]: f["status"] for f in v["features"]}
            print(f"feed names not found on the map ({len(v['unmatched'])} of {len(feed['items'])}):")
            print("; ".join(v["unmatched"]))
    im = Image.open(image_path(rid)).convert("RGB")
    d = ImageDraw.Draw(im, "RGBA")
    colour = {"open": (0, 170, 0, 255), "closed": (60, 60, 60, 255), "hold": (230, 140, 0, 255), "scheduled": (214, 36, 143, 255),
              "unknown": (220, 0, 0, 255)}
    f = font(12)
    for l in doc["labels"]:
        c = colour[status.get(l["id"], "unknown")]
        d.polygon(box(l), outline=c, width=3)
        d.text((l["cx"] - l["w"] / 2, l["cy"] + l["h"] / 2 + 2), l["text"], fill=c, font=f)
    out = WORK / f"{rid}_preview.png"
    if crop:                                                   # a region at full size, to judge how well the boxes sit on the names
        im = im.crop(crop)
    im.resize((int(im.width * scale), int(im.height * scale))).save(out)
    print(f"preview -> {out}  (green = open, grey = closed, red = name not in the status feed)")


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("cmd", choices=["render", "tiles", "names", "merge", "preview", "bearing"])
    ap.add_argument("resort")
    ap.add_argument("--db", help="a SQLite archive holding the terrain status (never data/archive.db)")
    ap.add_argument("--scale", type=float, default=0.5)
    ap.add_argument("--crop", help="preview only: x0,y0,x1,y1 in image pixels (use with --scale 1)")
    a = ap.parse_args(argv)
    cfg(a.resort)
    if a.db and Path(a.db).resolve() == (ROOT / "data" / "archive.db").resolve():
        raise SystemExit("refusing to open data/archive.db")
    {"render": lambda: render(a.resort), "tiles": lambda: tiles(a.resort), "names": lambda: names(a.resort, a.db),
     "merge": lambda: merge(a.resort), "bearing": lambda: bearing(a.resort), "preview": lambda: preview(a.resort, a.db, a.scale, tuple(int(v) for v in a.crop.split(",")) if a.crop else None)}[a.cmd]()
    return 0


if __name__ == "__main__":
    sys.exit(main())
