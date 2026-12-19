"""Build the daily "what's open" video for X and Facebook. Nothing is posted and no caption is written.

    python -m pip install -r requirements-share.txt     # playwright (drives the Edge or Chrome already installed), ffmpeg, pillow
    python scripts/make_daily_post.py --base https://your.site.example --open            # the Ikon resorts
    python scripts/make_daily_post.py --base https://your.site.example --pass epic --open

It reads only a running site's public API and pages (`--base`) and this repo's map data, so it needs no keys. The one result is
`share_out/daily/<day>/daily_<pass>.mp4` (git-ignored), 1080 x 1350: the cover (a lift ticket per resort swaying from a jacket
zipper, most open first; app/dailycover.py), then down the jacket to each resort's ticket in the same order, hopping in from
alternate sides with its 3D map turning once on it (make_share.py's capture with the page round the mountain made see-through; daily_frames.py puts the picture together). With
more tickets than fit one frame (five or more resorts) the cover scrolls down the zipper.

Exit codes: 0 made, 2 could not start, 4 no earlier day stored to compare with, 5 the status is not fit to post (not today, old,
lifts not polled; `--force` overrides), 6 the page could not draw the 3D map, 7 the status could not be read."""
from __future__ import annotations

import argparse
import base64
import os
import re
import sys
import tempfile
import time
import urllib.error
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))

import camera_plan                           # noqa: E402
import make_share as ms                      # noqa: E402  (the capture of the 3D map is the share clips' own)
from app import dailycover, dailypost        # noqa: E402

EXIT_NOT_FIT, EXIT_NO_DATA = 5, 7
WIDTH, HEIGHT = 1080, 1350                   # 4:5
VIDEO = "daily_{}.mp4"                       # by pass, so one does not overwrite the other
FONT_DIR = ROOT / "scripts" / "daily_post_fonts"
FONTS = (("Barlow", 600, "BarlowCondensed-SemiBold.ttf"), ("Barlow", 800, "BarlowCondensed-ExtraBold.ttf"))
SCROLL_HOLD_S, SCROLL_PX_S = 2.0, 140        # a long cover rests, rolls down at this many CSS pixels a second (on average), rests
DPR = 2.6                                    # device pixels per CSS pixel of the captured mountain, which is shown larger than it is drawn
# everything round the mountain on the share page is made see-through: its own title and legend are replaced by the resort's ticket.
# No names on the map (an outside reviewer found the lift names confusing)
CLEAR_CSS = ("html,body,main,#body,.terrain-wrap,#terrain-map,.maplibregl-map{background:transparent!important;border:0!important;"
             "box-shadow:none!important}.sh-top,.sh-legend,.sh-credit,header,footer,nav,.appbar{visibility:hidden!important}"
             ".tlabel{display:none!important}")
WALL = "#d6d7d2"                             # the grey of the block's side
SKIRT = 250                                  # metres (after the map's height stretch) a terrain tile's edge hangs down
LIFT_SHUT = "#8c9a98"                        # closed lifts are grey: open ones are red, light or bright (app/dailycover.py)
# the background is turned off; "on hold" is drawn as "expected"; an open lift is bright red if it opened in the windows; a run
# that opened in them lies on a steady white band (a flashing one made every line redraw on every frame: owner, render time)
CLEAR_JS = f"""() => {{
  const map = window.__T3(), say = (layer, key, value) => {{ if (map.getLayer(layer)) map.setPaintProperty(layer, key, value); }};
  say('bg', 'background-opacity', 0);
  // the map library hangs a "skirt" some 2 km deep under every terrain tile edge to hide seams; on a free-standing block that
  // shows as long spikes and patches of smeared run lines under the hill. A shallow one still covers the seams (none at all left
  // slits across the mountain). Set on the type: the page rebuilds the terrain every frame
  if (map.terrain) Object.getPrototypeOf(map.terrain).getMeshFrameDelta = () => {SKIRT};
  for (const layer of ['t3-wait', 't3-lift-wait']) {{
    say(layer, 'line-color', window.__TC().scheduled); say(layer, 'line-width', 3.5); say(layer, 'line-opacity', 1);
  }}
  say('t3-lift-open', 'line-color', ['case', ['==', ['get', 'dim'], 1], '{dailycover.OPEN_LIFT}', '{dailycover.NEW_LIFT}']);
  say('t3-lift-open', 'line-opacity', 1);
  say('t3-lift-closed', 'line-color', '{LIFT_SHUT}');
  for (const [id, color, width] of [['daily-new-edge', '{dailycover.NEW_EDGE}', 12], ['daily-new', '#ffffff', 9]]) {{
    map.addLayer({{ id, type: 'line', source: 'trails', filter: ['all', ['==', ['get', 'cls'], 'open'], ['!=', ['get', 'fresh'], '']],
      layout: {{ 'line-cap': 'round', 'line-join': 'round' }},
      paint: {{ 'line-color': color, 'line-width': ['case', ['==', ['get', 'dbl'], 1], width + 1.5, width] }} }}, 't3-open');
  }}
  const turn = window.__share.frame, home = window.__share.info.bearing;
  const view = window.__view || {{ front: home, half: null }};      // how the camera moves (scripts/camera_plan.py)
  window.__share.frame = (bearing, options) => {{
    const lap = (bearing - home) / 360;                             // where in the loop: the page is asked for one plain turn
    const at = view.half ? view.front + view.half * Math.sin(2 * Math.PI * lap) : view.front + 360 * lap;
    return turn(at, options);
  }};
}}"""


def twin(i: int, frames: int) -> int:
    """The first frame of a swinging lap with the camera where it is at frame `i`. The swing is a sine, so it passes every angle
    twice, and nothing on the map moves by itself: only one of the two has to be taken."""
    return min(i, (frames // 2 - i) % frames) if frames % 2 == 0 else i


# A floor under the block. The map's mesh leaves its grey wall ragged (it stops partway down). So each frame gets a plain wall from the edge of the drawn ground down to base height, behind the map (it shows
# only through the gaps), and everything lower than the lowest point of that base outline is cut off.
FLOOR_JS = """() => {
  const map = window.__T3(), ti = window.__TI();
  if (!ti.field) return;
  const { rect, k, sd, dh } = ti.field, STEP = 25, BIN = 4, INSETS = [0, 60, 130], dx = STEP / (111320 * k), dy = STEP / 110574;
  const west = rect[0] - ti.out / (111320 * k), south = rect[1] - ti.out / 110574;
  const nx = Math.ceil((rect[2] - rect[0] + 2 * (rect[0] - west)) / dx) + 1, ny = Math.ceil((rect[3] - rect[1] + 2 * (rect[1] - south)) / dy) + 1;
  const solid = (i, j) => { const x = west + i * dx, y = south + j * dy; return i >= 0 && j >= 0 && i < nx && j < ny && sd(x, y) <= ti.out && dh(x, y) <= ti.reach; };
  const at = (p, height) => map.transform.locationToScreenPoint(p, { getElevationForLngLat: () => height });
  const ground = (p) => Math.max(ti.base, map.terrain.getElevationForLngLat({ lng: p[0], lat: p[1], wrap() { return this; } }, map.transform));
  const outline = () => {                                // the sides of the grid cells round the drawn ground, each with its wall tops
    const sides = [], add = (from, to, ix, iy) => sides.push([from, to, INSETS.map((inset) =>   // a top is on the surface a little way in,
      [from, to].map((p) => [p[0] + (ix * inset) / (111320 * k), p[1] + (iy * inset) / 110574]).map((p) => [p, ground(p)]))]);   // so it meets the drawn edge and stays inside the hill
    for (let j = 0; j < ny; j++) for (let i = 0; i < nx; i++) {
      if (!solid(i, j)) continue;
      const x0 = west + (i - 0.5) * dx, x1 = x0 + dx, y0 = south + (j - 0.5) * dy, y1 = y0 + dy;
      if (!solid(i - 1, j)) add([x0, y0], [x0, y1], 1, 0);
      if (!solid(i + 1, j)) add([x1, y0], [x1, y1], -1, 0);
      if (!solid(i, j - 1)) add([x0, y0], [x1, y0], 0, 1);
      if (!solid(i, j + 1)) add([x0, y1], [x1, y1], 0, -1);
    }
    return sides;
  };
  let edge = null;                                       // found once, on the first frame: only the camera turns after that
  const box = map.getContainer(), wall = document.createElement('canvas'), ratio = window.devicePixelRatio;
  wall.width = box.clientWidth * ratio; wall.height = box.clientHeight * ratio;
  wall.style.cssText = `position:absolute;left:0;top:0;width:${box.clientWidth}px;height:${box.clientHeight}px;z-index:-1`;
  box.prepend(wall);
  const draw = () => {
    const wide = box.clientWidth, low = new Array(Math.ceil(wide / BIN)).fill(null), pen = wall.getContext('2d');
    pen.setTransform(ratio, 0, 0, ratio, 0, 0); pen.clearRect(0, 0, wide, box.clientHeight);
    pen.fillStyle = pen.strokeStyle = '__WALL__'; pen.lineWidth = 0.8;
    pen.beginPath();                                     // one shape for the whole wall, painted once
    for (const [from, to, tops] of edge || (edge = outline())) {
      const a = at(from, ti.base), b = at(to, ti.base);
      for (const [top0, top1] of tops) {
        const c = at(...top0), d = at(...top1);
        // every piece is wound the same way, or two that overlap would cancel each other out of the one fill
        const ring = (d.x - a.x) * (c.y - b.y) - (c.x - b.x) * (d.y - a.y) > 0 ? [a, b, d, c] : [a, c, d, b];
        pen.moveTo(ring[0].x, ring[0].y); for (let n = 1; n < 4; n++) pen.lineTo(ring[n].x, ring[n].y); pen.closePath();
      }
      for (const q of [a, b]) {
        const col = Math.min(low.length - 1, Math.max(0, Math.floor(q.x / BIN)));
        if (low[col] === null || q.y > low[col]) low[col] = q.y;
      }
    }
    pen.fill(); pen.stroke();
    const seen = low.map((y, c) => [c, y]).filter((p) => p[1] !== null);
    if (!seen.length) return;
    const floor = low.map((y, c) => {                    // columns the outline skips, and those past its ends, follow their neighbours
      if (y !== null) return y;
      const a = seen.filter((p) => p[0] < c).pop(), b = seen.find((p) => p[0] > c);
      return a && b ? a[1] + ((b[1] - a[1]) * (c - a[0])) / (b[0] - a[0]) : (a || b)[1];
    });
    const line = [[0, floor[0]], ...floor.map((y, c) => [(c + 0.5) * BIN, y]), [wide, floor[floor.length - 1]]];
    box.style.clipPath = `polygon(0px 0px, ${wide}px 0px, ${line.reverse().map(([x, y]) => `${x.toFixed(1)}px ${(y + 1).toFixed(1)}px`).join(', ')})`;
  };
  const turn = window.__share.frame;
  window.__share.frame = async (bearing, options) => { const out = await turn(bearing, options); draw(); return out; };
}""".replace("__WALL__", WALL)
# added to the page's own script: the map, the colours it draws scheduled and held lines in (the ticket's key uses them), the
# block's shape and base height (for the floor), and a lower base: the page puts it above the lowest 5% of the resort, and the floor
# would cut those low village runs off
HANDLES_JS = ("\nwindow.__T3 = () => T3;\nwindow.__TC = () => ({ scheduled: SCHED, hold: WAIT });\n"
              "window.__TI = () => (TI ? { field: TI.field, base: TI.base * T3EXAG, out: TI_OUT, reach: TI_KEEP + TI_FADE } : {});\n"
              "{ const pick = tiPercentile; tiPercentile = (a, p) => pick(a, p === 0.05 ? 0 : p); }\n"
              # the page's wait for a finished frame also places its names, which the video hides: the same wait without that step
              "tshareSettle = async () => {\n"
              "  const idle = () => new Promise((ok) => { const t = setTimeout(() => { TSHERR++; ok(); }, 20000);"
              " T3.once('idle', () => { clearTimeout(t); ok(); }); T3.triggerRepaint(); });\n"
              "  await idle();\n  T3.setTerrain({ source: 'dem', exaggeration: T3EXAG });\n  await idle();\n};\n")
LAP_FRAMES = 216                             # one swing or turn; with the 0.8 s hop, 8 s a resort at 30 fps
MAP_TRIES = 3                                # the 3D map now and then fails to draw on a busy machine: don't lose the video to it


def scroll_seconds(height: int) -> float:
    return SCROLL_HOLD_S * 2 + max(3.0, (height - dailycover.FRAME) / SCROLL_PX_S)


def _keep_the_map(route) -> None:
    """The page's script with two lines added that hand out the map (to turn its background layer off) and its line colours."""
    response = route.fetch()
    route.fulfill(response=response, body=response.text() + HANDLES_JS)


def open_the_map(page) -> None:
    page.route("**/static/js/terrain.js*", _keep_the_map)


def clear_the_page(page) -> None:
    page.add_style_tag(content=CLEAR_CSS)
    page.evaluate(CLEAR_JS)
    page.evaluate(FLOOR_JS)


def read_rows(base: str, resorts: list[str]) -> tuple[list[dict], dict[str, dict]]:
    """Each resort's numbers, and what the drawing of its mountain needs."""
    rows, art = [], {}
    for rid in resorts:
        root = f"{base}/api/terrain/{rid}"
        changes, view = ms.fetch_json(f"{root}/changes"), ms.fetch_json(root)
        rows.append(dailypost.resort_row(rid, changes, ms.fetch_json(f"{root}/history?days=3"), view))
        art[rid] = dailypost.art_inputs(changes, view)
    return rows, art


def draw_mountains(base: str, ranked: list[dict], inputs: dict[str, dict]) -> dict[str, bytes]:
    """A PNG of each resort's ground with its open runs, turned like the resort's own trail map."""
    import ticket_art
    bearings = {r["id"]: r.get("bearing") or 0 for r in ms.fetch_json(f"{base}/api/terrain").get("resorts", [])}
    return {r["id"]: ticket_art.render(ROOT, r["id"], bearing=bearings.get(r["id"], 0), w=dailycover.ART_W, h=dailycover.ART_H,
                                       side=dailycover.wall(r["id"]), **inputs[r["id"]]) for r in ranked}


def load_fonts() -> list[tuple[str, int, str]]:
    return [(family, weight, base64.b64encode((FONT_DIR / name).read_bytes()).decode("ascii")) for family, weight, name in FONTS]


def shoot_cover(markup: str, band: str, height: int, stage: Path, browser_name: str, frames: int, fps: int) -> list[Path]:
    """The cover photographed two device pixels to one. One frame tall: `frames` pictures with the tickets swaying. Taller: the
    whole page once, and `band.png`, the title that stays put while the video scrolls. Returns the cover's pictures."""
    from playwright.sync_api import sync_playwright
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True, **({} if browser_name == "chromium" else {"channel": browser_name}))
        try:
            page = browser.new_context(viewport={"width": dailycover.W, "height": dailycover.FRAME}, device_scale_factor=2).new_page()

            def load(content, tall):
                page.set_viewport_size({"width": dailycover.W, "height": tall})
                page.set_content(content, wait_until="load")
                page.evaluate("() => document.fonts.ready.then(() => true)")

            def take(name):
                page.screenshot(path=str(stage / name), type="png")
                return stage / name

            if height > dailycover.FRAME:
                load(band, dailycover.HEAD)
                take("band.png")
                load(markup, height)
                return [take("cover.png")]
            load(markup, height)
            shots = []
            for i in range(frames):
                page.evaluate(dailycover.SWAY_JS, i / fps)
                shots.append(take(f"cover{i:03d}.png"))
            return shots
        finally:
            browser.close()


def shoot_layers(layers: dict[str, str], stage: Path, browser_name: str) -> None:
    """Each page of `layers` (file name -> HTML) as a see-through PNG of one frame."""
    from playwright.sync_api import sync_playwright
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True, **({} if browser_name == "chromium" else {"channel": browser_name}))
        try:
            page = browser.new_context(viewport={"width": dailycover.W, "height": dailycover.FRAME}, device_scale_factor=2).new_page()
            for name, content in layers.items():
                page.set_content(content, wait_until="load")
                page.evaluate("() => document.fonts.ready.then(() => true)")
                page.screenshot(path=str(stage / name), type="png", omit_background=True)
        finally:
            browser.close()


def camera_views(base: str, ranked: list[dict]) -> dict[str, dict]:
    """How the camera moves round each resort: the front it faces, and how far it swings to each side (None: all the way round)."""
    published = {r["id"]: r.get("bearing") or 0 for r in ms.fetch_json(f"{base}/api/terrain").get("resorts", [])}
    views = {}
    for row in ranked:
        front, half, hidden = camera_plan.plan_resort(ROOT, row["id"], published.get(row["id"], 0))
        print(f"  {row['name']}: {'swings side to side' if half else 'full turn'} ({hidden:.0%} of its run length is hidden from the front)")
        views[row["id"]] = {"front": front, "half": half}
    return views


def capture_mountains(a, ranked: list[dict], frames_root: Path, views: dict | None = None) -> list[tuple[dict, list[Path]]]:
    """For each resort in the order the tickets hang: one see-through picture of the moving mountain per frame, and the map's own
    colours for scheduled and held lines."""
    out = []
    for i, row in enumerate(ranked):
        started = time.time()
        view = (views or {}).get(row["id"])
        shot = SimpleNamespace(base=a.base, resort=row["id"], size=WIDTH, height=HEIGHT, frames=a.frames, browser=a.browser,
                               software=a.software, dpr=DPR, transparent=True, quick=True,
                               twin=(lambda i: twin(i, a.frames)) if view and view["half"] else None)
        frames = frames_root / f"r{i:02d}"
        frames.mkdir()
        colours: dict = {}

        def ready(page, found=colours, view=view):
            if view:
                page.evaluate("v => { window.__view = v; }", view)
            clear_the_page(page)
            found.update(page.evaluate("() => window.__TC()") or {})

        for attempt in range(1, MAP_TRIES + 1):
            try:
                ms.capture(shot, frames, on_ready=ready, on_page=open_the_map)
                break
            except SystemExit as e:
                if attempt == MAP_TRIES or not str(e).startswith(str(ms.EXIT_NO_3D)):
                    raise
                print(f"  {row['name']}: {e}. Trying again")
        print(f"  {row['name']}: mountain captured in {time.time() - started:.0f} s")
        out.append((colours, sorted(frames.glob("f*.png"))))
    return out


def make_video(a, ranked: list[dict], inputs: dict, fonts: list, covers: list[Path], height: int, stage: Path, frames_root: Path,
               ffmpeg: str) -> None:
    """The video in `stage`, from the photographed cover and the captured mountains."""
    import daily_frames
    taken = capture_mountains(a, ranked, frames_root, camera_views(a.base, ranked))
    state = dailycover.STATES.get(ranked[0]["id"], "CO")
    pass_name = dailypost.PASSES[a.ski_pass][0]
    layers = {"back.png": dailycover.backdrop_html(fonts, state), "foot.png": dailycover.backdrop_html(fonts, state, hem=True)}
    for i, (row, (colours, _)) in enumerate(zip(ranked, taken)):
        statuses = set(inputs[row["id"]]["status"].values())
        layers[f"under{i:02d}.png"], layers[f"over{i:02d}.png"] = dailycover.ticket_layers(row, fonts, statuses, colours, pass_name)
    shoot_layers(layers, stage, a.browser)
    resorts = []
    for i, (row, (_, frames)) in enumerate(zip(ranked, taken)):
        resorts.append(daily_frames.Resort(stage / f"under{i:02d}.png", stage / f"over{i:02d}.png", frames))
    cover = daily_frames.cover_frames(covers, stage / "band.png", SCROLL_HOLD_S, scroll_seconds(height) - SCROLL_HOLD_S * 2, a.fps)
    print("putting the video together")
    screens = (stage / "back.png", stage / "foot.png")
    daily_frames.encode(ffmpeg, daily_frames.timeline(cover, screens, resorts, a.fps), a.fps, str(stage / VIDEO.format(a.ski_pass)))


def parse(argv: list[str] | None = None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--base", required=True, help="the site to read (the hosted site, or a scratch server of this repo)")
    ap.add_argument("--pass", dest="ski_pass", choices=sorted(dailypost.PASSES), default="ikon", help="which pass's resorts")
    ap.add_argument("--resorts", help="resort ids, comma separated (instead of the pass's own)")
    ap.add_argument("--out", default="share_out/daily", help="folder for the results")
    ap.add_argument("--frames", type=int, default=LAP_FRAMES, help="frames in one lap")
    ap.add_argument("--fps", type=int, default=30, help="frames a second")
    ap.add_argument("--hold", type=float, default=2.0, help="seconds a one-frame cover is held before the first mountain")
    ap.add_argument("--browser", default="msedge", help="msedge, chrome, or chromium (Playwright's own download)")
    ap.add_argument("--tz", default="America/Denver", help="the resorts' clock, for 'is the newest day today'")
    ap.add_argument("--force", action="store_true", help="build even when the status is old or not from today")
    ap.add_argument("--software", action="store_true", help="render with software WebGL instead of the GPU (slow)")
    ap.add_argument("--open", action="store_true", help="play the video when done")
    a = ap.parse_args(argv)
    a.base = a.base.rstrip("/")
    a.resorts = list(dailypost.PASSES[a.ski_pass][1]) if a.resorts is None else [r for r in a.resorts.split(",") if r]
    return a


def place(built: Path, out: Path) -> Path:
    """Move the finished video in. Windows locks an old one that a player has open: keep both."""
    for n in range(1, 10):
        target = out / (built.name if n == 1 else f"{built.stem}_{n}{built.suffix}")
        try:
            os.replace(built, target)
            return target
        except PermissionError:
            if n == 9:
                raise


def main(argv: list[str] | None = None) -> int:
    a = parse(argv)
    bad = not re.match(r"^https?://", a.base) or not a.resorts or len(set(a.resorts)) != len(a.resorts) or not all(ms.RESORT_RE.match(r) for r in a.resorts)
    if bad or a.frames < 24 or a.fps < 6 or a.hold <= 0:
        print("bad argument: --base http(s), --resorts distinct plain ids, --frames at least 24, --fps at least 6, --hold above 0")
        return ms.EXIT_START

    started = time.time()
    try:
        rows, inputs = read_rows(a.base, a.resorts)
    except (urllib.error.URLError, RuntimeError, KeyError, ValueError) as e:
        print(f"not building the video: the terrain status could not be read ({e})")
        return EXIT_NO_DATA
    today = datetime.now(ZoneInfo(a.tz)).strftime("%Y-%m-%d")
    problems = dailypost.check(rows, today, time.time())
    for why, forcible in problems:
        print(f"{'ignored (--force)' if forcible and a.force else 'problem'}: {why}")
    stops = [p for p in problems if not (p[1] and a.force)]
    if stops:
        print("not building the video" + (" (--force builds it anyway)" if all(f for _, f in stops) else ""))
        return ms.EXIT_NO_HISTORY if any("no earlier day" in why for why, _ in stops) else EXIT_NOT_FIT

    ranked = dailypost.rank(rows)
    day = ranked[0]["day"]
    if not re.match(r"^\d{4}-\d{2}-\d{2}$", day or ""):                  # it names a folder and comes from the site
        print(f"not building the video: the stored day is not a date ({day!r})")
        return EXIT_NO_DATA
    out = Path(a.out) / day
    ffmpeg = ms.ffmpeg_exe()
    for r in ranked:
        print(f"{r['name']}: {r['runs']['open']} runs, {r['lifts']['open']} lifts open")

    out.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="daily_post_", dir=out.parent) as tmp:      # built aside, moved in whole: never half a video
        stage = Path(tmp)
        try:
            try:
                mountains = draw_mountains(a.base, ranked, inputs)
            except (ImportError, OSError, ValueError, RuntimeError, urllib.error.URLError) as e:
                print(f"not building the video: the mountains could not be drawn ({e})")
                return ms.EXIT_START
            fonts = load_fonts()
            page, band, height = dailycover.cover_html(ranked, mountains, fonts, dailypost.PASSES[a.ski_pass][0])
            covers = shoot_cover(page, band, height, stage, a.browser, round(a.hold * a.fps), a.fps)    # first: the orbits take minutes
            with tempfile.TemporaryDirectory(prefix="daily_frames_") as frames:         # outside the output folder: hundreds of megabytes
                make_video(a, ranked, inputs, fonts, covers, height, stage, Path(frames), ffmpeg)
        except SystemExit as e:
            print(e)
            return ms.EXIT_NO_3D if str(e).startswith(str(ms.EXIT_NO_3D)) else ms.EXIT_START
        except (ImportError, ValueError, RuntimeError, BrokenPipeError) as e:
            print(f"not building the video: {e}")
            return ms.EXIT_START
        out.mkdir(exist_ok=True)
        video = place(stage / VIDEO.format(a.ski_pass), out).resolve()

    print(f"\nmade {video} ({video.stat().st_size / 1e6:.1f} MB) in {time.time() - started:.0f} s")
    if a.open and hasattr(os, "startfile"):
        os.startfile(video)                                              # noqa: S606  (a file this script just wrote)
    return ms.EXIT_OK


if __name__ == "__main__":
    sys.exit(main())
