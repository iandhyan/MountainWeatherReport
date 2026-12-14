"""Look at the site the way a phone does: an emulated device (touch, pixel ratio, mobile viewport) driven by Playwright.

    python -m pip install playwright            # the library only: it drives the Edge or Chrome already installed
    python -m uvicorn app.main:app --port 8001   # any scratch server, never your real data (use SNOW_ARCHIVE=<a copy>, SNOW_OFFLINE=1)
    python scripts/mobile_check.py --out shots/

It visits every page (and every resort tab), saves a screenshot of each, and reports what is wrong for a thumb: sideways overflow,
tiny text, tiny tap targets, console errors. Then it runs the behaviour checks that have gone wrong before (see CHECKS): the page
must not jump to the top, a tap on a chart must show a number and keep it, the Terrain panel must be able to get out of the way.
Exit code 1 if a behaviour check fails. Nothing here is imported by the app.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

DEVICES = {                                       # name -> Playwright device, or a dict of context options
    "iphone": "iPhone 13",
    "pixel": "Pixel 7",
    "small": {"viewport": {"width": 320, "height": 568}, "device_scale_factor": 2, "is_mobile": True, "has_touch": True,
              "user_agent": "Mozilla/5.0 (Linux; Android 10; small) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120 Mobile Safari/537.36"},
    "landscape": {"viewport": {"width": 740, "height": 360}, "device_scale_factor": 3, "is_mobile": True, "has_touch": True,
                  "user_agent": "Mozilla/5.0 (Linux; Android 13; landscape) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120 Mobile Safari/537.36"},
}
RESORT = "winter-park"
TABS = ["daily", "buildup", "timing", "hourly", "hrrr", "temp", "snowline", "models", "changes", "terrain"]
PAGES = (["/", "/resorts", "/changes", "/radar", "/pattern", "/performance", "/method", "/terrain", f"/terrain?resort={RESORT}&embed=1"]
         + [f"/resort/{RESORT}?tab={t}" for t in TABS])

# in the page: elements that stick out sideways, text that is too small, tap targets that are too small
AUDIT = r"""
() => {
  const vw = document.documentElement.clientWidth, out = { overflow: [], small_text: [], small_targets: [], doc_w: document.documentElement.scrollWidth, vw, inner: innerWidth };   // innerWidth grows with an overflowing page; clientWidth is the real screen
  const name = (e) => (e.id ? '#' + e.id : '') + (typeof e.className === 'string' && e.className.trim() ? '.' + e.className.trim().split(/\s+/).slice(0, 2).join('.') : '') || e.tagName.toLowerCase();
  const clipped = (e) => { for (let p = e.parentElement; p && p !== document.body; p = p.parentElement) { const o = getComputedStyle(p).overflowX; if (o === 'auto' || o === 'scroll' || o === 'hidden') return true; } return false; };
  const shown = (e) => { const r = e.getBoundingClientRect(), cs = getComputedStyle(e); return r.width > 0 && r.height > 0 && cs.visibility !== 'hidden' && cs.display !== 'none'; };
  for (const e of document.querySelectorAll('body *')) {
    if (!shown(e)) continue;
    const r = e.getBoundingClientRect();
    if ((r.right > vw + 1 || r.left < -1) && !clipped(e) && !e.closest('svg') && !e.closest('.leaflet-container') && !e.closest('.maplibregl-map') && getComputedStyle(e).position !== 'fixed')
      out.overflow.push(`${name(e)} ${Math.round(r.left)}..${Math.round(r.right)}`);
  }
  const seen = new Set();
  for (const e of document.querySelectorAll('body *')) {
    if (![...e.childNodes].some((n) => n.nodeType === 3 && n.textContent.trim())) continue;
    if (!shown(e) || e.closest('.leaflet-container, .maplibregl-map')) continue;
    const fs = parseFloat(getComputedStyle(e).fontSize);
    if (fs < 11) { const k = name(e) + fs; if (!seen.has(k)) { seen.add(k); out.small_text.push(`${name(e)} ${fs}px "${e.textContent.trim().slice(0, 24)}"`); } }
  }
  const seenT = new Set();
  for (const e of document.querySelectorAll('a[href], button, select, summary, input:not([type=hidden]), [role=tab]')) {
    if (!shown(e) || e.closest('.leaflet-container, .maplibregl-map, svg') || (e.type === 'checkbox' && e.closest('label'))) continue;
    const r = e.getBoundingClientRect();
    if (Math.min(r.width, r.height) < 30) { const k = name(e) + e.textContent.trim().slice(0, 12); if (!seenT.has(k)) { seenT.add(k); out.small_targets.push(`${name(e)} ${Math.round(r.width)}x${Math.round(r.height)} "${(e.textContent || e.getAttribute('aria-label') || '').trim().slice(0, 20)}"`); } }
  }
  return out;
}
"""


def new_context(pw, browser, device):
    spec = DEVICES[device]
    opts = dict(pw.devices[spec]) if isinstance(spec, str) else dict(spec)
    opts["service_workers"] = "block"
    ctx = browser.new_context(**opts)
    # the resort picker is a first-visit gate: choose "all" up front, and keep the terrain view the same on every run
    ctx.add_init_script("try { if (!localStorage.getItem('snow.settings')) localStorage.setItem('snow.settings', JSON.stringify({ resorts: 'all' })); } catch (e) {}")
    return ctx


def settle(page, extra=900):
    try:
        page.wait_for_load_state("networkidle", timeout=20000)
    except Exception:                                  # a map that keeps fetching tiles never goes idle
        pass
    page.wait_for_timeout(extra)


def open_page(ctx, base, path):
    page = ctx.new_page()
    problems = []
    page.on("console", lambda m: problems.append(f"console.{m.type}: {m.text[:160]}") if m.type == "error" else None)
    page.on("pageerror", lambda e: problems.append(f"pageerror: {str(e)[:160]}"))
    page.on("requestfailed", lambda r: problems.append(f"requestfailed: {r.url[:100]}") if "arcgisonline" not in r.url and "ERR_ABORTED" not in (r.failure or "") else None)   # no network for map tiles here; an aborted request is a page that closed
    page.goto(base + path, wait_until="domcontentloaded")
    settle(page)
    return page, problems


def audit(pw, browser, base, devices, out: Path):
    rows = []
    for dev in devices:
        ctx = new_context(pw, browser, dev)
        for path in PAGES:
            page, problems = open_page(ctx, base, path)
            a = page.evaluate(AUDIT)
            slug = (path.strip("/").replace("/", "_").replace("?", "_").replace("&", "_").replace("=", "-") or "outlook")
            if out:
                page.screenshot(path=str(out / f"{dev}-{slug}.png"), full_page=False)
                page.screenshot(path=str(out / f"{dev}-{slug}-full.png"), full_page=True)
            rows.append({"device": dev, "page": path, "sideways": a["doc_w"] > a["vw"] + 1 or a["inner"] > a["vw"] + 1, "doc_w": a["doc_w"], "vw": a["vw"],
                         "overflow": a["overflow"][:6], "small_text": a["small_text"][:6], "small_targets": a["small_targets"][:8],
                         "errors": [p for p in problems if "favicon" not in p][:5]})
            page.close()
        ctx.close()
    return rows


# ---------- behaviour checks ----------
def touch_drag(page, x0, y0, x1, y1, steps=8):
    """A real finger: touchStart, a few touchMoves, touchEnd (what Playwright's own touchscreen cannot do beyond a tap)."""
    cdp = page.context.new_cdp_session(page)
    pt = lambda x, y: [{"x": x, "y": y}]                                       # noqa: E731
    cdp.send("Input.dispatchTouchEvent", {"type": "touchStart", "touchPoints": pt(x0, y0)})
    for i in range(1, steps + 1):
        cdp.send("Input.dispatchTouchEvent", {"type": "touchMove", "touchPoints": pt(x0 + (x1 - x0) * i / steps, y0 + (y1 - y0) * i / steps)})
        page.wait_for_timeout(16)
    cdp.send("Input.dispatchTouchEvent", {"type": "touchEnd", "touchPoints": []})


def chart_point(page, frac=0.5):
    """A point inside the first chart's plot area, on screen (scrolls the chart into view first)."""
    page.locator(".chart svg").first.scroll_into_view_if_needed()
    page.wait_for_timeout(200)
    return page.evaluate("""(f) => { const svg = document.querySelector('.chart svg'), hit = [...svg.querySelectorAll('rect')].filter((r) => r.getAttribute('fill') === 'transparent').sort((a, b) => b.getBBox().width * b.getBBox().height - a.getBBox().width * a.getBBox().height)[0];
      const b = hit.getBoundingClientRect(); return { x: b.left + b.width * f, y: b.top + b.height * 0.5, w: b.width }; }""", frac)


def check_scroll_keeps(pw, browser, base, dev):
    """The page must stay where it is when the address bar slides away (a height-only resize) and when a view is switched."""
    ctx = new_context(pw, browser, dev)
    page, _ = open_page(ctx, base, f"/resort/{RESORT}?tab=daily")
    page.evaluate("window.scrollTo(0, 0)")
    page.mouse.wheel(0, 0)
    h = page.evaluate("document.documentElement.scrollHeight - innerHeight")
    target = min(300, max(h - 20, 0))
    page.evaluate("(y) => window.scrollTo(0, y)", target)
    page.wait_for_timeout(300)
    vp = page.viewport_size
    page.evaluate("document.querySelector('.chart').dataset.mark = '1'")                # a page that is drawn again loses this
    page.set_viewport_size({"width": vp["width"], "height": vp["height"] - 70})       # the address bar coming back
    page.wait_for_timeout(900)
    kept_dom = page.evaluate("!!document.querySelector('.chart[data-mark]')")
    after_resize = page.evaluate("scrollY")
    page.set_viewport_size(vp)
    page.wait_for_timeout(900)
    after_back = page.evaluate("scrollY")
    sub = page.locator(".subviews button", has_text="Accumulation")
    sub.scroll_into_view_if_needed()
    y_before = page.evaluate("scrollY")
    sub.tap()
    settle(page, 700)
    after_switch = page.evaluate("scrollY")
    ctx.close()
    ok = target > 50 and kept_dom and abs(after_resize - target) < 8 and abs(after_back - target) < 8 and abs(after_switch - y_before) < 40
    return ok, f"not redrawn by a height-only resize={kept_dom}; scrolled to {target}; after height-only resize {after_resize}, after resize back {after_back}; view switch {y_before} -> {after_switch}"


def check_tap_tooltip(pw, browser, base, dev):
    """A tap on a chart shows its numbers above the finger and they stay; a tap elsewhere dismisses; a sideways drag scrubs."""
    ctx = new_context(pw, browser, dev)
    page, _ = open_page(ctx, base, f"/resort/{RESORT}?tab=daily")
    p = chart_point(page, 0.35)
    page.touchscreen.tap(p["x"], p["y"])
    page.wait_for_timeout(500)
    on = page.evaluate("document.querySelector('#tip').classList.contains('on')")
    box = page.evaluate("(() => { const b = document.querySelector('#tip').getBoundingClientRect(); return { top: b.top, bottom: b.bottom, left: b.left, right: b.right }; })()")
    first = page.evaluate("document.querySelector('#tip .t') && document.querySelector('#tip .t').textContent")
    above = box["bottom"] <= p["y"] + 2 or box["top"] >= p["y"] + 40                 # never under the fingertip
    inside = box["left"] >= 0 and box["right"] <= page.viewport_size["width"]
    page.wait_for_timeout(1200)
    still = page.evaluate("document.querySelector('#tip').classList.contains('on')")
    touch_drag(page, p["x"], p["y"], p["x"] + p["w"] * 0.4, p["y"])
    page.wait_for_timeout(300)
    moved = page.evaluate("document.querySelector('#tip .t') && document.querySelector('#tip .t').textContent")
    page.touchscreen.tap(8, 300 if page.viewport_size["height"] > 320 else 120)       # empty margin, outside every chart
    page.wait_for_timeout(500)
    gone = not page.evaluate("document.querySelector('#tip').classList.contains('on')")
    ctx.close()
    ok = on and still and above and inside and moved != first and gone
    return ok, f"shown={on} kept={still} clear_of_finger={above} in_viewport={inside} scrub_changed={moved != first} ({first!r} -> {moved!r}) dismissed={gone}"


def check_terrain_panel(pw, browser, base, dev):
    """The Terrain panel must leave most of the map free on a phone, and open and close from a real button."""
    ctx = new_context(pw, browser, dev)
    page, _ = open_page(ctx, base, "/terrain")
    page.wait_for_timeout(1500)
    vp = page.viewport_size
    r = page.evaluate("(() => { const p = document.querySelector('.terrain-panel'); if (!p) return null; const b = p.getBoundingClientRect(); return { h: b.height, w: b.width }; })()")
    btn = page.locator(".terrain-panel button[aria-expanded]")
    has_btn = btn.count() > 0
    small = bool(r) and r["h"] <= vp["height"] * 0.22
    opened = closed = False
    if has_btn:
        btn.first.tap()
        page.wait_for_timeout(300)
        opened = btn.first.get_attribute("aria-expanded") == "true"
        r2 = page.evaluate("document.querySelector('.terrain-panel').getBoundingClientRect().height")
        within = r2 <= vp["height"] * 0.7
        btn.first.tap()
        page.wait_for_timeout(300)
        closed = btn.first.get_attribute("aria-expanded") == "false"
        opened = opened and within
    ctx.close()
    return has_btn and small and opened and closed, f"toggle={has_btn} collapsed_height={r and round(r['h'])}px of {vp['height']} opens_within_70%={opened} closes={closed}"


CHECKS = {"scroll_keeps": check_scroll_keeps, "tap_tooltip": check_tap_tooltip, "terrain_panel": check_terrain_panel}


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--base", default="http://127.0.0.1:8001")
    ap.add_argument("--out", default="", help="folder for screenshots (none saved if omitted)")
    ap.add_argument("--devices", default="iphone,pixel", help=f"comma list of {', '.join(DEVICES)}")
    ap.add_argument("--only", default="", help="comma list of: audit, " + ", ".join(CHECKS))
    ap.add_argument("--browser", default="msedge", help="msedge, chrome, or chromium (Playwright's own download)")
    ap.add_argument("--json", default="", help="also write the audit rows here")
    a = ap.parse_args()
    for stream in (sys.stdout, sys.stderr):                                   # page text has arrows and quotes; a Windows console is not UTF-8
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        sys.exit("Playwright is not installed: python -m pip install playwright  (it drives the Edge/Chrome you already have)")
    devices = [d for d in a.devices.split(",") if d]
    want = set(filter(None, a.only.split(","))) or {"audit", *CHECKS}
    out = Path(a.out) if a.out else None
    if out:
        out.mkdir(parents=True, exist_ok=True)
    failed = 0
    with sync_playwright() as pw:
        args = ["--use-angle=swiftshader", "--enable-unsafe-swiftshader", "--ignore-gpu-blocklist"]      # WebGL without a GPU (the 3D terrain view)
        browser = pw.chromium.launch(headless=True, args=args, **({} if a.browser == "chromium" else {"channel": a.browser}))
        if "audit" in want:
            rows = audit(pw, browser, a.base, devices, out)
            if a.json:
                Path(a.json).write_text(json.dumps(rows, indent=1), encoding="utf-8")
            for r in rows:
                flags = [k for k in ("overflow", "small_text", "small_targets", "errors") if r[k]] + (["SIDEWAYS"] if r["sideways"] else [])
                print(f"[{r['device']:9}] {r['page']:42} {'ok' if not flags else ', '.join(flags)}")
                for k in ("overflow", "small_text", "small_targets", "errors"):
                    for line in r[k]:
                        print(f"             {k}: {line}")
        for name, fn in CHECKS.items():
            if name not in want:
                continue
            for dev in devices:
                try:
                    ok, detail = fn(pw, browser, a.base, dev)
                except Exception as e:                                       # a check that cannot run is a failure
                    ok, detail = False, f"{type(e).__name__}: {str(e)[:200]}"
                failed += not ok
                print(f"CHECK {name:14} [{dev:9}] {'PASS' if ok else 'FAIL'}  {detail}")
        browser.close()
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
