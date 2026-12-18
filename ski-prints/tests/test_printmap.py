"""ski-prints: the print-model pipeline. Network-free; uses the DEM tiles and trail geometry committed in static/data/terrain."""
import ast
import json
import re
import zipfile
import xml.etree.ElementTree as ET
from pathlib import Path

import numpy as np
import pytest
from PIL import Image

from printmap import bodies, export, features, frame, heights, legend, mesh, pipeline, raster, texture
from printmap.style import LAYER_ORDER, LAYER_RGB

HERE = Path(__file__).resolve().parents[1]
SMALL = dict(grid=48, tex_px=256, cell_mm=1.0, previews=False, preview_grid=40)


def synthetic_heights(n=24):
    xs = np.linspace(0, 1, n + 1)
    X, Y = np.meshgrid(xs, xs)
    return 3000 + 400 * np.sin(3 * X) * np.cos(2 * Y) + 80 * X


# ---------- frame ----------
def test_frame_round_trips_between_degrees_and_millimetres():
    fr = frame.Frame(lat0=39.86, lon0=-105.77, side_m=6000, size_mm=152)
    lon, lat = fr.to_lonlat(np.array([0, 76, 152.0]), np.array([0, 76, 152.0]))
    x, y = fr.to_mm(lon, lat)
    assert np.allclose(x, [0, 76, 152]) and np.allclose(y, [0, 76, 152])
    assert abs(lon[1] - fr.lon0) < 1e-9 and abs(lat[1] - fr.lat0) < 1e-9
    assert fr.scale == round(6000 / 0.152)


def test_fit_frame_holds_every_point_and_is_square():
    pts = np.array([[-105.80, 39.83], [-105.75, 39.89]])
    fr = frame.fit_frame(pts, 152, margin=0.05)
    x, y = fr.to_mm(pts[:, 0], pts[:, 1])
    assert x.min() > 0 and y.min() > 0 and x.max() < 152 and y.max() < 152
    # north-south is the long side here (0.06 degrees of latitude is about 6.7 km)
    assert y.max() - y.min() > x.max() - x.min()


# ---------- heights ----------
def test_terrarium_decoding():
    rgb = np.array([[[128, 0, 0], [130, 5, 128]]], dtype=np.uint8)
    assert np.allclose(heights.decode_terrarium(rgb), [[0.0, 517.5]])


def test_heights_over_winter_park_are_plausible_and_use_the_finest_tiles():
    rows = features.load_lonlat("winter-park")
    fr = frame.fit_frame(np.array([p for r in rows for p in r[4]]))
    h, z = heights.sample_heights("winter-park", fr, 40)
    assert h.shape == (41, 41) and z == 14
    assert 2500 < h.min() < h.max() < 4000


def test_missing_tiles_are_reported(tmp_path):
    (tmp_path / "meta.json").write_text(json.dumps({"minzoom": 9, "maxzoom": 10}))
    fr = frame.Frame(39.86, -105.77, 6000)
    with pytest.raises(heights.DemCoverageError):
        heights.sample_heights("nowhere", fr, 8, dem_dir=tmp_path)


# ---------- features and labels ----------
def test_every_resort_with_geometry_loads_and_has_a_dem():
    ids = features.resort_ids()
    assert "winter-park" in ids and len(ids) >= 20
    for rid in ids:
        assert (HERE.parent / "static" / "data" / "terrain" / "dem" / rid / "meta.json").exists(), rid


def test_features_are_classed_by_difficulty():
    rows = features.load_lonlat("winter-park")
    fr = frame.fit_frame(np.array([p for r in rows for p in r[4]]))
    feats = features.load_features("winter-park", fr)
    classes = {f.cls for f in feats}
    assert {"green", "blue", "black", "lift"} <= classes
    assert all(f.pts.shape[1] == 2 for f in feats)


def test_labels_do_not_overlap_stay_inside_and_number_lifts_first():
    rows = features.load_lonlat("winter-park")
    fr = frame.fit_frame(np.array([p for r in rows for p in r[4]]))
    labels = features.place_labels(features.load_features("winter-park", fr), fr.size_mm, max_labels=40)
    assert 0 < len(labels) <= 40
    assert labels[0].text == "L1" and labels[0].kind == "lift"
    assert len({l.name for l in labels}) == len(labels)
    for k, a in enumerate(labels):
        r = a.rect()
        assert 0 < r[0] and 0 < r[1] and r[2] < fr.size_mm and r[3] < fr.size_mm
        for b in labels[k + 1:]:
            s = b.rect()
            assert r[2] <= s[0] or s[2] <= r[0] or r[3] <= s[1] or s[3] <= r[1], (a.text, b.text)
    runs = [l for l in labels if l.kind == "run"]
    assert [l.text for l in runs] == [str(k) for k in range(1, len(runs) + 1)]
    assert [l.name.lower() for l in runs] == sorted(l.name.lower() for l in runs)


def test_dashes_alternate_on_and_off():
    pts = np.array([[0.0, 0.0], [10.0, 0.0]])
    segs = raster.dashes(pts, 2.0, 1.0)
    assert len(segs) == 4
    assert np.allclose(segs[0], [[0, 0], [2, 0]]) and np.allclose(segs[1][0], [3, 0])


# ---------- raster and texture ----------
def one(kind, diff, pts, closed=False):
    return features.Feature(kind, None, diff, np.array(pts, float), closed)


def test_layers_cover_the_line_only_and_lifts_cover_runs():
    run = one("run", "intermediate", [[10, 76], [142, 76]])
    lift = one("lift", None, [[76, 10], [76, 142]])
    layers = raster.render_layers([run, lift], [], 152, 304, ss=2)
    assert layers["blue"][152, 40] > 0.99 and layers["blue"][10, 40] == 0
    own = raster.owners(layers)
    assert own[152, 40] == LAYER_ORDER.index("blue") + 1
    assert own[60, 152] in (0, LAYER_ORDER.index("lift") + 1)         # a dash or a gap, never a run
    crossing = own[150:155, 150:155]
    assert (crossing == LAYER_ORDER.index("lift") + 1).any() or (crossing == LAYER_ORDER.index("blue") + 1).any()


def test_texture_paints_the_run_in_its_difficulty_colour():
    fr = frame.Frame(39.86, -105.77, 6000)
    run = one("run", "easy", [[10, 76], [142, 76]])
    layers = raster.render_layers([run], [], fr.size_mm, 256)
    h = np.full((17, 17), 3000.0)
    lay = texture.TextureLayout.for_tile(256, fr.size_mm, 6.0)
    img = texture.build_texture(h, fr, layers, lay, "Test", 6.0)
    assert img.size == (256, lay.height)
    assert tuple(img.getpixel((128, 128))) == LAYER_RGB["green"]
    assert sum(img.getpixel((128, 20))) > 700                          # snow, nothing drawn here


def test_texture_layout_coordinates():
    lay = texture.TextureLayout.for_tile(2048, 152, 6)
    assert lay.height == 2048 + 16 + lay.text and lay.text == round(2048 * 6 / 152)
    u, v = lay.uv_top(np.array([0.0, 1.0]), np.array([1.0, 0.0]))
    assert np.allclose(u, [0, 1]) and v[0] == pytest.approx(1.0) and 0 < v[1] < 1 and v[1] == pytest.approx(lay.v_of_row(2048))
    for level in ("bottom", "top"):
        assert 0 < lay.uv_text(0.5, level)[1] < lay.v_of_row(2048 + 16)
    assert lay.v_of_row(2048 + 8) == pytest.approx(lay.uv_plain()[1])


# ---------- mesh ----------
def build_synthetic(n=24, exag=1.6):
    fr = frame.Frame(39.86, -105.77, 6000, 152)
    lay = texture.TextureLayout.for_tile(256, 152, 6)
    return fr, lay, mesh.build_mesh(synthetic_heights(n), fr, lay, exag, 6.0, 1.0)


def test_mesh_is_a_closed_outward_facing_solid_that_fits_the_tile():
    fr, lay, m = build_synthetic()
    v, f = mesh.weld(m.v, m.f)
    assert mesh.is_watertight(f)
    assert mesh.volume(v, f) > 0
    assert v[:, 0].min() == 0 and v[:, 0].max() == pytest.approx(152) and v[:, 1].max() == pytest.approx(152)
    assert v[:, 2].min() == 0
    relief_m = synthetic_heights().max() - synthetic_heights().min()
    assert v[:, 2].max() == pytest.approx(6 + 1 + relief_m * 152 / 6000 * 1.6, rel=1e-6)
    assert (m.uv >= 0).all() and (m.uv <= 1).all()
    assert len(m.uv) == len(m.v) and m.f.max() < len(m.v)


def test_volume_matches_a_flat_slab():
    fr = frame.Frame(39.86, -105.77, 6000, 152)
    lay = texture.TextureLayout.for_tile(256, 152, 6)
    m = mesh.build_mesh(np.full((9, 9), 3000.0), fr, lay, 1.6, 6.0, 1.0)
    v, f = mesh.weld(m.v, m.f)
    assert mesh.is_watertight(f)
    assert mesh.volume(v, f) == pytest.approx(152 * 152 * 7.0, rel=1e-9)


def test_watertight_check_catches_a_hole_and_a_flipped_face():
    fr, lay, m = build_synthetic(8)
    v, f = mesh.weld(m.v, m.f)
    assert not mesh.is_watertight(f[1:])
    g = f.copy()
    g[0] = g[0][::-1]
    assert not mesh.is_watertight(g)


# ---------- colour bodies ----------
def test_lattice_body_is_closed_with_the_expected_volume():
    occ = np.zeros((20, 20), bool)
    occ[3:9, 3:12] = True
    occ[4:6, 5:7] = False                       # a hole
    occ[14:17, 14:17] = True                    # a separate island
    flat = lambda x, y: np.full(np.shape(x), 10.0)
    v, f = bodies.lattice_body(occ, 20.0, flat, raise_mm=0.5, sink_mm=0.2)
    assert mesh.is_watertight(f)
    assert mesh.volume(v, f) == pytest.approx(occ.sum() * 1.0 * 0.7, rel=1e-9)
    assert v[:, 2].max() == pytest.approx(10.5) and v[:, 2].min() == pytest.approx(9.8)
    assert bodies.lattice_body(np.zeros((4, 4), bool), 4.0, flat, 0.5) is None


def test_corner_touching_cells_are_joined_so_the_solid_stays_valid():
    occ = np.zeros((6, 6), bool)
    occ[1, 1] = occ[2, 2] = True                # touch at one corner only
    occ[4, 4] = occ[3, 3] = True
    occ[3, 4] = False
    joined = bodies.close_diagonals(occ)
    assert joined.sum() == occ.sum() + 3
    a, b, c, d = joined[:-1, :-1], joined[:-1, 1:], joined[1:, :-1], joined[1:, 1:]
    assert not ((a & d & ~b & ~c) | (b & c & ~a & ~d)).any()
    flat = lambda x, y: np.full(np.shape(x), 1.0)
    v, f = bodies.lattice_body(occ, 6.0, flat, 0.5)
    assert mesh.is_watertight(f)


def test_surface_sampler_interpolates():
    z = np.array([[0.0, 10.0], [20.0, 30.0]])
    f = bodies.surface_sampler(z, 10.0)
    assert f(0.0, 0.0) == pytest.approx(0.0) and f(5.0, 5.0) == pytest.approx(15.0) and f(10.0, 10.0) == pytest.approx(30.0, abs=1e-6)


# ---------- exporters ----------
def test_obj_stl_and_3mf_files_parse(tmp_path):
    fr, lay, m = build_synthetic(8)
    img = Image.new("RGB", (256, lay.height), (200, 220, 240))
    files = export.write_obj(tmp_path / "model.obj", m, img)
    assert [p.name for p in files] == ["model.obj", "model.mtl", "model_texture.png"] and all(p.exists() for p in files)
    text = (tmp_path / "model.obj").read_text()
    assert text.count("\nv ") == len(m.v) and text.count("\nvt ") == len(m.uv) and text.count("\nf ") == len(m.f)
    assert "map_Kd model_texture.png" in (tmp_path / "model.mtl").read_text()
    assert "OpenStreetMap" in text.splitlines()[0]
    v, f = mesh.weld(m.v, m.f)
    stl = export.write_stl(tmp_path / "m.stl", v, f)
    assert stl.stat().st_size == 84 + 50 * len(f)
    body = bodies.lattice_body(np.pad(np.ones((2, 2), bool), 1), 8.0, lambda x, y: np.full(np.shape(x), 5.0), 0.5)
    p = export.write_3mf(tmp_path / "m.3mf", [("base", v, f, (238, 241, 245)), ("green", body[0], body[1], (47, 158, 84))])
    with zipfile.ZipFile(p) as z:
        assert {"[Content_Types].xml", "_rels/.rels", "3D/3dmodel.model"} <= set(z.namelist())
        root = ET.fromstring(z.read("3D/3dmodel.model"))
    ns = {"m": "http://schemas.microsoft.com/3dmanufacturing/core/2015/02"}
    assert root.get("unit") == "millimeter"
    objs = root.findall(".//m:object", ns)
    assert [o.get("name") for o in objs] == ["base", "green"]
    assert len(root.findall(".//m:build/m:item", ns)) == 2
    assert [b.get("displaycolor") for b in root.findall(".//m:base", ns)] == ["#EEF1F5", "#2F9E54"]
    for o in objs:
        nv = len(o.findall(".//m:vertex", ns))
        assert all(int(t.get(a)) < nv for t in o.findall(".//m:triangle", ns) for a in ("v1", "v2", "v3"))


def test_legend_lists_every_label(tmp_path):
    labels = [features.Label("L1", "Arrow", "lift", 10, 10, 5, 3), features.Label("1", "Big Run", "run", 20, 20, 3, 3)]
    txt = legend.legend_text("Test", labels, 44000)
    assert "L1  Arrow" in txt and "   1  Big Run" in txt and "OpenStreetMap" in txt
    img = legend.legend_card("Test", labels, 44000)
    assert img.size == (legend.CARD_PX, legend.CARD_PX)


# ---------- the whole thing ----------
def test_pipeline_end_to_end_for_winter_park(tmp_path):
    opts = pipeline.Options(**SMALL)
    model = pipeline.build_model("winter-park", opts)
    s = pipeline.write_all(model, tmp_path)
    # 48 x 48 cells: 2 triangles each on top, 4 walls x 48 x 2 quads x 2 triangles, and 192 in the underside fan
    assert s["watertight"] and s["triangles"] == 2 * 48 * 48 + 4 * 48 * 4 + 4 * 48
    assert s["size_mm"] == 152 and s["scale"] == "1:%d" % model.frame.scale
    assert s["volume_cm3"] > 100 and 10 < s["height_mm"] < 60
    for name in ("model.obj", "model.mtl", "model.stl", "model.3mf", "legend.png", "legend.txt", "texture.png", "summary.json"):
        assert (tmp_path / name).exists(), name
    assert set(s["bodies"]) >= {"base", "easy runs", "intermediate runs", "advanced runs", "lifts", "label plates", "label numbers"}
    bs = pipeline.colour_bodies(model)
    for name, v, f, _ in bs:
        assert mesh.is_watertight(f), name
        assert v[:, 0].min() >= 0 and v[:, 0].max() <= 152 + 1e-6, name
    assert Image.open(tmp_path / "texture.png").size == (256, model.layout.height)
    on_disk = json.loads((tmp_path / "summary.json").read_text())
    assert on_disk["files"] == s["files"]


def test_cli_lists_resorts_and_rejects_unknown(capsys):
    import make_print_model as cli
    assert cli.main(["--list"]) == 0
    assert "winter-park" in capsys.readouterr().out.split()
    with pytest.raises(SystemExit):
        cli.main(["--resort", "nowhere"])


# ---------- promises ----------
def sources():
    return [*(HERE / "printmap").glob("*.py"), HERE / "make_print_model.py", *(HERE / "tests").glob("*.py")]


def test_code_is_python_3_11_grammar():
    for f in sources():
        ast.parse(f.read_text(encoding="utf-8"), filename=str(f), feature_version=(3, 11))


def test_no_network_no_app_imports_no_model_calls():
    banned = re.compile(r"^\s*(import|from)\s+(requests|urllib|http|socket|httpx|anthropic|app)\b", re.M)
    for f in sources():
        if f.name == "test_printmap.py":
            continue
        assert not banned.search(f.read_text(encoding="utf-8")), f.name
