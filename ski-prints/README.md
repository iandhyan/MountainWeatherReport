# ski-prints

Turns a resort's stored relief and OpenStreetMap runs and lifts into print files for a 6 x 6 in (152 mm) colour relief tile with numbered runs and lifts. Side project for a possible Etsy shop; separate from the website and the data job.

```
python ski-prints/make_print_model.py --list
python ski-prints/make_print_model.py --resort winter-park        # about 12 s, writes ski-prints/out/winter-park/
python -m pytest -q ski-prints/tests
python -m pip install -r ski-prints/requirements.txt              # numpy, Pillow (already present in the main requirements)
```

## What you get (`ski-prints/out/<resort>/`)

| File | For |
|---|---|
| `model.obj` + `model.mtl` + `model_texture.png` | **Full-colour print farms** (sandstone / ColorJet): the colour is painted on the surface. Upload the three together (zip them if the farm asks for one file). Units mm |
| `model.3mf` | **Multicolour FDM** (your own Bambu/Prusa with AMS, or a local shop): one object per colour, runs/lifts/plates/numbers standing 0.5-1.1 mm above the terrain. Load the objects as one multi-part object (say yes when the slicer asks) and assign a filament to each |
| `model.stl` | One colour, no detail in colour (paint by hand) |
| `legend.png`, `legend.txt` | Key card (6 x 6 in at 300 dpi) and text list: which number is which run or lift |
| `preview_iso.png`, `preview_low.png`, `preview_flat.png` | Quick looks, made in software; not photos of a print |
| `summary.json` | Scale, height, triangle count, watertight check, volume |

## How it works (`printmap/`)

`heights` stitches the repo's stored elevation tiles (`static/data/terrain/dem/<id>`) into a height grid; `frame` picks the square around the runs and maps degrees to mm; `features` reads the OSM geometry (`static/data/terrain/<id>.geojson`), classes runs by difficulty (green / blue / black) and places numbered label plates (longest lifts first, no overlaps, at most 60); `raster` draws every layer once at any resolution; `texture` shades the snow and paints those layers; `mesh` builds the watertight solid (terrain, four walls, underside; the front wall carries a printed title band); `bodies` makes the raised colour solids for the 3MF; `export` writes OBJ, STL and 3MF by hand (no libraries); `preview` and `legend` make the pictures.

Defaults: 152 mm square, vertical exaggeration 1.6, 6 mm base, 240-cell terrain mesh (120,000 triangles), 2048 px texture. Winter Park comes out 1:44,604 and 40 mm tall.

## Rules

- **OSM geometry and public elevation data only.** Never a resort's published trail-map image, logo or artwork, and nothing that implies official merchandise. The credit (OpenStreetMap contributors, ODbL; USGS 3DEP via Terrain Tiles) is written into the OBJ/3MF header, onto the front wall and the key card, and must go in any listing.
- Offline: no network, no import from `app/`, no model or API calls (checked by `tests/test_printmap.py`).
- Generated files stay out of git (`out/` is ignored).

## Not done yet

- No test print has been made: check a real print for line widths (runs are 0.9-1.0 mm, lifts 0.6 mm, label digits 2.6 mm tall) and tune `printmap/style.py`.
- The 3MF is not yet opened in a real slicer; the overlap between the raised bodies and the base (0.2 mm) is chosen so slicers do not leave gaps.
- Lifts are dashed lines without towers; runs are OSM centre lines, so wide runs are thin.
- Names come from OSM; some runs share a name or have none and get no plate.

See `RESEARCH.md` for costs and prices.
