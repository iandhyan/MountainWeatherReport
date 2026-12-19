"""An advertisement for the website, about five seconds: the site on a phone in front of the daily video's jacket. The overview,
a resort's snow forecast, then its terrain map, which grows out of the phone to fill the frame, and the site's name.

    python -m pip install -r requirements-share.txt     # playwright (drives the Edge or Chrome already installed), ffmpeg, pillow
    python scripts/make_site_ad.py --base https://your.site.example --open            # the clip
    python scripts/make_site_ad.py --base https://your.site.example --stills          # four pictures of it, to check the look

It reads only a running site's public pages (`--base`), so it needs no keys. The clip is its own file, made once and kept:
`share_out/promo/site_ad.mp4` (git-ignored, 1080 x 1350) with its last frame beside it as `site_ad_last.png`. The stills go to
`share_out/design/promo/`. The pages show the numbers of the day they were taken: run it again to refresh them."""
from __future__ import annotations

import argparse
import io
import os
import re
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))

from PIL import Image, ImageDraw, ImageFilter, ImageFont  # noqa: E402

import daily_frames                                       # noqa: E402
import make_daily_post as daily                           # noqa: E402
import make_share as ms                                   # noqa: E402
from app import dailycover                                # noqa: E402

W, H, ease = daily_frames.W, daily_frames.H, daily_frames.ease
SECONDS, FPS = 4.8, 30
VIDEO, LAST = "site_ad.mp4", "site_ad_last.png"
# when each part starts, in seconds
FORECAST_AT, MAP_AT, GROW_FROM, GROW_TO, NAME_AT = 1.4, 2.7, 2.95, 3.6, 4.0
HOP_S, SLIDE_S, FADE_S = 0.5, 0.25, 0.3      # the phone arriving, one screen pushing out the last, the name fading in
TURN = 30                                    # degrees the map turns while it is on screen
STILLS = (("1_overview", 1.0), ("2_forecast", 2.55), ("3_map_opening", 3.18), ("4_name", 4.75))
HEADINGS = ((0.0, "Every resort"), (FORECAST_AT, "Snow forecast"), (MAP_AT, "Run by run"))
NAME = ("Rope Drop", "Report")

PHONE_W, PHONE_H, STATUS = 390, 844, 47      # the phone's screen and its status bar, in CSS pixels
SCREEN = (208, 258, 664, round(664 * PHONE_H / PHONE_W))      # where the screen is in the frame: x, y, width, height
K = SCREEN[2] / PHONE_W                      # frame pixels per CSS pixel on the phone
BEZEL, ROUND = 18, 74                        # the phone's edge, and the screen's corner radius
PHONE = {"viewport": {"width": PHONE_W, "height": PHONE_H - STATUS}, "device_scale_factor": 2, "is_mobile": True, "has_touch": True,
         "service_workers": "block",
         "user_agent": "Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Mobile/15E148"}
NAVY, INK = dailycover.SHELLS["CO"][0], "#0b1532"
STRIPES = (dailycover.CHEST["CO"][0], dailycover.CHEST["CO"][1], "#ffffff")
# the resort picker is a first-visit gate: everything is chosen up front
CHOSEN = "try { localStorage.setItem('snow.settings', JSON.stringify({ resorts: 'all' })); } catch (e) {}"
MAP_CSS = ".terrain-panel,.tctl,.thover{display:none!important}"      # the map alone
MAP_HANDLE = "\nwindow.__T3 = () => T3;\n"
# the names are placed once and then only ride with the map: laid out again on every frame they would pop in and out as it turns
FREEZE_JS = "() => { window.__T3().off('moveend', tlabelsLayout); tlabelsLayout = () => {}; }"
# one more frame of the map, turned to `bearing`: resolves when the tiles are in and the names have been placed again
TURN_JS = f"""(bearing) => new Promise((done) => {{
  const map = window.__T3(), frames = () => requestAnimationFrame(() => requestAnimationFrame(done));
  if (map.terrain) Object.getPrototypeOf(map.terrain).getMeshFrameDelta = () => {daily.SKIRT};
  map.once('idle', () => {{ tlabelsLayout(); frames(); }});
  map.jumpTo({{ bearing }}); map.triggerRepaint();
}})"""
# the page's height, its app bar, and where its largest chart starts
MEASURE_JS = """() => {
  const bar = document.querySelector('.appbar'), box = (e) => e.getBoundingClientRect();
  const charts = [...document.querySelectorAll('main svg, #body svg')].map(box).filter((r) => r.width > 250 && r.height > 120);
  const chart = charts.sort((a, b) => a.top - b.top)[0];
  return { bar: bar ? box(bar).height : 0, chart: chart ? chart.top + scrollY : null, tall: document.documentElement.scrollHeight,
           loading: /Loading/.test(document.body.innerText) };
}"""


class Screen:
    """A page as the phone shows it, scrolling: the whole page photographed once, its app bar kept at the top."""

    def __init__(self, png: bytes, bar: float, end: float):
        tall = Image.open(io.BytesIO(png)).convert("RGB")
        self.tall = tall.resize((SCREEN[2], round(tall.height * SCREEN[2] / tall.width)), Image.LANCZOS)
        self.bar, self.end = round(bar * K), round(end * K)

    def at(self, progress: float) -> Image.Image:
        sw, sh, status = SCREEN[2], SCREEN[3], round(STATUS * K)
        out = Image.new("RGB", (sw, sh), self.tall.getpixel((2, 2)))
        y = self.bar + round(self.end * ease(progress))
        body = self.tall.crop((0, y, sw, min(self.tall.height, y + sh - status - self.bar)))
        out.paste(body, (0, status + self.bar))
        out.paste(self.tall.crop((0, 0, sw, self.bar)), (0, status))
        return out


def bearing_at(t: float, home: float) -> float:
    return home + TURN * (t - MAP_AT) / (SECONDS - MAP_AT)


def cover(picture: Image.Image, w: int, h: int) -> Image.Image:
    """`picture` filling a w x h box, centred across and from the top."""
    scale = max(w / picture.width, h / picture.height)
    big = picture.resize((round(picture.width * scale), round(picture.height * scale)), Image.LANCZOS)
    left = (big.width - w) // 2
    return big.crop((left, 0, left + w, h))


def growth(t: float) -> float:
    """0 while the map is in the phone, 1 once it fills the frame."""
    return ease((t - GROW_FROM) / (GROW_TO - GROW_FROM))


def screen_rect(t: float) -> tuple[int, int, int, int]:
    """Where the screen is: in the phone (which hops up from below at the start), growing to the whole frame."""
    g = growth(t)
    x, y, w, h = (round(a + (b - a) * g) for a, b in zip(SCREEN, (0, 0, W, H)))
    return x, y + round((1 - daily_frames.hop(t / HOP_S)) * (H - SCREEN[1])), w, h


def _push(old: Image.Image, new: Image.Image, t: float, start: float) -> Image.Image:
    """`new` sliding in from the right over `SLIDE_S` seconds."""
    s = ease((t - start) / SLIDE_S)
    if s >= 1:
        return new
    out = old.copy()
    shift = round(s * old.width)
    out.paste(old, (-shift, 0))
    out.paste(new, (old.width - shift, 0))
    return out


def content(t: float, shots: dict, w: int, h: int) -> Image.Image:
    """What is on the screen at `t`. `shots`: the two pages and the map's picture at this moment."""
    overview, forecast = shots["overview"], shots["forecast"]
    if t < FORECAST_AT:
        return overview.at((t - HOP_S) / (FORECAST_AT - HOP_S))
    if t < MAP_AT:
        new = forecast.at((t - FORECAST_AT - SLIDE_S) / (MAP_AT - FORECAST_AT - SLIDE_S - 0.2))
        return _push(overview.at(1), new, t, FORECAST_AT)
    if t < GROW_FROM:
        return _push(forecast.at(1), cover(shots["map"], SCREEN[2], SCREEN[3]), t, MAP_AT)
    return cover(shots["map"], w, h)


def _rounded(size: tuple[int, int], radius: float) -> Image.Image:
    """A mask of a rectangle with smooth round corners."""
    big = Image.new("L", (size[0] * 2, size[1] * 2), 0)
    ImageDraw.Draw(big).rounded_rectangle((0, 0, big.width - 1, big.height - 1), radius * 2, fill=255)
    return big.resize(size, Image.LANCZOS)


def font(size: int, weight: int = 800) -> ImageFont.FreeTypeFont:
    name = next(file for _, w, file in daily.FONTS if w == weight)
    return ImageFont.truetype(str(daily.FONT_DIR / name), size)


def _veil(frame: Image.Image, box: tuple, alpha: float, colour: str = INK) -> None:
    """A see-through wash of `colour` over `box`."""
    if alpha > 0.01:
        region = frame.crop(box)
        frame.paste(Image.blend(region, Image.new("RGB", region.size, colour), min(1.0, alpha)), box[:2])


def _words(frame: Image.Image, xy: tuple, text: str, size: int, alpha: float = 1.0, weight: int = 800) -> None:
    if alpha <= 0.01:
        return
    layer = Image.new("RGBA", frame.size, (0, 0, 0, 0))
    ImageDraw.Draw(layer).text(xy, text, font=font(size, weight), fill=(255, 255, 255, round(255 * min(1.0, alpha))), anchor="mm")
    frame.paste(layer, (0, 0), layer)


def frame_at(t: float, jacket: Image.Image, shots: dict) -> Image.Image:
    """The clip at `t` seconds, W x H."""
    frame = jacket.copy()
    g = growth(t)
    x, y, w, h = screen_rect(t)
    body = (w + 2 * BEZEL, h + 2 * BEZEL)
    shade = Image.new("L", (W, H), 0)
    ImageDraw.Draw(shade).rounded_rectangle((x - BEZEL, y - BEZEL + 26, x + w + BEZEL, y + h + BEZEL + 26), ROUND + BEZEL, fill=120)
    frame.paste((0, 8, 28), (0, 0), shade.filter(ImageFilter.GaussianBlur(22)))
    radius = ROUND * (1 - g)
    frame.paste("#10131c", (x - BEZEL, y - BEZEL), _rounded(body, radius + BEZEL * (1 - g)))
    screen = content(t, shots, w, h)
    if g < 1:                                             # the camera cut-out, gone once the map is the whole picture
        island = Image.new("L", screen.size, 0)
        iw, ih, top = round(122 * K), round(35 * K), round(9 * K)
        ImageDraw.Draw(island).rounded_rectangle(((screen.width - iw) // 2, top, (screen.width + iw) // 2, top + ih), ih // 2,
                                                 fill=round(255 * (1 - g)))
        screen.paste((8, 10, 16), (0, 0), island)
    frame.paste(screen, (x, y), _rounded((w, h), radius))
    name = ease((t - NAME_AT) / FADE_S)
    heading = next(text for at, text in reversed(HEADINGS) if t >= at)
    _veil(frame, (0, 0, W, 232), 0.82 * g * (1 - name))
    _words(frame, (W // 2, 128), heading.upper(), 124, 1 - name)
    _veil(frame, (0, 0, W, H), 0.74 * name, NAVY)
    if g > 0:                                             # the map's sources, as the site credits them
        _veil(frame, (0, H - 46, W, H), 0.72 * g)
        _words(frame, (W // 2, H - 23), dailycover.CREDIT, 22, g, 600)
    if name > 0:
        lift = round((1 - name) * 30)
        for i, line in enumerate(NAME):
            _words(frame, (W // 2, 560 + i * 190 + lift), line.upper(), 210, name)
        draw = ImageDraw.Draw(frame)
        for i, colour in enumerate(STRIPES):              # the jacket's chest stripes under the name
            top = 878 + i * 26 + lift
            if name > 0.6:
                draw.rectangle((W // 2 - 260, top, W // 2 + 260, top + 16), fill=colour)
    return frame


def capture(base: str, resort: str, times: list[float], browser_name: str) -> tuple[Screen, Screen, dict[float, Image.Image]]:
    """The two pages as the phone shows them, and the map as it is at each of `times` (those with the map on screen)."""
    from playwright.sync_api import sync_playwright
    errors: list[str] = []
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True, args=["--ignore-gpu-blocklist", "--enable-webgl", "--hide-scrollbars"],
                                     **({} if browser_name == "chromium" else {"channel": browser_name}))
        try:
            phone = browser.new_context(**PHONE)
            phone.add_init_script(CHOSEN)
            screens = []
            for path, to_chart in (("/", False), (f"/resort/{resort}?tab=daily", True)):
                page = phone.new_page()
                page.on("pageerror", lambda e: errors.append(str(e)))
                page.goto(base + path, wait_until="domcontentloaded", timeout=90_000)
                try:
                    page.wait_for_load_state("networkidle", timeout=45_000)
                except Exception:                          # a map that keeps fetching tiles never goes idle
                    pass
                page.wait_for_timeout(2500)
                m = page.evaluate(MEASURE_JS)
                room = max(0, m["tall"] - PHONE["viewport"]["height"])
                if to_chart and m["chart"] is None:
                    raise SystemExit(f"{path}: no chart on the page")
                end = min(room, max(0, m["chart"] - m["bar"] - 120) if to_chart else 460)
                print(f"{path}: {m['tall']:.0f} px tall, chart at {m['chart']}, scrolls {end:.0f} px"
                      + (" (WARNING: still says Loading)" if m["loading"] else ""))
                screens.append(Screen(page.screenshot(full_page=True, type="png"), m["bar"], end))
                page.close()

            wide = browser.new_context(viewport={"width": W // 2, "height": H // 2}, device_scale_factor=2, service_workers="block")
            wide.add_init_script(CHOSEN)
            page = wide.new_page()
            page.on("pageerror", lambda e: errors.append(str(e)))
            page.route("**/static/js/terrain.js*",
                       lambda route: (lambda r: route.fulfill(response=r, body=r.text() + MAP_HANDLE))(route.fetch()))
            page.goto(f"{base}/terrain?resort={resort}&embed=1", wait_until="domcontentloaded", timeout=90_000)
            try:
                page.wait_for_function("window.__T3 && window.__T3() && window.__T3().loaded()", timeout=120_000)
            except Exception:
                raise SystemExit(f"{ms.EXIT_NO_3D}: the page did not draw the 3D map of {resort}")
            page.add_style_tag(content=MAP_CSS)
            page.wait_for_timeout(3000)
            home = page.evaluate("() => window.__T3().getBearing()")
            page.evaluate(TURN_JS, bearing_at((MAP_AT + SECONDS) / 2, home))      # the middle of the turn suits all of it
            page.evaluate(FREEZE_JS)
            maps = {}
            for t in times:
                page.evaluate(TURN_JS, bearing_at(t, home))
                maps[t] = Image.open(io.BytesIO(page.screenshot(type="png"))).convert("RGB")
        finally:
            browser.close()
    if errors:
        print(f"note: the pages raised {len(errors)} script errors (first: {errors[0][:120]})")
    return screens[0], screens[1], maps


def backdrop(browser_name: str, stage: Path) -> Image.Image:
    """The daily video's jacket and zipper, one frame."""
    daily.shoot_layers({"jacket.png": dailycover.backdrop_html(daily.load_fonts(), "CO")}, stage, browser_name)
    return Image.open(stage / "jacket.png").convert("RGB")


def times() -> list[float]:
    """The moment of every frame."""
    return [i / FPS for i in range(round(SECONDS * FPS))]


def frames(jacket: Image.Image, overview, forecast, maps: dict):
    """Every frame in order. `maps` holds the map's picture for each moment from `MAP_AT` on."""
    for t in times():
        yield frame_at(t, jacket, {"overview": overview, "forecast": forecast, "map": maps.get(t)})


def parse(argv: list[str] | None = None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--base", required=True, help="the site to show (the hosted site, or a scratch server of this repo)")
    ap.add_argument("--resort", default="winter-park", help="whose forecast and terrain map are shown")
    ap.add_argument("--stills", action="store_true", help="four pictures of the clip instead of the clip")
    ap.add_argument("--out", help="folder for the results (share_out/promo, or share_out/design/promo for stills)")
    ap.add_argument("--browser", default="msedge", help="msedge, chrome, or chromium (Playwright's own download)")
    ap.add_argument("--open", action="store_true", help="play the clip when done")
    a = ap.parse_args(argv)
    a.base = a.base.rstrip("/")
    a.out = a.out or ("share_out/design/promo" if a.stills else "share_out/promo")
    return a


def main(argv: list[str] | None = None) -> int:
    a = parse(argv)
    if not re.match(r"^https?://", a.base) or not ms.RESORT_RE.match(a.resort):
        print("bad argument: --base http(s) and --resort a plain id")
        return ms.EXIT_START
    started = time.time()
    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    wanted = [t for _, t in STILLS] if a.stills else times()
    try:
        ffmpeg = None if a.stills else ms.ffmpeg_exe()
        overview, forecast, maps = capture(a.base, a.resort, [t for t in wanted if t >= MAP_AT], a.browser)
    except SystemExit as e:
        print(e)
        return ms.EXIT_START
    with tempfile.TemporaryDirectory(prefix="site_ad_", dir=out) as tmp:          # built aside, moved in whole: never half a clip
        stage = Path(tmp)
        jacket = backdrop(a.browser, stage)
        if a.stills:
            for name, t in STILLS:
                shots = {"overview": overview, "forecast": forecast, "map": maps.get(t)}
                frame_at(t, jacket, shots).save(out / f"{name}.png")
                print(f"made {(out / f'{name}.png').resolve()}")
            return ms.EXIT_OK
        count = daily_frames.encode(ffmpeg, frames(jacket, overview, forecast, maps), FPS, str(stage / VIDEO))
        last = times()[-1]
        frame_at(last, jacket, {"overview": overview, "forecast": forecast, "map": maps[last]}).save(stage / LAST)
        video = daily.place(stage / VIDEO, out).resolve()
        picture = daily.place(stage / LAST, out).resolve()
    print(f"\nmade {video} ({count / FPS:.1f} s, {video.stat().st_size / 1e6:.1f} MB) and {picture} in {time.time() - started:.0f} s")
    if a.open and hasattr(os, "startfile"):
        os.startfile(video)                                              # noqa: S606  (a file this script just wrote)
    return ms.EXIT_OK


if __name__ == "__main__":
    sys.exit(main())
