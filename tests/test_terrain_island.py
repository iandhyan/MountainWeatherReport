"""The 3D map's block (static/js/terrain.js) and the share clip's look.

The 3D view is one rectangular block of real heights with sheer sides, standing on a flat plane at the hill's base level. The page is
plain JS with no test runner, so the pure maths between the `island maths` markers is run in Node, and the rest is held by reading the
source, as the other terrain tests do."""
from __future__ import annotations

import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
JS = (ROOT / "static" / "js" / "terrain.js").read_text(encoding="utf-8")
CSS = (ROOT / "static" / "css" / "app.css").read_text(encoding="utf-8")
NODE = shutil.which("node")


def between(src: str, start: str, end: str) -> str:
    i = src.index(start)
    return src[i:src.index(end, i)]


def run_node(body: str):
    """Evaluate the pure island maths in Node and return what `body` prints as JSON."""
    maths = between(JS, "// ---- island maths (pure) ----", "// ---- end island maths ----")
    script = "const RAD = Math.PI / 180;\n" + maths + "\n" + body
    r = subprocess.run([NODE, "-e", script], capture_output=True, text=True, timeout=60)
    assert r.returncode == 0, r.stderr
    return json.loads(r.stdout)


needs_node = pytest.mark.skipif(NODE is None, reason="node is not installed")


@needs_node
def test_terrarium_heights_round_trip_to_a_256th_of_a_metre():
    out = run_node("""
      const px = new Uint8ClampedArray(4), got = [];
      for (const h of [-12.5, 0, 1234.5, 3412.7265625, 4399.99]) { tiEncode(h, px, 0); got.push([h, tiDecode(px[0], px[1], px[2])]); }
      console.log(JSON.stringify(got));""")
    for h, back in out:
        assert abs(h - back) <= 1 / 256


@needs_node
def test_the_block_is_full_height_inside_sheer_at_its_edge_and_flat_beyond():
    out = run_node("""
      const b = tiBlock([[[-106.0, 39.0], [-105.9, 39.1]]]);
      const m = (d) => d / 111320 / Math.cos(39.05 * RAD);                       // metres east of the block's east edge, in degrees
      const edge = b.rect[2];
      console.log(JSON.stringify({ inside: tiW(b.at(-105.95, 39.05)), onRun: tiW(b.at(-105.9, 39.1)), margin: tiW(b.at(edge - m(1), 39.05)),
        wall: [0, 10, 20, 29].map((d) => tiW(b.at(edge + m(d), 39.05))), plane: tiW(b.at(edge + m(31), 39.05)), far: tiW(b.at(-100, 30)),
        rectWider: b.rect[2] - (-105.9) > 0.0015, bboxWider: b.bbox[2] > b.rect[2] }));""")
    assert out["inside"] == 1 and out["onRun"] == 1 and out["margin"] == 1
    wall = out["wall"]
    assert wall == sorted(wall, reverse=True) and wall[0] == 1 and 0 < wall[-1] < 0.05       # falls monotonically across about 30 m
    assert out["plane"] == 0 and out["far"] == 0
    assert out["rectWider"] and out["bboxWider"]                                              # a margin round the runs; tiles for the wall too


@needs_node
def test_the_block_keeps_real_heights_and_everything_else_is_the_base_level():
    out = run_node("""
      const h = new Float32Array(65536).map((_, i) => 3000 + (i % 256)), w = new Float32Array(65536).fill(1);
      const same = tiBlend(h, w, 2800), flat = tiBlend(h, w.fill(0), 2800);
      console.log(JSON.stringify({ same: same[300] === h[300] && same[65535] === h[65535], flat: Array.from(new Set(flat)) }));""")
    assert out["same"] is True and out["flat"] == [2800]


@needs_node
def test_a_missing_tile_is_built_from_its_parent_on_heights_not_on_encoded_bytes():
    out = run_node("""
      const p = new Float32Array(65536).fill(3100), up = tiUpsample(p, 1, 1, 0);
      const ramp = Float32Array.from({ length: 65536 }, (_, i) => i % 256), r = tiUpsample(ramp, 1, 0, 0);
      console.log(JSON.stringify({ constant: Array.from(new Set(up)), ramp: [r[0], r[255], r[1]] }));""")
    assert out["constant"] == [3100]
    a, b, c = out["ramp"]
    assert a < c < b                                                                          # a smooth slope, no wrap-around


@needs_node
def test_the_base_level_is_the_fifth_percentile_of_the_heights_on_the_block():
    out = run_node("console.log(JSON.stringify([tiPercentile(Array.from({ length: 100 }, (_, i) => 3000 + i), 0.05), tiPercentile([], 0.05)]));")
    assert out == [3005, 0]


def test_the_style_uses_the_block_for_the_mesh_the_hillshade_and_the_drape():
    assert "'islanddem://{z}/{x}/{y}'" in JS and "'islandimagery://{z}/{x}/{y}'" in JS
    assert "maplibregl.addProtocol('islanddem'" in JS and "maplibregl.addProtocol('islandimagery'" in JS
    assert "'islandshade://{z}/{x}/{y}'" in JS and "maplibregl.addProtocol('islandshade'" in JS   # the hillshade has its own tiles: flat on the wall
    layers = between(JS, "layers: [", "terrain: { source: 'dem'")
    assert "id: 'mask'" not in layers and "tislandMask" not in JS                            # no paint-over: the ground itself is reshaped
    assert "bounds: dem.bounds" in JS.split("tiles: [`${location.origin}")[1][:300]          # the plain map (no lines to build a block from) is unchanged


def test_the_block_is_the_only_mode_and_a_clip_has_no_pan_limits():
    assert "Surroundings" not in JS and "snow.terrain.island" not in JS and "tislandSet" not in JS
    assert "TISL && !TSHARE ? tislandLimits" in JS


def test_the_wall_has_a_face_and_the_drape_never_reaches_the_plane():
    relief = between(JS, "async function tiImageryTile", "function tiServe")
    assert "sd[i] <= -TI_IN" in relief and "sd[i] < TI_OUT" in relief and "px[o + 3] = keep" in relief and "px[o + 3] = 0" in relief   # imagery / grey band and ramp / transparent
    assert "tiOutside(f, t)" in relief                                                       # tiles wholly off the block are never fetched


def test_a_served_tile_is_a_copy_because_the_worker_empties_what_it_is_given():
    assert ".slice(0)" in between(JS, "function tiServe", "async function tiBase")


def test_a_clip_names_the_same_few_runs_in_every_frame():
    assert re.search(r"TSHARE_NAMES = [1-6],", JS)
    assert "if (TSHARE && TSHSET) {" in JS and "TSHSET = new Set(show)" in JS
    assert "TSHLOCK = true; tlabelsLayout();" in between(JS, "async function tshareReady", "// ---------- loading")
    assert "TISL.R * 0.3" in JS


def test_a_marker_is_asked_for_its_height_again_once_the_elevation_tiles_are_loaded():
    assert "l.mk.setLngLat(l.mk.getLngLat())" in between(JS, "async function tshareSettle", "async function tshareFrame")


def test_a_clip_prints_small_names():
    m = re.search(r"body\.share \.tlabel \.tl, body\.share \.tlabel \.tl\.lift \{ font-size: (\d+(?:\.\d+)?)px;", CSS)
    assert m and float(m.group(1)) <= 9


@needs_node
def test_terrain_js_parses():
    r = subprocess.run([NODE, "--check", str(ROOT / "static" / "js" / "terrain.js")], capture_output=True, text=True)
    assert r.returncode == 0, r.stderr


def test_there_is_a_recenter_button_and_the_fence_stays_wider_than_the_screen():
    assert "b('Recenter on the resort'" in JS and "T3HOME" in JS
    limits = between(JS, "function tislandLimits", "// tile plumbing")
    assert "pad = 3 * big" in limits and "px * 1.5" in limits                      # a turned, tilted view is wider than the screen


def test_a_clip_frame_is_taken_only_when_nothing_is_still_fading():
    assert "fadeDuration: TSHARE ? 0 : 300" in JS                                  # no tile cross-fade to catch half done
    settle = between(JS, "async function tshareSettle", "async function tshareFrame")
    assert "'idle'" in settle and "l.mk.setLngLat" in settle                       # MapLibre's own "drawn, nothing pending"
    assert re.search(r"body\.share \.maplibregl-marker \{ transition: none;", CSS)  # a name is never caught mid-fade
    assert "opacityWhenCovered: TSHARE ? '1'" in JS                                 # a clip's names do not flip in and out behind ridges


def test_what_opened_is_a_bolder_version_of_its_difficulty_colour_and_the_rest_is_muted():
    assert "--new-1" not in JS + CSS and "--new-2" not in JS + CSS                  # no gold or teal any more
    layers = between(JS, "function tshareLayers", "function tshareFail")
    assert "['get', 'bold']" in layers and "['get', 'dbl']" in layers               # its own colour, the site's own line widths
    assert "'line-width': 3.2" not in layers and "4.5, 3.2" in layers
    assert "0.28" in between(JS, "const T3LINES", "function twebgl") + JS           # what was already open is muted
    assert "bold: tbold(" in JS and "const dim" not in JS


@needs_node
def test_a_bolder_colour_is_more_vivid_than_the_status_colour_it_comes_from():
    fn = between(JS, "function tbold(hex) {", "function tshareLayers")
    out = subprocess.run([NODE, "-e", fn + "\nconsole.log(JSON.stringify(['#2e9e4f', '#2f6fd0', '#1b1b1b'].map(tbold)))"], capture_output=True, text=True)
    assert out.returncode == 0, out.stderr
    green, blue, black = json.loads(out.stdout)
    spread = lambda hx: max(int(hx[i:i + 2], 16) for i in (1, 3, 5)) - min(int(hx[i:i + 2], 16) for i in (1, 3, 5))
    assert spread(green) > spread("#2e9e4f") and spread(blue) > spread("#2f6fd0")  # further from grey
    assert black == "#181818" or int(black[1:3], 16) <= 0x1b                        # a black run stays black


def test_a_clips_names_never_meet_at_any_bearing_and_the_whole_block_stays_in_frame():
    ready = between(JS, "async function tshareReady", "// ---------- loading")
    assert "TSHPROJ" in ready and "i * 30" in ready and "0.75 * RB" in ready       # 12 bearings sampled; the camera fits the block's corners
    assert "keptB" in between(JS, "function tlabelsLayout", "// ---------- share clips")
    assert "RB," in between(JS, "function tisland(geo)", "function tislandLimits")


def test_the_wall_is_flat_ground_to_the_hillshade_and_one_grey_to_the_drape():
    # the terrain mesh's wall is a whole mesh cell wide (58 m at the clip's zoom), so anything draped on it is stretched into streaks
    consts = re.search(r"let TI_IN = (\d+), TI_OUT = (\d+);", JS)
    assert consts and int(consts.group(1)) >= 117 and int(consts.group(2)) >= 117        # the bands cover a whole zoom-11 mesh cell (117 m) each way
    shade = between(JS, "async function tiShadeTile", "async function tiImageryTile")
    assert "sd[i] > -TI_IN || tiNear(dh[i]) < 0.999 ? TI.base : h[i]" in shade                                    # flat from inside the edge outwards
    assert "id: 'shade', type: 'hillshade', source: 'dem2'" in JS


@needs_node
def test_the_signed_distance_is_negative_inside_zero_on_the_edge_and_metres_outside():
    out = run_node("""
      const f = tiBlock([[[-106.0, 39.8], [-105.9, 39.9]]]);
      const [w, s, e, n] = f.rect, mid = [(w + e) / 2, (s + n) / 2], k = f.k;
      console.log(JSON.stringify({ inside: f.sd(mid[0], mid[1]), edge: f.sd(w, mid[1]), out100: f.sd(w - 100 / (111320 * k), mid[1]), corner: f.sd(w - 30 / (111320 * k), s - 40 / 110574),
        outer: f.bbox[0] < w - 79 / (111320 * k) }));""")
    assert out["inside"] < -1000 and abs(out["edge"]) < 0.01 and abs(out["out100"] - 100) < 0.5 and abs(out["corner"] - 50) < 0.5 and out["outer"]


def test_the_block_has_no_sky_or_fog_a_clip_prints_lift_names_only_and_the_camera_is_fitted_to_the_block():
    style_tail = between(JS, "terrain: { source: 'dem', exaggeration", "  T3.on('error'")
    assert "...(TI ? {} : { sky:" in style_tail                                    # fog melted the block's far side into the white page
    layout = between(JS, "function tlabelsLayout", "// ---------- share clips")
    assert "l.p.kind !== 'lift' || !st || st.status !== 'open' || !TFRESH.has(l.p.id)" in layout   # no run names in a clip; a lift is named only if it opened in the clip's windows
    ready = between(JS, "async function tshareReady", "// ---------- loading")
    assert "const look = async" in ready and ready.count("await tshareSettle()") >= 2   # fitted with heights loaded at every look
    assert "Recent openings" in ready and "What opened" not in ready


@needs_node
def test_ground_far_from_every_run_and_lift_is_flat_even_between_two_parts_of_the_resort():
    # Copper's rectangle takes in a mountain across I-70 and a gap between its west and east runs: heights fade out with distance from the nearest line
    out = run_node("""
      const west = [[-106.00, 39.00], [-106.00, 39.01]], east = [[-105.98, 39.00], [-105.98, 39.01]];   // two lines about 1.7 km apart
      const f = tiBlock([west, east]), k = f.k, m = (d) => d / 111320 / k;
      const onLine = f.dh(-106.00, 39.005), side100 = f.dh(-106.00 + m(100), 39.005), mid = f.dh(-105.99, 39.005), north150 = f.dh(-106.00, 39.01 + 150 / 110574);
      console.log(JSON.stringify({ onLine, side100, mid, north150, near: [tiNear(0), tiNear(TI_KEEP), tiNear(TI_KEEP + TI_FADE), tiNear(5000)] }));""")
    assert out["onLine"] < 25 and abs(out["side100"] - 100) < 25 and out["mid"] > 700        # the middle of the gap is far from both: flat, not filled in
    assert abs(out["north150"] - 150) < 25                                                    # the grid covers the block, margin included
    assert out["near"][0] == 1 and out["near"][1] == 1 and out["near"][2] == 0 and out["near"][3] == 0


@needs_node
def test_a_clips_block_is_built_from_the_main_body_of_runs_not_from_outliers():
    out = run_node("""
      const line = (x0, y0, x1, y1) => ({ geometry: { type: 'LineString', coordinates: [[x0, y0], [x1, y1]] } });
      const main = [line(-106.00, 39.00, -106.00, 39.01), line(-106.00, 39.01, -105.995, 39.012), line(-105.995, 39.012, -105.99, 39.014)];   // joined end to end
      const far = [line(-106.04, 39.00, -106.04, 39.003), line(-105.95, 39.02, -105.95, 39.021)];                                             // 3 km and 5 km away, alone
      const got = tiCore([...far.slice(0, 1), ...main, ...far.slice(1)]);
      console.log(JSON.stringify({ n: got.length, same: main.every((f) => got.includes(f)) }));""")
    assert out["n"] == 3 and out["same"]
    assert "tiCore(geo0.features)" in between(JS, "async function tload3d", "const body = clear")   # clips only: the page keeps every run


@needs_node
def test_a_baked_hillshade_is_flat_on_flat_ground_lit_on_north_west_slopes_and_dark_on_south_east_ones():
    out = run_node("""
      const ramp = (f) => { const h = new Float32Array(65536); for (let r = 0; r < 256; r++) for (let c = 0; c < 256; c++) h[r * 256 + c] = f(c, 255 - r); return h; };   // x east, y north
      const flat = tiHill(ramp(() => 100), 10, 1.5), nw = tiHill(ramp((x, y) => 100 + 1 * x - 1 * y), 10, 1.5), se = tiHill(ramp((x, y) => 100 - 1 * x + 1 * y), 10, 1.5);   // nw: falls to the north and west, faces north-west
      console.log(JSON.stringify({ flat: flat[128 * 256 + 128], nw: nw[128 * 256 + 128], se: se[128 * 256 + 128] }));""")
    assert abs(out["flat"] - 0.7071) < 1e-3 and out["nw"] > out["flat"] > out["se"]


def test_a_clip_bakes_its_shading_into_the_photo_and_has_no_hillshade_layer():
    assert "if (TSHARE) {" in between(JS, "async function tiImageryTile", "function tiServe") and "tiHill(h," in between(JS, "async function tiImageryTile", "function tiServe")
    assert "...(TSHARE ? [] : [{ id: 'shade', type: 'hillshade'" in JS


def test_a_clips_grey_band_has_no_outer_slab_or_streaky_ramp_and_no_view_outlines_the_block():
    load = between(JS, "async function tload3d", "const body = clear")
    assert "if (TSHARE) TI_OUT = TI_WALL + 10;" in load and "TSHARE_MESH" not in JS            # the outer half of the grey band is cut back before the block is built (a forced single mesh level breaks MapLibre's terrain: tried)
    assert "t3-rim" not in JS and "t3-foot" not in JS and "tiRim" not in JS                     # no outline round the block, on any view (the owner asked for it gone)
    assert "px[o] = 207; px[o + 1] = 207; px[o + 2] = 202; px[o + 3] = keep; }   // the whole ramp" in between(JS, "async function tiImageryTile", "function tiServe")


@needs_node
def test_holes_and_narrow_bays_inside_the_resort_are_filled_but_a_wide_open_bay_is_not():
    # "far from every run is flat" must not open a hole in the middle of the mountain: ground walled in by the resort counts as resort
    out = run_node("""
      const k = Math.cos(39 * RAD), at = (x, y) => [-106 + x / (111320 * k), 39 + y / 110574];        // metres east and north of a corner
      const seg = (a, b) => [at(...a), at(...b)];
      const ring = (...top) => [seg([0, 0], [1600, 0]), seg([1600, 0], [1600, 1600]), seg([0, 0], [0, 1600]), ...top.map(([a, b]) => seg([a, 1600], [b, 1600]))];   // a 1.6 km square; its top side is given
      const centre = (lines) => tiBlock(lines).dh(...at(800, 800));                                    // 800 m from every side: flat under the old rule
      console.log(JSON.stringify({ closed: centre(ring([0, 1600])), mouth800: centre(ring([0, 400], [1200, 1600])), mouth1400: centre(ring([0, 100], [1500, 1600])),
        keep: TI_KEEP, close: TI_CLOSE, south150: tiBlock(ring([0, 1600])).dh(...at(800, -150)) }));""")
    keep = out["keep"]
    assert out["close"] == 300 and keep == 250
    assert out["closed"] <= keep                                 # a ring: its middle is resort (it used to be 800 m from a line, so flat)
    assert out["mouth800"] <= keep                               # an 800 m mouth: the 250 m margins leave 300 m, narrower than twice TI_CLOSE, so it is closed and filled
    assert out["mouth1400"] > keep                               # a 1.4 km mouth is open to the outside: the middle stays flat
    assert 100 < out["south150"] < 160                           # ground beyond the resort is unchanged: its distance from the nearest line


def test_every_layer_of_the_block_follows_the_resorts_outline_not_just_the_rectangle():
    assert "tiNear(d[i])" in between(JS, "function tiWeights", "function tiBlend")                       # the mesh
    assert "tiNear(dh[i])" in between(JS, "async function tiShadeTile", "async function tiImageryTile")  # the hillshade is flat off the resort too
    relief = between(JS, "async function tiImageryTile", "function tiServe")
    assert "tiNear(dh[i])" in relief and "far >= TI_KEEP + TI_FADE" in relief   # the drape fades, and a tile wholly off the resort is never fetched


def test_a_clips_camera_is_one_circle_one_zoom_one_pitch_and_one_look_at_point():
    # an earlier version fitted a zoom and a look-at offset per bearing (an "oval"): the picture wobbled in and out all round the lap
    ready = between(JS, "async function tshareReady", "// ---------- loading")
    frame = between(JS, "async function tshareFrame", "async function tshareReady")
    assert "TSHTRACK" not in JS and "tshAt" not in JS and "tshSmooth" not in JS
    assert "TSHCAM = { center: base, zoom }" in ready and "i < 120" in ready          # one zoom, fitted for the worst bearing, the lap then checked every 3 degrees
    assert "zz = Math.min(zz, await largest(" in ready
    assert "const c = tshLook()" in frame and "bearing, pitch: o.pitch ?? TSHARE_PITCH" in frame   # only the bearing changes from frame to frame
    assert re.search(r"TSHARE_PITCH = 62", JS) and "zoom += TSHARE_CLOSER;" in ready


def test_only_a_404_means_a_tile_is_missing_and_a_failed_tile_is_never_kept():
    # a busy server or dropped connection used to read as "outside the rings": the tile became coarse or flat and was cached that way
    assert "if (r.ok || r.status === 404) return r;" in between(JS, "async function tiGet", "function tiHeights")
    heights = between(JS, "function tiHeights", "function tiFlat")
    assert "await tiGet(" in heights and "TI.raw.delete(key)" in heights and "await fetch(" not in heights
    assert "await tiGet(IMAGERY" in between(JS, "async function tiImageryTile", "function tiServe")
    assert "TSHERR++" in between(JS, "async function tshareSettle", "function tshLook")                # a draw that never went idle is reported
    assert "window.__share.errors" in JS and "window.__share.errors" in (ROOT / "scripts" / "make_share.py").read_text(encoding="utf-8")


# ---- aerial imagery with snow painted on by elevation ----
@needs_node
def test_snow_comes_in_above_the_snowline_and_not_on_steep_faces():
    out = run_node("""
      const lat = 39, line = tiSnowline(lat), a = (h, deg) => tiSnowAlpha(h, deg, lat);
      console.log(JSON.stringify({ line, below: a(line - TI_SNOW_BAND - 1, 0), at: a(line, 0), above: a(line + TI_SNOW_BAND + 1, 0),
        steep: a(line + 800, 60), edge: a(line + 800, (TI_SNOW_FLAT_DEG + TI_SNOW_ROCK_DEG) / 2),
        north: tiSnowline(46), south: tiSnowline(37.6), clamp: [tiSnowline(80), tiSnowline(-80)] }));""")
    assert out["line"] == 3300
    assert out["below"] == 0 and out["steep"] == 0                                        # a low slope or a cliff keeps the photo
    assert abs(out["at"] - 0.45) < 1e-9 and abs(out["above"] - 0.9) < 1e-9 and 0 < out["edge"] < 0.9
    assert out["south"] > out["line"] > out["north"]                                      # higher in the south
    assert out["clamp"] == [2600, 3600]


@needs_node
def test_slope_of_a_plane_and_a_flat_tile():
    out = run_node("""
      const flat = new Float32Array(65536), ramp = new Float32Array(65536);
      for (let r = 0; r < 256; r++) for (let c = 0; c < 256; c++) ramp[r * 256 + c] = c * 10;      // 10 m rise per pixel eastwards
      const f = tiSlopeDeg(flat, 10), p = tiSlopeDeg(ramp, 10);
      console.log(JSON.stringify({ flat: f[1234], plane: [p[1234], p[256 * 7], p[256 * 7 + 255]], mix: (() => { const px = [10, 20, 30, 255]; tiMix(px, 0, 0.5); return px; })() }));""")
    assert out["flat"] == 0
    assert all(abs(v - 45) < 1e-4 for v in out["plane"])                                  # 10 m over 10 m, edges included
    assert out["mix"] == [126, 133, 139, 255]                                             # halfway to snow white, alpha untouched


def test_the_drape_is_aerial_imagery_with_snow_and_never_asks_for_a_file_the_elevation_does_not_have():
    assert "basemap.nationalmap.gov/arcgis/rest/services/USGSImageryOnly/MapServer/tile/{z}/{y}/{x}" in JS
    tile = between(JS, "async function tiImageryTile", "function tiServe")
    assert "tiHeightsAt(z, x, y)" in tile and "tiSnowAlpha(" in tile and "tiMix(" in tile and "tiSlopeDeg(" in tile
    assert tile.index("tiMix(") < tile.index("px[o] = 207")                               # snow first, then the wall's grey band overwrites its own pixels
    at = between(JS, "async function tiHeightsAt", "function tiFlat")
    assert "TI.maxzoom" in at and "tiUpsample(p, k" in at                                 # z15 and z16 come from the z14 file
    assert "maxzoom: dem.maxzoom" in JS
    layers = between(JS, "layers: [", "terrain: { source: 'dem'")
    assert "id: 'imagery'" in layers and "id: 'relief'" not in layers and "World_Hillshade" not in layers
    assert layers.index("id: 'imagery'") < layers.index("id: 'shade'")                    # the DEM hillshade stays on top of the photo


def test_the_credits_say_the_snow_is_not_observed():
    assert "snow is shown by elevation, not observed" in JS
    assert "not observed" in (ROOT / "app" / "sharetext.py").read_text(encoding="utf-8")


def test_the_photo_is_muted_and_open_lines_have_a_pale_casing():
    assert re.search(r"const T3_IMG = \{ saturation: -0\.\d+, contrast: -?0\.\d+, lift: 0\.\d+ \};", JS)
    layers = between(JS, "layers: [", "terrain: { source: 'dem'")
    assert "'raster-brightness-min': T3_IMG.lift" in layers and "'raster-saturation': T3_IMG.saturation" in layers
    assert layers.index("t3-case-") < layers.index("id: `t3-${c}`")                       # casings sit under the lines
    for c in ("open", "lift-open"):
        assert f"'{c}'" in between(JS, "const T3CASED =", "function twebgl")


def test_an_open_run_gets_a_snow_swath_sized_in_ground_metres_under_its_line():
    layers = between(JS, "layers: [", "terrain: { source: 'dem'")
    swath = between(layers, "id: 't3-snow'", "...T3CASED")
    assert "['==', ['get', 'cls'], 'open']" in swath and "lift" not in swath             # open trails only, never lifts or closed runs
    assert layers.index("id: 't3-snow'") < layers.index("t3-case-") < layers.index("id: `t3-${c}`")   # photo, swath, casing, line
    out = subprocess.run([NODE, "-e", "const RAD = Math.PI / 180;" + between(JS, "const T3_SWATH", "const T3PITCH") + "console.log(JSON.stringify([t3Swath(40), t3Swath(40, 100)]));"],
                         capture_output=True, text=True, check=True).stdout if NODE else None
    if out:
        a, b = json.loads(out)
        assert a[0] == "interpolate" and abs(b[-1] / a[-1] - 2) < 1e-9 and a[4] >= 9 and a[-1] > a[4]   # twice the metres, twice the pixels when zoomed in; never thinner than the floor zoomed out
