"""Make a share clip of the newly opened terrain at one resort: a looping 360-degree orbit of the 3D map, plus caption text.

    python -m pip install -r requirements-share.txt     # playwright (drives the Edge or Chrome already installed) and a bundled ffmpeg
    python scripts/make_share.py --resort winter-park --base http://127.0.0.1:8001 --site https://your.site.example

It reads only a running site's public pages and API (`--base`: a scratch server of this repo, or the hosted site once it has the
`/changes` route), so it needs no keys. It opens `/terrain?resort=<id>&share=1` (the 3D map with what opened since yesterday in a bolder version
of each run's difficulty colour, earlier since last Sunday in the plain colour, and what was already open muted), turns the camera one frame at a time with `window.__share.frame(bearing)`, takes a screenshot of each and
encodes them. Output, in `share_out/<resort>/<day>/` (git-ignored): orbit.mp4, orbit.gif, poster.png, caption_reddit.md,
caption_short.txt, changes.json. Nothing is posted anywhere: you look at the files and post them yourself.

Exit codes: 0 made, 2 could not start (missing library, bad argument), 3 nothing opened in either window, 4 no earlier day stored to
compare with, 5 the newest stored day is not today (the poll has stopped), 6 the page could not draw the 3D map. `--force` skips 3 and 5.
The relief map only: the resorts' own published trail-map images are never used here. Nothing in the app imports this file."""
from __future__ import annotations

import argparse
import base64
import json
import re
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

GIF_BUDGET = 20 * 1024 * 1024          # bytes: Reddit's own limit for a GIF; past it the upload is refused
GIF_WIDTHS = (720, 540, 480)               # a GIF at the full 1080 px never fits the budget, so it is not tried: widths in order until the file fits
RESORT_RE = re.compile(r"^[a-z0-9][a-z0-9-]{1,40}$")
EXIT_OK, EXIT_START, EXIT_QUIET, EXIT_NO_HISTORY, EXIT_OLD, EXIT_NO_3D = 0, 2, 3, 4, 5, 6


# ---------- pure parts (held by tests/test_share_script.py) ----------
def bearings(start: float, frames: int) -> list[float]:
    """The camera's compass bearings for one lap: `frames` of them, evenly spaced from `start`, and never the full 360 again, so the
    last frame is one step short of the first and the loop has no repeated picture."""
    if frames < 2:
        raise ValueError("a lap needs at least 2 frames")
    return [round((start + i * 360.0 / frames) % 360, 4) for i in range(frames)]


def is_software(renderer: str) -> bool:
    """True when the WebGL renderer string names a software rasteriser (the clip would not look like the site on a visitor's GPU)."""
    r = (renderer or "").lower()
    return any(w in r for w in ("swiftshader", "llvmpipe", "software", "basic render"))


def opened_total(changes: dict) -> int:
    return sum(len(w.get("opened", [])) for w in changes.get("windows", []))


def decide(changes: dict, today_local: str, force: bool = False) -> tuple[int, str]:
    """Whether a clip should be made: (exit code, why). `today_local` is the date now on the resort's clock."""
    if not changes.get("windows"):
        return EXIT_NO_HISTORY, "no earlier day of terrain status is stored to compare with (the history needs at least two days)"
    if changes.get("today") != today_local and not force:
        return EXIT_OLD, f"the newest stored day is {changes.get('today')}, not today ({today_local}): the terrain poll has stopped, or has not run yet today"
    if opened_total(changes) == 0 and not force:
        return EXIT_QUIET, "nothing opened in either window (use --force to make a clip anyway)"
    return EXIT_OK, "ok"


def mp4_cmd(ffmpeg: str, pattern: str, fps: int, out: str) -> list[str]:
    """Frames -> H.264 in an MP4 every platform plays (yuv420p, even sides, fast start)."""
    return [ffmpeg, "-y", "-loglevel", "error", "-framerate", str(fps), "-i", pattern, "-c:v", "libx264", "-preset", "slow", "-crf", "16",
            "-pix_fmt", "yuv420p", "-vf", "scale=trunc(iw/2)*2:trunc(ih/2)*2", "-movflags", "+faststart", out]


def gif_cmd(ffmpeg: str, pattern: str, in_fps: int, out: str, width: int | None = None, out_fps: int = 15) -> list[str]:
    """Frames -> a looping GIF with its own palette (every second frame, `out_fps`, and optionally scaled to `width`)."""
    scale = f",scale={width}:-1:flags=lanczos" if width else ""
    vf = (f"fps={out_fps}{scale},split[a][b];[a]palettegen=max_colors=256:stats_mode=diff[p];"
          f"[b][p]paletteuse=dither=bayer:bayer_scale=3:diff_mode=rectangle")
    return [ffmpeg, "-y", "-loglevel", "error", "-framerate", str(in_fps), "-i", pattern, "-vf", vf, "-loop", "0", out]


def out_dir(base: str | Path, resort: str, day: str) -> Path:
    if not RESORT_RE.match(resort) or not re.match(r"^\d{4}-\d{2}-\d{2}$", day):
        raise ValueError("resort id or day is not a plain name")
    return Path(base) / resort / day


def fetch_json(url: str, tries: int = 4, wait: float = 4.0) -> dict:
    """GET a JSON document from the site, retrying (a hosted machine may be starting up). http and https only."""
    if not re.match(r"^https?://", url):
        raise ValueError("only http and https addresses are read")
    last = None
    for k in range(tries):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "make_share/1 (local script)", "Accept": "application/json"})
            with urllib.request.urlopen(req, timeout=60) as r:             # noqa: S310  (scheme checked above)
                return json.loads(r.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            if e.code in (400, 404):                                       # a real answer, not a start-up delay
                raise
            last = e
        except (urllib.error.URLError, TimeoutError, json.JSONDecodeError) as e:
            last = e
        time.sleep(wait * (k + 1))
    raise RuntimeError(f"could not read {url}: {last}")


# ---------- the run ----------
def ffmpeg_exe() -> str:
    try:
        import imageio_ffmpeg
        return imageio_ffmpeg.get_ffmpeg_exe()
    except Exception:
        found = shutil.which("ffmpeg")
        if found:
            return found
    raise SystemExit("ffmpeg not found: python -m pip install -r requirements-share.txt")


def run(cmd: list[str]) -> None:
    subprocess.run(cmd, check=True)


def viewport(size: int, height: int | None = None) -> dict:
    """The browser window in CSS pixels for a video `size` wide and `height` tall (square when no height): two device pixels each,
    so the labels are legible on a phone."""
    return {"width": size // 2, "height": (height or size) // 2}


def _quick_shot(ctx, page, transparent: bool, dpr: float):
    """Chrome's own screenshot, told to favour speed over file size: the same pixels as `page.screenshot` in about half the time."""
    session = ctx.new_cdp_session(page)
    if transparent:
        session.send("Emulation.setDefaultBackgroundColorOverride", {"color": {"r": 0, "g": 0, "b": 0, "a": 0}})
    ask = {"format": "png", "optimizeForSpeed": True, "clip": {"x": 0, "y": 0, **page.viewport_size, "scale": dpr}}
    return lambda path: path.write_bytes(base64.b64decode(session.send("Page.captureScreenshot", ask)["data"]))


def capture(a, frames_dir: Path, on_ready=None, on_page=None) -> dict:
    """Open the share page, take a warm-up lap (tiles cached), then one screenshot per frame. Returns the page's `info`.
    For the daily post: `on_page(page)` runs before the page is loaded, `on_ready(page)` once it is ready and before the first frame,
    `a.dpr` is the device pixels per CSS pixel (2) and `a.transparent` keeps the see-through parts of the page see-through; `a.quick`
    takes the screenshots the faster way, and `a.twin(i)` names an earlier frame with the same picture, which is copied instead."""
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        raise SystemExit("playwright is not installed: python -m pip install -r requirements-share.txt")
    args = ["--ignore-gpu-blocklist", "--enable-webgl", "--hide-scrollbars"]          # the machine's own GPU: the picture is the one the site draws in a browser
    if a.software:
        args += ["--use-angle=swiftshader", "--enable-unsafe-swiftshader"]
    url = f"{a.base.rstrip('/')}/terrain?resort={a.resort}&share=1"
    errors: list[str] = []
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True, args=args, **({} if a.browser == "chromium" else {"channel": a.browser}))
        try:
            ctx = browser.new_context(viewport=viewport(a.size, getattr(a, "height", None)), device_scale_factor=getattr(a, "dpr", 2))
            page = ctx.new_page()
            page.set_default_timeout(90_000)
            page.on("console", lambda m: errors.append(m.text) if m.type == "error" else None)
            if on_page:
                on_page(page)
            page.goto(url, wait_until="domcontentloaded")
            page.wait_for_function("window.__share && (window.__share.done || window.__share.error)", timeout=180_000)
            err = page.evaluate("window.__share.error")
            if err:
                raise SystemExit(f"{EXIT_NO_3D}: the page could not draw the 3D map: {err}")
            info = page.evaluate("window.__share.info")
            gl = page.evaluate("() => { const g = document.createElement('canvas').getContext('webgl'); const e = g && g.getExtension('WEBGL_debug_renderer_info'); return e ? g.getParameter(e.UNMASKED_RENDERER_WEBGL) : 'unknown'; }")
            print(f"renderer: {gl}")
            if is_software(gl) and not a.software:
                raise SystemExit(f"{EXIT_START}: the browser is drawing with software WebGL ({gl}), not the GPU, so the clip would not look like the site. "
                                 "Close other GPU-heavy programs or use --software to render it anyway.")
            print(f"page ready: {info['resort']} - {[r['text'] + ': ' + r['n'] for r in info['rows']] or 'no windows'} - zoom {info['zoom']:.2f}")
            if on_ready:
                on_ready(page)
            for b in bearings(info["bearing"], 36) * 2:                    # warm-up, twice round: every tile of the lap is in memory before the first frame
                page.evaluate("b => window.__share.frame(b)", b)
            see_through = getattr(a, "transparent", False)
            if getattr(a, "quick", False):
                shoot = _quick_shot(ctx, page, see_through, getattr(a, "dpr", 2))
            else:
                shoot = lambda path: page.screenshot(path=str(path), type="png", omit_background=see_through)
            twin = getattr(a, "twin", None)
            for i, b in enumerate(bearings(info["bearing"], a.frames)):
                target, same = frames_dir / f"f{i:04d}.png", twin(i) if twin else i
                if same < i:
                    shutil.copyfile(frames_dir / f"f{same:04d}.png", target)          # the camera has been here: the same picture
                else:
                    page.evaluate("b => window.__share.frame(b)", b)
                    shoot(target)
                if i % 20 == 0:
                    print(f"  frame {i + 1}/{a.frames}")
            bad = page.evaluate("window.__share.errors ? window.__share.errors() : 0")
            if bad:
                print(f"WARNING: {bad} map tile or draw failures while taking frames: some frames may be missing terrain. Run again when the machine is idle.")
        finally:
            browser.close()
    errors = [e for e in errors if "404" not in e]                       # a tile outside its ring is a 404 on purpose (MapLibre uses the parent)
    if errors:
        print(f"note: the page logged {len(errors)} console errors (first: {errors[0][:120]})")
    return info


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--resort", required=True, help="resort id, e.g. winter-park")
    ap.add_argument("--base", default="http://127.0.0.1:8001", help="the site to read (a scratch server of this repo, or the hosted site)")
    ap.add_argument("--site", default="", help="public address for the caption's link (left out when not given)")
    ap.add_argument("--out", default="share_out", help="folder for the results")
    ap.add_argument("--size", type=int, default=1080, help="pixels per side of the video (its width when --height is given)")
    ap.add_argument("--height", type=int, default=None, help="pixels tall, for a video that is not square (1350 = 4:5)")
    ap.add_argument("--frames", type=int, default=360, help="frames in one lap (1 degree each: fewer look stepped)")
    ap.add_argument("--fps", type=int, default=30, help="frames a second of the MP4 (the lap lasts frames/fps seconds)")
    ap.add_argument("--browser", default="msedge", help="msedge, chrome, or chromium (Playwright's own download)")
    ap.add_argument("--tz", default="America/Denver", help="the resort's clock, for 'is the newest day today'")
    ap.add_argument("--force", action="store_true", help="make a clip even on a quiet or out-of-date day")
    ap.add_argument("--software", action="store_true", help="render with software WebGL (SwiftShader) instead of the GPU: slow, and not what a browser shows")
    ap.add_argument("--no-gif", action="store_true")
    ap.add_argument("--keep-frames", action="store_true", help="also keep the PNG frames in <out>/frames (for tuning the look)")
    a = ap.parse_args(argv)
    bad_height = a.height is not None and (a.height < 200 or a.height % 2)
    if not RESORT_RE.match(a.resort) or not re.match(r"^https?://", a.base) or a.size < 200 or a.size % 2 or bad_height or a.frames < 24 or a.fps < 6:
        print("bad argument: resort must be a plain id, --base http(s), --size and --height even and at least 200, --frames at least 24, --fps at least 6")
        return EXIT_START
    if a.site and not re.match(r"^https?://", a.site):
        print("--site must be an http(s) address")
        return EXIT_START

    base = a.base.rstrip("/")
    changes = fetch_json(f"{base}/api/terrain/{a.resort}/changes")
    view = fetch_json(f"{base}/api/terrain/{a.resort}")
    today_local = datetime.now(ZoneInfo(a.tz)).strftime("%Y-%m-%d")
    code, why = decide(changes, today_local, a.force)
    for w in changes.get("windows", []):
        print(f"{w['label']}: {len(w['opened'])} opened, {len(w['closed'])} closed, {len(w['ids'])} map pieces")
        if w.get("filled_from"):
            print(f"  note: the stored record for {w['base']} is a copy of {w['filled_from']} (that day was never polled)")
    if code != EXIT_OK:
        print(f"not making a clip: {why}")
        return code

    ffmpeg = ffmpeg_exe()
    out = out_dir(a.out, a.resort, changes["today"])
    out.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="share_frames_") as tmp:
        frames = Path(tmp)
        try:
            capture(a, frames)
        except SystemExit as e:
            msg = str(e)
            print(msg)
            return EXIT_NO_3D if msg.startswith(str(EXIT_NO_3D)) else EXIT_START
        pattern = str(frames / "f%04d.png")
        shutil.copyfile(frames / "f0000.png", out / "poster.png")
        if a.keep_frames:
            shutil.copytree(frames, out / "frames", dirs_exist_ok=True)
        run(mp4_cmd(ffmpeg, pattern, a.fps, str(out / "orbit.mp4")))
        if not a.no_gif:
            for width in GIF_WIDTHS:
                run(gif_cmd(ffmpeg, pattern, a.fps, str(out / "orbit.gif"), width))
                size = (out / "orbit.gif").stat().st_size
                if size <= GIF_BUDGET:
                    break
                print(f"gif is {size / 1048576:.1f} MB at {width or a.size} px: trying smaller")

    from app import sharetext
    fetched = view.get("fetched")
    age = sharetext.ago_text(time.time() - fetched) if fetched else None
    text = sharetext.build(view["resort"]["name"], changes, view, site=a.site or None, status_age=age)
    (out / "caption_reddit.md").write_text(f"# {text['title']}\n\n{text['reddit']}\n", encoding="utf-8")
    (out / "caption_short.txt").write_text(text["short"] + "\n", encoding="utf-8")
    (out / "changes.json").write_text(json.dumps({"changes": changes, "facts": text["facts"]}, indent=1) + "\n", encoding="utf-8")
    print(f"\nmade {out}:")
    for p in sorted(out.iterdir()):
        print(f"  {p.name}  {p.stat().st_size / 1024:.0f} KB")
    print(f"\n{text['title']}")
    return EXIT_OK


if __name__ == "__main__":
    sys.exit(main())
