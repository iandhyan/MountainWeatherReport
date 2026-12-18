"""Make the print files for one resort.

    python ski-prints/make_print_model.py --resort winter-park
    python ski-prints/make_print_model.py --list

Writes ski-prints/out/<resort>/: model.obj (+ .mtl, texture), model.3mf, model.stl, legend.png/.txt, preview_*.png, summary.json.
Offline: reads only static/data/terrain in this repository."""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

from printmap import features, pipeline  # noqa: E402


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--resort", help="resort id, e.g. winter-park")
    ap.add_argument("--list", action="store_true", help="list resort ids that have trail geometry and exit")
    ap.add_argument("--size", type=float, default=152.0, help="tile width in mm (152 = 6 in)")
    ap.add_argument("--exaggeration", type=float, default=1.6, help="vertical exaggeration")
    ap.add_argument("--base", type=float, default=6.0, help="thickness of the base under the lowest ground, mm")
    ap.add_argument("--grid", type=int, default=240, help="terrain mesh cells per side")
    ap.add_argument("--texture", type=int, default=2048, help="texture width in pixels")
    ap.add_argument("--max-labels", type=int, default=60)
    ap.add_argument("--title")
    ap.add_argument("--out", type=Path, help="output folder (default ski-prints/out/<resort>)")
    ap.add_argument("--no-3mf", action="store_true", help="skip the colour-body 3MF")
    ap.add_argument("--no-previews", action="store_true")
    a = ap.parse_args(argv)
    if a.list:
        print("\n".join(features.resort_ids()))
        return 0
    if not a.resort:
        ap.error("--resort is required (or --list)")
    if a.resort not in features.resort_ids():
        ap.error(f"unknown resort {a.resort!r}; try --list")
    opts = pipeline.Options(size_mm=a.size, exaggeration=a.exaggeration, base_mm=a.base, grid=a.grid, tex_px=a.texture,
                            max_labels=a.max_labels, title=a.title, previews=not a.no_previews)
    model = pipeline.build_model(a.resort, opts)
    out = a.out or HERE / "out" / a.resort
    s = pipeline.write_all(model, out, with_3mf=not a.no_3mf)
    print(f"{s['title']}: {s['size_mm']:g} mm square, {s['scale']}, {s['height_mm']} mm tall, {s['labels']} labelled, "
          f"{s['triangles']:,} triangles, watertight={s['watertight']}, {s['volume_cm3']} cm3 solid")
    print(f"-> {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
