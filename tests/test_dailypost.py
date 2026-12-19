"""The daily "what's open" video for X and Facebook: the counts, the reasons not to build it, the cover, the encoder arguments and
the build's wiring. No browser, encoder or network is used."""
from __future__ import annotations

import base64
import importlib.util
import io
import json
import math
import re
import sys
import time
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

from app import dailycover as dc
from app import dailypost as dp

ROOT = Path(__file__).resolve().parent.parent
NOW = 1_000_000.0


def load():
    spec = importlib.util.spec_from_file_location("make_daily_post", ROOT / "scripts" / "make_daily_post.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


mdp = load()


def item(name, kind="trail"):
    return {"kind": kind, "name": name, "difficulty": None}


def window(key, opened=(), closed=(), label=None, ids=()):
    return {"key": key, "base": "2026-12-17", "label": label or f"since {'yesterday' if key == 'yesterday' else 'Sunday'}",
            "opened": list(opened), "closed": list(closed), "ids": list(ids)}


def row(rid="copper", name="Copper Mountain", runs=(52, 166), lifts=(13, 23), windows=None, day="2026-12-18", changes_day=None,
        fetched=NOW - 600):
    if windows is None:
        windows = [window("yesterday", [item("A"), item("B")], [item("C")]),
                   window("sunday", [item("A"), item("B"), item("D"), item("E"), item("F"), item("L1", "lift")])]
    return dp.resort_row(rid, {"today": changes_day or day, "windows": windows},
                         {"days": [{"day": day, "trail": list(runs), "lift": list(lifts)}]},
                         {"resort": {"name": name}, "fetched": fetched})


def ranked(*ids):
    """Rows for a cover: the first is the most open."""
    return [row(rid, rid.title(), runs=(60 - i, 100)) for i, rid in enumerate(ids)]


def cover(rows):
    return dc.cover_html(rows, {r["id"]: b"png" for r in rows}, [("Barlow", 800, "QUJD")])


# ---------- the numbers ----------
def test_the_three_parts_never_overlap_and_add_up_to_what_is_open():
    r = row()
    assert r["runs"] == {"open": 52, "total": 166, "yesterday": 2, "sunday": 3, "already": 47, "closed": 1}   # A and B count once
    assert r["lifts"] == {"open": 13, "total": 23, "yesterday": 0, "sunday": 1, "already": 12, "closed": 0}
    for part in (r["runs"], r["lifts"]):
        assert part["already"] + part["sunday"] + part["yesterday"] == part["open"]


def test_on_a_monday_there_is_one_window():
    r = row(windows=[window("yesterday", [item("A")])])
    assert r["runs"]["yesterday"] == 1 and r["runs"]["sunday"] == 0 and r["runs"]["already"] == 51


def test_the_mountain_marks_what_opened_today_apart_from_earlier_this_week():
    art = dp.art_inputs({"windows": [window("yesterday", ids=["a"]), window("sunday", ids=["a", "b"])]},
                        {"features": [{"id": "a", "status": "open"}, {"id": "c", "status": "closed"}]})
    assert art == {"status": {"a": "open", "c": "closed"}, "today_ids": {"a"}, "week_ids": {"b"}}


def test_most_open_runs_first_then_lifts_then_name():
    rows = [row("a-basin", "Arapahoe Basin", (10, 155)), row("winter-park", "Winter Park", (41, 172), (12, 26)),
            row("copper", "Copper Mountain", (41, 166), (13, 23)), row("z", "Zed", (41, 100), (12, 20))]
    assert [r["id"] for r in dp.rank(rows)] == ["copper", "winter-park", "z", "a-basin"]


def test_a_good_day_has_no_problems():
    assert dp.check([row()], "2026-12-18", NOW) == []


@pytest.mark.parametrize("kwargs, words, forcible", [
    ({"day": "2026-12-17"}, "not today", True),
    ({"fetched": NOW - 4 * 3600}, "last checked 4 h ago", True),
    ({"fetched": None}, "no status check", True),
    ({"lifts": (0, 0)}, "lifts have not been polled", True),
    ({"windows": []}, "no earlier day", False),
    ({"changes_day": "2026-12-19"}, "changed while it was being read", False),
    ({"runs": (1, 166)}, "do not agree", False),
])
def test_each_reason_not_to_post(kwargs, words, forcible):
    problems = dp.check([row(**kwargs)], "2026-12-18", NOW)
    assert any(words in why and f is forcible for why, f in problems), problems


def test_a_resort_with_no_lifts_open_is_not_mistaken_for_unpolled_lifts():
    assert dp.check([row(lifts=(0, 23), windows=[window("yesterday")])], "2026-12-18", NOW) == []


# ---------- the cover ----------
def test_the_tickets_hang_most_open_first_with_the_date():
    page, _, _ = cover([row("copper", "Copper Mountain"), row("arapahoe-basin", "Arapahoe Basin", (10, 155))])
    assert "Open today" in page and "Fri Dec 18" in page and "DEC 18" in page
    assert ">Copper</h2>" in page and ">A-Basin</h2>" in page
    assert page.index('data-id="arapahoe-basin"') < page.index('data-id="copper"')     # drawn first, so it hangs behind


@pytest.mark.parametrize("count", [1, 3, 4, 6])
def test_nothing_on_the_video_speaks_of_slides_or_swiping(count):
    page, band, _ = cover(ranked(*[f"r{i}" for i in range(count)]))
    for text in (page, band, *dc.ticket_layers(row(), [], {"scheduled", "hold"})):
        assert not re.search(r"(?i)swipe|SLIDE \d|class=\"slide\"", text)


def test_one_bar_per_open_run_in_the_colour_of_when_it_opened():
    page, _, _ = cover([row()])
    bars = re.findall(r'<b style="width:[\d.]+px;background:(#\w+)">', page)
    colours = {key: colour for key, colour, _ in dc.TIERS}
    assert [bars.count(colours[k]) for k in ("already", "sunday", "yesterday")] == [47, 3, 2]
    assert colours["yesterday"] == "#12a84f"             # new today is green: red reads as bad (owner)


def test_the_cover_asks_no_outside_host_and_escapes_a_resort_name():
    page, band, _ = cover([row("zz", '<img src=x onerror=1> "Peak"')])
    for text in (page, band):
        assert not re.search(r"(src|href)=[\"']?https?:|url\(https?:|@import", text)
    assert "<img src=x" not in page and "&lt;img src=x" in page


def test_up_to_six_tickets_fit_one_frame_and_seven_scroll():
    for count in (1, 2, 3, 4, 5, 6):
        assert dc.page_height(count) == dc.FRAME
        spots, size = dc.places(count)
        for spot in spots:
            for x in (-120, 120):
                for y in (-120, 120):
                    px, py = dc.corner(spot, size, x, y)
                    assert 0 <= px <= dc.W and dc.HEAD <= py <= dc.FRAME
    assert dc.page_height(7) > dc.FRAME and dc.page_height(10) > dc.page_height(7)


def test_the_shell_is_the_states_flag_and_only_colorado_wears_the_c():
    colorado, _, _ = cover([row("copper")])
    utah, _, _ = cover([row("alta", "Alta")])
    assert 'class="crest"' in colorado and dc.SHELLS["CO"][0] in colorado
    assert 'class="crest"' not in utah and dc.SHELLS["UT"][0] in utah


def test_the_fonts_are_in_the_repo_with_their_licences():
    for _, _, name in mdp.FONTS:
        assert (mdp.FONT_DIR / name).read_bytes()[:4] == b"\x00\x01\x00\x00"       # a TrueType file
    for licence in ("OFL-BarlowCondensed.txt",):
        assert "SIL OPEN FONT LICENSE" in (mdp.FONT_DIR / licence).read_text(encoding="utf-8")


def test_the_mountain_is_drawn_from_the_resorts_own_map_data():
    pytest.importorskip("scipy")
    image = pytest.importorskip("PIL.Image")
    import sys
    sys.path.insert(0, str(ROOT / "scripts"))
    import ticket_art
    geo = json.loads((ROOT / "static/data/terrain/copper.geojson").read_text(encoding="utf-8"))["features"]
    trails = [f["properties"]["id"] for f in geo if f["properties"]["kind"] == "trail"]
    png = ticket_art.render(ROOT, "copper", {i: "open" for i in trails}, set(trails), set(), 0, dc.ART_W, dc.ART_H)
    drawn = image.open(io.BytesIO(png))
    assert drawn.size == (dc.ART_W, dc.ART_H) and drawn.mode == "RGBA"
    greens = sum(1 for r, g, b, a in drawn.getdata() if a > 250 and abs(r - 18) < 12 and abs(g - 168) < 12 and abs(b - 79) < 12)
    assert greens > 100


def test_the_style_is_flat_and_every_state_keeps_its_own_colours():
    for rid, state in (("copper", "CO"), ("alta", "UT")):
        page, _, _ = cover([row(rid, rid.title())])
        under, _ = dc.ticket_layers(row(rid, rid.title()), [])
        for text in (page, under):
            assert "text-shadow" not in text and "Slab" not in text and "ripstop" not in text
            assert f'style="background:{dc.SHELLS[state][0]}"' in text                            # the band across every ticket
            assert all(f"background:{colour}" in text for colour in dc.STRIPES[state])


# ---------- the mountain screens ----------
def test_each_resort_is_eight_seconds_at_the_default_speed():
    a = mdp.parse(["--base", "http://x"])
    assert a.frames / a.fps + 0.8 == pytest.approx(8.0)



def test_a_resorts_ticket_has_a_greyscale_foot_with_brackets_under_what_is_new():
    under, over = dc.ticket_layers(row(), [("Barlow", 800, "QUJD")], {"open", "scheduled"})
    for words in (">Copper</h2>", "FRI DEC 18", "52 RUNS<br>13 LIFTS<br>OPEN", ">2 runs since yesterday</text>",
                  ">3 runs and 1 lift since Sunday</text>", "snow by elevation"):
        assert words in under
    assert "run difficulty" not in under                              # the owner had the blurb taken out
    assert f'class="fold big" style="background:{dc.SHELLS["CO"][0]}"' in under     # the jacket's colour across the top
    bars = re.findall(r'<rect x="[\d.]+" y="0" width="[\d.]+" height="26" fill="(#\w+)"/>', under)
    assert [bars.count(dc.GREYS[k]) for k in ("already", "sunday", "yesterday")] == [47, 3, 2]
    assert all(c[1:3] == c[3:5] == c[5:7] for c in dc.GREYS.values())              # greys only
    assert under.count(" V29") == 2                                   # the two |____| brackets
    assert 'class="crest"' in over and 'class="crest"' not in under
    assert 'class="crest"' not in dc.backdrop_html([])                # the patch travels with the ticket, not the shell behind it


def test_expected_is_the_one_dashed_key_in_the_maps_own_colour():
    quiet = row(windows=[window("yesterday")])
    none, _ = dc.ticket_layers(quiet, [], {"open", "closed"})
    assert "Expected to open" not in none and "New lift" not in none
    for statuses in ({"scheduled"}, {"hold"}, {"scheduled", "hold"}):
        under, _ = dc.ticket_layers(quiet, [], statuses)
        assert under.count("Expected to open") == 1 and dc.EXPECTED_COLOUR in under
        assert "On hold" not in under and "Scheduled" not in under          # only open, closed, expected
    changed, _ = dc.ticket_layers(quiet, [], {"hold"}, {"scheduled": "#c2185b", "hold": "#d98e04"})
    assert "#c2185b" in changed and "#d98e04" not in changed
    lift, _ = dc.ticket_layers(row(), [])                                # row() has a lift opened since Sunday
    assert "New lift" in lift and dc.NEW_LIFT in lift
    js = (ROOT / "static/js/terrain.js").read_text(encoding="utf-8")
    assert re.search(r"\bWAIT = '#", js) and re.search(r"\bSCHED = '#", js)                      # what HANDLES_JS reads
    for name in ("['wait'", "['sched'", "['lift-open'", "['lift-closed'", "['lift-wait'", "class: 'tlabel'", "`t3-${c}`"):
        assert name in js                                                   # what CLEAR_JS and CLEAR_CSS restyle


def test_every_frame_gets_a_solid_base_with_a_flat_floor():
    ran = []

    class Page:
        def add_style_tag(self, content):
            pass

        def evaluate(self, js):
            ran.append(js)

    mdp.clear_the_page(Page())
    assert ran == [mdp.CLEAR_JS, mdp.FLOOR_JS]                             # the floor wraps the frame the camera move has wrapped
    assert "clipPath" in mdp.FLOOR_JS and "z-index:-1" in mdp.FLOOR_JS and mdp.WALL in mdp.FLOOR_JS and "__WALL__" not in mdp.FLOOR_JS
    library = (ROOT / "static/vendor/maplibre/maplibre-gl.js").read_text(encoding="utf-8")
    assert "getMeshFrameDelta" in library and f"Object.getPrototypeOf(map.terrain).getMeshFrameDelta = () => {mdp.SKIRT};" in mdp.CLEAR_JS    # shallow tile skirts
    js = (ROOT / "static/js/terrain.js").read_text(encoding="utf-8")
    for name in ("TI_OUT", "TI_KEEP", "TI_FADE", "T3EXAG"):                # what HANDLES_JS reads for the block's outline and height
        assert re.search(rf"\b{name} = ", js) and name in mdp.HANDLES_JS
    assert "field: TISL.field" in js and "return { at, sd, dh, rect, k," in js
    assert "return tiPercentile(on.length ? on : all, 0.05)" in js and "p === 0.05 ? 0 : p" in mdp.HANDLES_JS       # the lower base


def test_the_frame_wait_is_the_pages_own_without_the_hidden_names():
    js = (ROOT / "static/js/terrain.js").read_text(encoding="utf-8")
    rebuild = "T3.setTerrain({ source: 'dem', exaggeration: T3EXAG });"
    assert "async function tshareSettle()" in js and rebuild in js and "TSHERR" in js
    assert "tshareSettle = async () => {" in mdp.HANDLES_JS and rebuild in mdp.HANDLES_JS and "tlabelsLayout" not in mdp.HANDLES_JS


def test_a_swinging_lap_has_every_angle_twice():
    frames = mdp.LAP_FRAMES
    taken = [mdp.twin(i, frames) for i in range(frames)]
    assert len(set(taken)) == frames // 2 + 1 and all(t <= i and taken[t] == t for i, t in enumerate(taken))
    for i, t in enumerate(taken):
        assert math.sin(2 * math.pi * i / frames) == pytest.approx(math.sin(2 * math.pi * t / frames), abs=1e-9)
    assert [mdp.twin(i, 25) for i in range(25)] == list(range(25))             # an odd lap has no pairs


def test_a_swing_takes_each_angle_once_with_the_quick_screenshot(monkeypatch, tmp_path):
    from types import ModuleType, SimpleNamespace
    turned, shots = [], []

    class Session:
        def send(self, method, params=None):
            if method != "Page.captureScreenshot":
                return {}
            assert params["optimizeForSpeed"] and params["clip"] == {"x": 0, "y": 0, "width": 540, "height": 675, "scale": 2.6}
            shots.append(turned[-1])
            return {"data": base64.b64encode(str(turned[-1]).encode()).decode()}

    class Page:
        viewport_size = {"width": 540, "height": 675}
        set_default_timeout = on = goto = wait_for_function = lambda self, *a, **k: None

        def evaluate(self, js, arg=None):
            if arg is not None:
                turned.append(arg)
            if js == "window.__share.info":
                return {"resort": "Copper", "rows": [], "zoom": 12.0, "bearing": 0}
            return "a GPU" if "getContext" in js else None

    page = Page()
    context = SimpleNamespace(new_page=lambda: page, new_cdp_session=lambda p: Session())
    browser = SimpleNamespace(new_context=lambda **k: context, close=lambda: None)

    class Playwright:
        chromium = SimpleNamespace(launch=lambda **k: browser)
        __enter__ = lambda self: self
        __exit__ = lambda self, *a: False

    fake = ModuleType("playwright.sync_api")
    fake.sync_playwright = Playwright
    monkeypatch.setitem(sys.modules, "playwright", ModuleType("playwright"))
    monkeypatch.setitem(sys.modules, "playwright.sync_api", fake)
    a = SimpleNamespace(base="http://x", resort="copper", size=1080, height=1350, frames=24, browser="msedge", software=False, dpr=2.6,
                        transparent=True, quick=True, twin=lambda i: mdp.twin(i, 24))
    mdp.ms.capture(a, tmp_path)
    assert len(list(tmp_path.glob("f*.png"))) == 24 and len(shots) == 13
    for i in range(24):
        assert (tmp_path / f"f{i:04d}.png").read_bytes() == (tmp_path / f"f{mdp.twin(i, 24):04d}.png").read_bytes()


def test_on_the_map_there_are_no_names_and_a_new_lift_is_a_brighter_red():
    assert ".tlabel{display:none!important}" in mdp.CLEAR_CSS
    assert f"['case', ['==', ['get', 'dim'], 1], '{dc.OPEN_LIFT}', '{dc.NEW_LIFT}']" in mdp.CLEAR_JS
    assert len({dc.OPEN_LIFT, dc.NEW_LIFT, mdp.LIFT_SHUT}) == 3
    under, _ = dc.ticket_layers(row(), [])
    assert "Open lift" in under and dc.OPEN_LIFT in under
    assert "say('t3-lift-closed', 'line-color'" in mdp.CLEAR_JS and "['t3-wait', 't3-lift-wait']" in mdp.CLEAR_JS


def test_a_new_run_lies_on_a_steady_white_band_and_the_ticket_says_so():
    under, _ = dc.ticket_layers(row(), [])
    assert "New run</span>" in under and dc.NEW_EDGE in under
    old, _ = dc.ticket_layers(row(windows=[window("yesterday", [])]), [])
    assert "New run" not in old
    assert "'daily-new'" in mdp.CLEAR_JS and "['get', 'fresh']" in mdp.CLEAR_JS and "window.__share.frame = " in mdp.CLEAR_JS
    assert "say(id, 'line-opacity'" not in mdp.CLEAR_JS                  # steady: repainting it every frame slowed the render
    js = (ROOT / "static/js/terrain.js").read_text(encoding="utf-8")
    assert "fresh" in js and "frame: tshareFrame" in js                     # what the band hangs on


def test_the_pass_is_named_in_words_and_picks_the_resorts():
    a = mdp.parse(["--base", "http://x"])
    assert a.ski_pass == "ikon" and a.resorts == ["copper", "winter-park", "eldora", "arapahoe-basin", "steamboat"] and a.hold == 2.0
    assert mdp.parse(["--base", "http://x", "--pass", "epic"]).resorts == ["vail", "breckenridge", "keystone", "beaver-creek", "telluride",
                                                                  "crested-butte"]
    for _, ids in dp.PASSES.values():
        assert dc.page_height(len(ids)) == dc.FRAME                          # every pass's cover fits one screen
        for rid in ids:
            assert (ROOT / f"static/data/terrain/{rid}.geojson").exists()
    page, _, _ = dc.cover_html([row()], {"copper": b"png"}, [], "Ikon")
    under, over = dc.ticket_layers(row(), [], pass_name="Ikon")
    assert "Open on Ikon" in page and "IKON PASS" in under
    for sewn in (page, over):                                              # a patch on the jacket, on the cover and every ticket
        assert sewn.count('class="passpatch"') == 1 and ">IKON</text>" in sewn and ">PASS</text>" not in sewn
    assert 'class="passpatch"' not in cover([row()])[0] + dc.backdrop_html([])


def test_every_ticket_on_the_cover_can_swing_and_the_hem_waits_for_the_foot():
    page, _, _ = cover(ranked("a", "b", "c"))
    assert page.count('<div class="sway"') == 3 and page.count('<g class="sway"') == 3
    assert "rotate(" in dc.SWAY_JS and f"{dc.HX} {dc.HY}" in dc.SWAY_JS
    hem = f'height="6" fill="{dc.SHELLS["CO"][3]}"'
    assert hem not in page and hem not in dc.backdrop_html([])
    assert hem in dc.backdrop_html([], hem=True)


def test_a_day_with_nothing_new_since_yesterday_has_one_bracket():
    under, _ = dc.ticket_layers(row(windows=[window("yesterday"), window("sunday", [item("D")])]), [])
    assert under.count(" V29") == 1 and "since yesterday" not in under


def test_a_ticket_escapes_what_the_site_sends():
    odd = row("zz", '<b onload=1>', windows=[window("yesterday", [item("A")], label="<img src=x>")])
    under, _ = dc.ticket_layers(odd, [], {"hold"}, {"hold": '"><script>'})
    assert "<img src=x>" not in under and "<b onload" not in under and "<script>" not in under and "&lt;img src=x&gt;" in under


def frames_module():
    pytest.importorskip("PIL.Image")
    spec = importlib.util.spec_from_file_location("daily_frames", ROOT / "scripts" / "daily_frames.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_one_scale_and_place_for_the_whole_turn_and_no_angle_is_cut():
    df = frames_module()
    front, side, tall = (420, 400, 920, 700), (100, 420, 1300, 720), (450, 150, 950, 900)
    for boxes in ([front], [front, side], [front, tall], [front, side, tall]):
        scale, x, y = df.fit(boxes, (1404, 1755))
        for left, top, right, bottom in boxes:
            assert df.SIDE - 1 <= x + scale * left and x + scale * right <= df.W - df.SIDE + 1
            assert df.TOP - 1 <= y + scale * top and y + scale * bottom <= df.BOTTOM - df.FOOT + 1
        assert x + scale * 702 == pytest.approx(df.W / 2, abs=1)         # the camera turns about the middle of the picture
    assert df.fit([front, side], (1404, 1755))[0] == pytest.approx((df.W / 2 - df.SIDE) / (702 - 100))   # as large as the widest angle allows
    assert df.fit([front, tall], (1404, 1755))[0] == pytest.approx((df.BOTTOM - df.FOOT - df.TOP) / 750)  # or the tallest


def mountain_png(path, shift=0, clear=True):
    image = pytest.importorskip("PIL.Image")
    im = image.new("RGBA", (1404, 1755), (0, 0, 0, 0 if clear else 255))
    im.paste((200, 200, 200, 255), (400 + shift, 500, 1000 + shift, 900))
    im.save(path)
    return path


def test_down_the_jacket_to_each_ticket_and_every_mountain_makes_a_full_turn(tmp_path):
    df = frames_module()
    image = pytest.importorskip("PIL.Image")
    image.new("RGB", (df.W, df.H), (0, 40, 100)).save(tmp_path / "back.png")
    image.new("RGB", (df.W, df.H), (0, 90, 40)).save(tmp_path / "foot.png")
    image.new("RGBA", (df.W, df.H)).save(tmp_path / "clear.png")
    resorts = []
    for n in range(2):
        frames = [mountain_png(tmp_path / f"m{n}_{i}.png", shift=i) for i in range(4)]
        resorts.append(df.Resort(tmp_path / "clear.png", tmp_path / "clear.png", frames))
    cover = [image.new("RGB", (df.W, df.H), "red")] * 3
    out = list(df.timeline(iter(cover), (tmp_path / "back.png", tmp_path / "foot.png"), resorts, 5))   # 5 fps: a slide is 4 frames
    assert len(out) == 3 + 2 * (4 + 4) and all(f.size == (df.W, df.H) and f.mode == "RGB" for f in out)
    assert out[0].getpixel((5, 5)) == (255, 0, 0) and out[-1].getpixel((5, 5)) == (0, 90, 40)     # the last screen has the hem
    assert out[3 + 4].getpixel((5, 5)) == (0, 40, 100)
    assert df.hop(0) == 0 and df.hop(1) == pytest.approx(1) and max(df.hop(i / 50) for i in range(51)) > 1.01       # it bounces
    assert out[-1].getpixel((df.W // 2, (df.TOP + df.BOTTOM - df.FOOT) // 2))[0] > 150   # the mountain is in the ticket's sky
    assert df.lap_index(-1, 360) == 359 and df.lap_index(360, 360) == 0
    assert df.ease(0) == 0 and df.ease(1) == 1 and df.ease(0.5) == pytest.approx(0.5)


def test_a_mountain_with_a_solid_background_is_refused(tmp_path):
    df = frames_module()
    clear = mountain_png(tmp_path / "clear.png")
    with pytest.raises(ValueError, match="see-through"):
        df.Resort(clear, clear, [mountain_png(tmp_path / "solid.png", clear=False)])


def test_a_tall_cover_rolls_down_with_its_title_pinned(tmp_path):
    df = frames_module()
    image = pytest.importorskip("PIL.Image")
    page = image.new("RGB", (df.W, df.H + 600), "blue")
    page.paste((0, 255, 0), (0, df.H, df.W, df.H + 600))
    page.save(tmp_path / "cover.png")
    image.new("RGB", (df.W, 200), "red").save(tmp_path / "band.png")
    out = list(df.cover_frames([tmp_path / "cover.png"], tmp_path / "band.png", 1.0, 3.0, 4))
    assert len(out) == 20
    assert out[0].getpixel((5, df.H - 5)) == (0, 0, 255) and out[-1].getpixel((5, df.H - 5)) == (0, 255, 0)
    assert out[0].getpixel((5, 5)) == out[-1].getpixel((5, 5)) == (255, 0, 0)
    assert len(list(df.cover_frames([tmp_path / "band.png"] * 4, None, 1.0, 0, 4))) == 4  # a short one plays its pictures


def test_the_raw_frames_are_encoded_to_a_video_every_platform_plays():
    cmd = frames_module().encode_cmd("ff", 30, "out.mp4")
    for need in ("rawvideo", "rgb24", "1080x1350", "libx264", "yuv420p", "+faststart"):
        assert need in cmd


def test_bad_arguments_and_an_unreadable_site_stop_before_any_browser(monkeypatch, capsys):
    monkeypatch.setattr(mdp.ms, "capture", lambda *a, **k: pytest.fail("no browser"))
    monkeypatch.setattr(mdp.ms, "fetch_json", lambda url, **k: (_ for _ in ()).throw(RuntimeError("could not read")))
    for argv in (["--base", "file:///x"], ["--base", "http://x", "--resorts", "../etc"], ["--base", "http://x", "--resorts", "copper,copper"]):
        assert mdp.main(argv) == mdp.ms.EXIT_START
    assert mdp.main(["--base", "http://127.0.0.1:1"]) == mdp.EXIT_NO_DATA
    assert "could not be read" in capsys.readouterr().out


def serve(monkeypatch, day, fetched, runs):
    """The site's answers for resorts with `runs` = {id: open runs}."""
    def fetch(url, **_):
        rid, _, what = url.split("/api/terrain/")[1].partition("/")
        if what == "changes":
            return {"today": day, "windows": [window("yesterday")]}
        if what == "history?days=3":
            return {"days": [{"day": day, "trail": [runs[rid], 100], "lift": [1, 2]}]}
        return {"resort": {"name": rid}, "fetched": fetched, "features": []}
    monkeypatch.setattr(mdp.ms, "fetch_json", fetch)


def test_an_old_status_stops_the_build(monkeypatch, capsys):
    serve(monkeypatch, "2020-01-01", 1.0, {"copper": 5})
    monkeypatch.setattr(mdp.ms, "capture", lambda *a, **k: pytest.fail("no browser"))
    assert mdp.main(["--base", "http://127.0.0.1:1", "--resorts", "copper"]) == mdp.EXIT_NOT_FIT
    assert "--force builds it anyway" in capsys.readouterr().out


def test_the_build_leaves_one_video_with_the_mountains_in_the_tickets_order(monkeypatch, tmp_path):
    day = datetime.now(ZoneInfo("America/Denver")).strftime("%Y-%m-%d")
    ids = ["copper", "winter-park", "arapahoe-basin"]
    serve(monkeypatch, day, time.time(), {rid: 10 + i for i, rid in enumerate(ids)})          # the last id is the most open
    captured = []

    def capture(a, frames, on_ready=None, on_page=None):
        assert a.transparent and a.quick and a.dpr > 2 and a.frames == mdp.LAP_FRAMES and on_ready and on_page is mdp.open_the_map
        captured.append(a.resort)
        (frames / "f0000.png").write_bytes(b"png")

    def make(a, ranked, inputs, fonts, covers, height, stage, frames_root, ffmpeg):
        mdp.capture_mountains(a, ranked, frames_root)
        (stage / mdp.VIDEO.format(a.ski_pass)).write_bytes(b"video")

    monkeypatch.setattr(mdp, "draw_mountains", lambda base, rows, inputs: {r["id"]: b"png" for r in rows})
    monkeypatch.setattr(mdp, "shoot_cover", lambda *a: None)
    monkeypatch.setattr(mdp.ms, "ffmpeg_exe", lambda: "ff")
    monkeypatch.setattr(mdp.ms, "capture", capture)
    monkeypatch.setattr(mdp, "make_video", make)

    assert mdp.main(["--base", "http://127.0.0.1:1", "--resorts", ",".join(ids), "--out", str(tmp_path)]) == mdp.ms.EXIT_OK
    assert [p.name for p in (tmp_path / day).iterdir()] == ["daily_ikon.mp4"]
    assert [p.name for p in tmp_path.iterdir()] == [day]                              # the staging folder is gone
    assert captured == ids[::-1]


def test_a_video_open_in_a_player_is_not_lost(tmp_path, monkeypatch):
    import os

    import make_daily_post as md

    built, out = tmp_path / "daily_ikon.mp4", tmp_path / "day"
    built.write_bytes(b"new")
    out.mkdir()
    (out / "daily_ikon.mp4").write_bytes(b"old")
    real = os.replace

    def locked(src, dst):
        if Path(dst).name == "daily_ikon.mp4":
            raise PermissionError(5, "Access is denied")
        real(src, dst)

    monkeypatch.setattr(md.os, "replace", locked)
    assert md.place(built, out).name == "daily_ikon_2.mp4"
    assert (out / "daily_ikon_2.mp4").read_bytes() == b"new"
    assert (out / "daily_ikon.mp4").read_bytes() == b"old"


def test_the_camera_swings_unless_runs_are_hidden_from_the_front():
    np = pytest.importorskip("numpy")
    pytest.importorskip("scipy")
    frames_module()                                                       # puts scripts/ on the path
    import camera_plan as cp

    def ridge(steep):                                                     # east to west at 39.5 N, falling away both sides
        return lambda lon, lat: 3000 - np.abs(lat - 39.5) * 110574 * steep

    def run(a, b):
        return {"properties": {"kind": "trail"}, "geometry": {"type": "LineString", "coordinates": [[-106, a], [-106, b]]}}

    south, north = run(39.499, 39.49), run(39.501, 39.51)
    assert cp.plan([south, south], ridge(0.6)) == (0, cp.SWING_DEG, 0.0)  # looking north, the way the runs climb
    front, half, hidden = cp.plan([south, south, south, north], ridge(0.6))                  # a steep back side is out of sight
    assert (front, half) == (0, None) and hidden == pytest.approx(0.25, abs=0.01)
    assert cp.plan([south, south, south, north], ridge(0.3)) == (0, cp.SWING_DEG, 0.0)       # a gentle one is still seen
    front, half, hidden = cp.plan([south] * 19 + [north], ridge(0.6))                        # a small one is not worth a turn
    assert half == cp.SWING_DEG and hidden == pytest.approx(0.05, abs=0.01)
    front, half, hidden = cp.plan([south, south, south, north], ridge(0.6), published=180)   # the published map's angle wins
    assert (front, half) == (180, None) and hidden == pytest.approx(0.75, abs=0.01)
    page = (ROOT / "static/js/terrain.js").read_text(encoding="utf-8")                  # the camera the page really uses
    assert f"TSHARE_PITCH = {90 - cp.ELEV_DEG}," in page and f"T3EXAG = {cp.EXAG}," in page
    assert "window.__view" in mdp.CLEAR_JS and "view.half * Math.sin" in mdp.CLEAR_JS and "view.front + 360 * lap" in mdp.CLEAR_JS


def test_a_map_that_fails_to_draw_is_tried_again(tmp_path, monkeypatch):
    from types import SimpleNamespace
    calls = []

    def capture(a, frames, on_ready=None, on_page=None):
        calls.append(a.resort)
        if len(calls) < mdp.MAP_TRIES:
            raise SystemExit(f"{mdp.ms.EXIT_NO_3D}: the page could not draw the 3D map")
        (frames / "f0000.png").write_bytes(b"png")

    monkeypatch.setattr(mdp.ms, "capture", capture)
    a = SimpleNamespace(base="http://x", frames=24, browser="msedge", software=False)
    (_, frames), = mdp.capture_mountains(a, [{"id": "copper", "name": "Copper"}], tmp_path)
    assert calls == ["copper"] * mdp.MAP_TRIES and len(frames) == 1
