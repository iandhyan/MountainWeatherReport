"""Build the daily "what's open" video for X and Facebook. Nothing is posted and no caption is written.

    python -m pip install -r requirements-share.txt     # playwright (drives the Edge or Chrome already installed), ffmpeg, pillow
    python scripts/make_daily_post.py --base https://your.site.example --open

It reads only a running site's public API and pages (`--base`) and this repo's map data, so it needs no keys. The one result is
`share_out/daily/<day>/daily.mp4` (git-ignored), 1080 x 1350: the cover (a lift ticket per resort hanging from a jacket zipper,
most open first; app/dailycover.py), then each resort's ticket in the same order, riding up the zipper with its 3D map turning once
on it (make_share.py's capture with the page round the mountain made see-through; daily_frames.py puts the picture together). With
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

import make_share as ms                      # noqa: E402  (the capture of the 3D map is the share clips' own)
from app import dailycover, dailypost        # noqa: E402

EXIT_NOT_FIT, EXIT_NO_DATA = 5, 7
WIDTH, HEIGHT = 1080, 1350                   # 4:5
VIDEO = "daily.mp4"
FONT_DIR = ROOT / "scripts" / "daily_post_fonts"
FONTS = (("Barlow", 600, "BarlowCondensed-SemiBold.ttf"), ("Barlow", 800, "BarlowCondensed-ExtraBold.ttf"), ("Slab", 400, "AlfaSlabOne-Regular.ttf"))
SCROLL_HOLD_S, SCROLL_PX_S = 2.0, 140        # a long cover rests, rolls down at this many CSS pixels a second (on average), rests
DPR = 2.6                                    # device pixels per CSS pixel of the captured mountain, which is shown larger than it is drawn
# everything round the mountain on the share page is made see-through: its own title and legend are replaced by the resort's ticket
CLEAR_CSS = ("html,body,main,#body,.terrain-wrap,#terrain-map,.maplibregl-map{background:transparent!important;border:0!important;"
             "box-shadow:none!important}.sh-top,.sh-legend,.sh-credit,header,footer,nav,.appbar{visibility:hidden!important}")
CLEAR_JS = "() => window.__T3().setPaintProperty('bg', 'background-opacity', 0)"
# added to the page's own script: the map, and the colours it draws scheduled and held lines in (the ticket's key uses them)
HANDLES_JS = "\nwindow.__T3 = () => T3;\nwindow.__TC = () => ({ scheduled: SCHED, hold: WAIT });\n"
LAP_FRAMES = 216                             # one turn; with the 0.8 s ride up the zipper, 8 s a resort at 30 fps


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
                                       side=dailycover.wall(i), **inputs[r["id"]]) for i, r in enumerate(ranked)}


def load_fonts() -> list[tuple[str, int, str]]:
    return [(family, weight, base64.b64encode((FONT_DIR / name).read_bytes()).decode("ascii")) for family, weight, name in FONTS]


def shoot_cover(markup: str, band: str, height: int, stage: Path, browser_name: str) -> None:
    """The cover photographed two device pixels to one: `cover.png` (the whole page), and for a page taller than a frame `band.png`,
    the title that stays put while the video scrolls."""
    from playwright.sync_api import sync_playwright
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True, **({} if browser_name == "chromium" else {"channel": browser_name}))
        try:
            page = browser.new_context(viewport={"width": dailycover.W, "height": dailycover.FRAME}, device_scale_factor=2).new_page()
            shots = [(markup, height, "cover.png")] + ([(band, dailycover.HEAD, "band.png")] if height > dailycover.FRAME else [])
            for content, tall, name in shots:
                page.set_viewport_size({"width": dailycover.W, "height": tall})
                page.set_content(content, wait_until="load")
                page.evaluate("() => document.fonts.ready.then(() => true)")
                page.screenshot(path=str(stage / name), type="png")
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


def capture_mountains(a, ranked: list[dict], frames_root: Path) -> list[tuple[dict, list[Path]]]:
    """For each resort in the order the tickets hang: one see-through picture of the turning mountain per frame, and the map's own
    colours for scheduled and held lines."""
    out = []
    for i, row in enumerate(ranked):
        started = time.time()
        shot = SimpleNamespace(base=a.base, resort=row["id"], size=WIDTH, height=HEIGHT, frames=a.frames, browser=a.browser,
                               software=a.software, dpr=DPR, transparent=True)
        frames = frames_root / f"r{i:02d}"
        frames.mkdir()
        colours: dict = {}

        def ready(page, found=colours):
            clear_the_page(page)
            found.update(page.evaluate("() => window.__TC()") or {})

        ms.capture(shot, frames, on_ready=ready, on_page=open_the_map)
        print(f"  {row['name']}: mountain captured in {time.time() - started:.0f} s")
        out.append((colours, sorted(frames.glob("f*.png"))))
    return out


def make_video(a, ranked: list[dict], inputs: dict, fonts: list, height: int, stage: Path, frames_root: Path, ffmpeg: str) -> None:
    """`stage`/daily.mp4 from the photographed cover and the captured mountains."""
    import daily_frames
    taken = capture_mountains(a, ranked, frames_root)
    state = dailycover.STATES.get(ranked[0]["id"], "CO")
    layers = {"back.png": dailycover.backdrop_html(fonts, state)}
    for i, (row, (colours, _)) in enumerate(zip(ranked, taken)):
        statuses = set(inputs[row["id"]]["status"].values())
        layers[f"under{i:02d}.png"], layers[f"over{i:02d}.png"] = dailycover.ticket_layers(row, i, fonts, statuses, colours)
    shoot_layers(layers, stage, a.browser)
    resorts = []
    for i, (row, (_, frames)) in enumerate(zip(ranked, taken)):
        resorts.append(daily_frames.Resort(stage / f"under{i:02d}.png", stage / f"over{i:02d}.png", frames))
        if resorts[-1].cut:
            print(f"  {row['name']}: at its widest the mountain runs {resorts[-1].cut} of {WIDTH} pixels past a side")
    cover = daily_frames.cover_frames(stage / "cover.png", stage / "band.png", a.hold if height <= dailycover.FRAME else SCROLL_HOLD_S,
                                      scroll_seconds(height) - SCROLL_HOLD_S * 2, a.fps)
    print("putting the video together")
    daily_frames.encode(ffmpeg, daily_frames.timeline(cover, stage / "back.png", resorts, a.fps), a.fps, str(stage / VIDEO))


def parse(argv: list[str] | None = None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--base", required=True, help="the site to read (the hosted site, or a scratch server of this repo)")
    ap.add_argument("--resorts", default=",".join(dailypost.RESORTS), help="resort ids, comma separated")
    ap.add_argument("--out", default="share_out/daily", help="folder for the results")
    ap.add_argument("--frames", type=int, default=LAP_FRAMES, help="frames in one lap")
    ap.add_argument("--fps", type=int, default=30, help="frames a second")
    ap.add_argument("--hold", type=float, default=4.0, help="seconds a one-frame cover is held before the first mountain")
    ap.add_argument("--browser", default="msedge", help="msedge, chrome, or chromium (Playwright's own download)")
    ap.add_argument("--tz", default="America/Denver", help="the resorts' clock, for 'is the newest day today'")
    ap.add_argument("--force", action="store_true", help="build even when the status is old or not from today")
    ap.add_argument("--software", action="store_true", help="render with software WebGL instead of the GPU (slow)")
    ap.add_argument("--open", action="store_true", help="play the video when done")
    a = ap.parse_args(argv)
    a.base = a.base.rstrip("/")
    a.resorts = [r for r in a.resorts.split(",") if r]
    return a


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
            page, band, height = dailycover.cover_html(ranked, mountains, fonts)
            shoot_cover(page, band, height, stage, a.browser)                           # the cover first: it takes seconds, the orbits do not
            with tempfile.TemporaryDirectory(prefix="daily_frames_") as frames:         # outside the output folder: hundreds of megabytes
                make_video(a, ranked, inputs, fonts, height, stage, Path(frames), ffmpeg)
        except SystemExit as e:
            print(e)
            return ms.EXIT_NO_3D if str(e).startswith(str(ms.EXIT_NO_3D)) else ms.EXIT_START
        except (ImportError, ValueError, RuntimeError, BrokenPipeError) as e:
            print(f"not building the video: {e}")
            return ms.EXIT_START
        out.mkdir(exist_ok=True)
        os.replace(stage / VIDEO, out / VIDEO)

    video = (out / VIDEO).resolve()
    print(f"\nmade {video} ({video.stat().st_size / 1e6:.1f} MB) in {time.time() - started:.0f} s")
    if a.open and hasattr(os, "startfile"):
        os.startfile(video)                                              # noqa: S606  (a file this script just wrote)
    return ms.EXIT_OK


if __name__ == "__main__":
    sys.exit(main())
