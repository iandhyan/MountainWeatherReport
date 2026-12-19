"""The website's advertisement clip (scripts/make_site_ad.py): its timing and how its frames are put together. No browser."""
from __future__ import annotations

import io
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent


@pytest.fixture(scope="module")
def ad():
    pytest.importorskip("PIL.Image")
    sys.path.insert(0, str(ROOT / "scripts"))
    import make_site_ad
    return make_site_ad


def _screen(ad, colour, height=1600):
    from PIL import Image
    png = io.BytesIO()
    Image.new("RGB", (780, height), colour).save(png, "PNG")
    return ad.Screen(png.getvalue(), 84, 400)


def test_the_clip_is_a_short_highlight_with_its_parts_in_order(ad):
    assert 3 <= len(ad.times()) / ad.FPS <= 5
    assert 0 < ad.FORECAST_AT < ad.MAP_AT < ad.GROW_FROM < ad.GROW_TO < ad.NAME_AT < ad.SECONDS
    assert [at for at, _ in ad.HEADINGS] == [0, ad.FORECAST_AT, ad.MAP_AT]


def test_the_map_starts_in_the_phone_and_ends_filling_the_frame(ad):
    assert ad.screen_rect(ad.MAP_AT) == ad.SCREEN
    assert ad.screen_rect(ad.SECONDS) == (0, 0, ad.W, ad.H)
    assert ad.screen_rect(0)[1] >= ad.H                      # the phone comes up from below


def test_every_frame_is_drawn_at_full_size_and_shows_its_part(ad):
    from PIL import Image
    jacket = Image.new("RGB", (ad.W, ad.H), "#002868")
    maps = {t: Image.new("RGB", (1080, 1350), "#00ff00") for t in ad.times() if t >= ad.MAP_AT}
    out = list(ad.frames(jacket, _screen(ad, "#ff0000"), _screen(ad, "#0000ff"), maps))
    assert len(out) == len(ad.times()) and {f.size for f in out} == {(ad.W, ad.H)}
    middle = (ad.W // 2, 900)
    at = lambda t: out[round(t * ad.FPS)].getpixel(middle)
    assert at(1.0) == (255, 0, 0) and at(2.4) == (0, 0, 255)          # the overview, then the forecast
    assert at(3.8) == (0, 255, 0)                                     # the map, over the whole frame
    assert out[round(3.8 * ad.FPS)].getpixel((5, 600)) == (0, 255, 0)
    assert at(ad.SECONDS - 0.05)[1] < 120                             # dimmed behind the name


def test_the_clip_and_its_stills_have_their_own_folders(ad):
    assert ad.parse(["--base", "http://x/"]).out == "share_out/promo"
    assert ad.parse(["--base", "http://x", "--stills"]).out == "share_out/design/promo"
    assert ad.parse(["--base", "http://x/"]).base == "http://x"
    assert ad.main(["--base", "ftp://x"]) == ad.ms.EXIT_START
