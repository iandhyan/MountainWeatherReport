"""The top bar stays short: a few links and two menus, every page still reachable, and the storm-track page has a plain name."""
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SHELL = (ROOT / "static" / "js" / "shell.js").read_text(encoding="utf-8")
PAGES = {"outlook", "resorts", "changes", "pattern", "radar", "terrain", "performance", "method"}
LINK = r"\['(\w+)', '(/\w*)', '([^']+)'\]"


def _nav():
    block = SHELL[SHELL.index("const NAV = ["):]
    return block[:block.index("}];") + 3]


def test_top_bar_has_at_most_five_entries():
    nav = _nav()
    menus = nav.count("{ label:")
    top_links = len(re.findall(LINK, nav[:nav.index("{ label:")]))
    assert menus == 2 and top_links + menus <= 5, (top_links, menus)


def test_every_page_is_still_reachable_from_the_bar():
    ids = {m[0] for m in re.findall(LINK, _nav())}
    assert ids == PAGES, ids ^ PAGES


def test_the_pattern_page_is_called_storm_tracks():
    assert "'Storm tracks'" in _nav() and "'Pattern'" not in _nav()
    assert "setTitle('Storm tracks'" in (ROOT / "static" / "js" / "pattern.js").read_text(encoding="utf-8")
    assert "<title>Storm tracks" in (ROOT / "static" / "pages" / "pattern.html").read_text(encoding="utf-8")


def test_a_menu_closes_on_escape_and_outside_click():
    assert "e.key === 'Escape'" in SHELL and "wrap.contains(e.target)" in SHELL
    assert "'aria-haspopup': 'menu'" in SHELL and "'aria-expanded'" in SHELL
