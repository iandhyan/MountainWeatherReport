"""The phone experience keeps its promises. The behaviour itself is checked in a real (emulated) phone by scripts/mobile_check.py;
these tests hold the pieces that make it work, so a refactor cannot quietly take them out."""
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
JS = ROOT / "static" / "js"
CSS = (ROOT / "static" / "css" / "app.css").read_text(encoding="utf-8")
SHELL = (JS / "shell.js").read_text(encoding="utf-8")
TERRAIN = (JS / "terrain.js").read_text(encoding="utf-8")


def _rule(selector: str) -> str:
    """The declarations of the first rule whose selector list is exactly `selector`."""
    m = re.search(r"(?:^|\n)" + re.escape(selector) + r"\s*\{([^}]*)\}", CSS)
    assert m, selector
    return m.group(1)


# ---------- the page does not jump to the top ----------
def test_no_page_redraws_on_every_resize():
    """A phone's address bar sliding away resizes the window's height; a redraw then collapses the page and the scroll resets."""
    for p in JS.glob("*.js"):
        if p.name == "shell.js":
            continue
        for m in re.finditer(r"addEventListener\('resize', *\(\) *=> *\{[^\n]*\brender\(\)", p.read_text(encoding="utf-8")):
            raise AssertionError(f"{p.name}: a bare resize listener redraws the page: {m.group(0)[:80]}")
    for name in ("resort.js", "outlook.js"):
        assert "onWidthChange(" in (JS / name).read_text(encoding="utf-8"), name


def test_width_change_helper_ignores_height_only_resizes():
    body = SHELL[SHELL.index("function onWidthChange("):]
    body = body[:body.index("\n}\n")]
    assert "clientWidth" in body and "Math.abs(" in body              # compares widths, not the event itself
    assert "innerHeight" not in body


def test_a_redraw_keeps_the_readers_place():
    r = SHELL[SHELL.index("async function render()"):SHELL.index("function showBanner")]
    assert "scrollY" in r and "scrollTo(0, keep)" in r                  # put back after the draw
    assert "minHeight" in r                                             # and the page cannot collapse while it is fetched


# ---------- chart numbers work with a finger ----------
def test_touch_keeps_the_tooltip_and_lifts_it_clear_of_the_finger():
    assert "dispatchEvent(new PointerEvent('pointermove'" in SHELL      # a tap is passed to the chart as a move
    assert "stopImmediatePropagation" in SHELL and "'pointerleave'" in SHELL   # the lifted finger's leave is swallowed
    assert "pointercancel" in SHELL                                     # the browser taking the gesture to scroll dismisses it
    tip = SHELL[SHELL.index("function showTip("):SHELL.index("function hideTip(")]
    assert "if (TOUCH)" in tip and "y - hh - 30" in tip                 # above the finger, not under it


def test_charts_pan_only_vertically_so_a_sideways_drag_scrubs():
    assert "touch-action: pan-y" in CSS
    assert re.search(r'svg\[role="img"\][^{]*\{[^}]*touch-action: pan-y', CSS)
    # every chart that shows numbers on hover still hides them again, so the shared touch layer has something to call
    for p in JS.glob("*.js"):
        text = p.read_text(encoding="utf-8")
        if "showTip(" in text and p.name != "shell.js" and "pointermove" in text:
            assert "pointerleave" in text, p.name


# ---------- the app bar fits the screen ----------
def test_app_bar_cannot_push_the_page_wider_than_the_screen():
    assert "min-width: 0" in _rule(".nav") and "flex: 0 1 auto" in _rule(".nav")    # shrinks and scrolls inside the bar
    phone = CSS[CSS.index("@media (max-width: 700px) {"):]
    phone = phone[:phone.index("\n}\n")]
    assert "--nav-h: 84px" in phone and "flex-wrap: wrap" in phone       # two rows; the map pages subtract --nav-h
    assert "@media (max-height: 500px) { .appbar { position: relative; } }" in CSS


def test_map_pages_follow_the_visible_height():
    for sel in (".terrain-wrap", ".radar-wrap", "body.embed .terrain-wrap"):
        assert "100dvh" in _rule(sel), sel                                # the address bar changes vh; dvh follows it


# ---------- the Terrain panel can get out of the way ----------
def test_terrain_panel_folds_and_starts_folded_on_a_phone():
    p = TERRAIN[TERRAIN.index("function tpanel()"):TERRAIN.index("// ---------- 3D topo view")]
    assert "'aria-expanded'" in p and "'aria-controls': 'tp-body'" in p   # a real button, announced as one
    assert "class: 'tp-body'" in p and "hidden: !open" in p
    assert "matchMedia('(max-width: 640px), (max-height: 500px)')" in p                        # phone: folded unless the visitor chose otherwise
    assert "snow.terrain.panel" in p
    assert "if (!TEMBED) try { saved" in p and "if (!TEMBED) try { localStorage.setItem('snow.terrain.panel'" in p   # embedded: nothing remembered
    assert "TPANEL" in p                                                  # survives the panel being rebuilt for another resort or view
    # the header is what stays when folded
    for cls in (".terrain-panel .tp-toggle", ".terrain-panel .tp-body"):
        assert cls in CSS
    assert "min-height: 44px" in CSS[CSS.index("@media (pointer: coarse)"):]   # a thumb-sized header
