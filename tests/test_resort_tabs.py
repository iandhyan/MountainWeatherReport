"""The resort page keeps a short row of top tabs; every view is still one click away and old ?tab= links still work."""
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
JS = (ROOT / "static" / "js" / "resort.js").read_text(encoding="utf-8")

# every view the page had when each one was its own tab (?tab=<id> links may point at any of them)
VIEWS = {"daily", "hourly", "timing", "buildup", "temp", "snowline", "hrrr", "models", "changes", "terrain"}


def _groups():
    block = JS[JS.index("const GROUPS = ["):]
    block = block[:block.index("];") + 2]
    return re.findall(r"\{ id: '(\w+)', label: '[^']+', views: \[(.*?)\] \}", block)


def test_at_most_five_top_tabs():
    groups = _groups()
    assert 1 < len(groups) <= 4, groups                                    # a fifth, Conditions, is added for terrain resorts
    assert len(groups) + 1 <= 5


def test_every_view_is_still_reachable():
    ids = {v for _, views in _groups() for v in re.findall(r"\['(\w+)', '", views)}
    ids.add("terrain")                                                    # the Conditions group, for resorts on the Terrain page
    assert VIEWS <= ids, VIEWS - ids
    assert "const CONDITIONS = { id: 'conditions', label: 'Open terrain', views: [['terrain', 'Terrain']] };" in JS
    assert "tids.has(RID) ? [...GROUPS, CONDITIONS] : GROUPS" in JS       # only resorts with a map; one view, so no switch
    for v in VIEWS:                                                       # and each one is still drawn
        assert f"tab === '{v}'" in JS or v == "changes", v
    assert "else await drawChanges(" in JS                                # changes is the chain's last branch


def test_the_tab_parameter_names_a_view_not_a_group():
    assert "setParam('tab', k)" in JS
    assert "g.views[0][0]" in JS                                           # a top tab opens its group's first view
    assert "groups.find((g) => g.views.some(([k]) => k === want))" in JS   # ?tab=changes finds the Models group


def test_snotel_is_not_on_the_resort_page():
    charts2 = (ROOT / "static" / "js" / "charts2.js").read_text(encoding="utf-8")
    assert "observed" not in JS.lower() and "snotel" not in JS.lower()
    assert "drawObserved" not in charts2 and "/api/observed" not in JS
