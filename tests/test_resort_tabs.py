"""The resort page keeps a short row of top tabs; every view is still one click away and old ?tab= links still work."""
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
JS = (ROOT / "static" / "js" / "resort.js").read_text(encoding="utf-8")

# every view the page had when each one was its own tab (?tab=<id> links may point at any of them)
VIEWS = {"daily", "hourly", "timing", "buildup", "temp", "snowline", "hrrr", "models", "observed", "changes", "terrain"}


def _groups():
    block = JS[JS.index("const GROUPS = ["):]
    block = block[:block.index("];") + 2]
    return re.findall(r"\{ id: '(\w+)', label: '[^']+', views: \[(.*?)\] \}", block)


def test_at_most_five_top_tabs():
    groups = _groups()
    assert 1 < len(groups) <= 5, groups


def test_every_view_is_still_reachable():
    ids = {v for _, views in _groups() for v in re.findall(r"\['(\w+)', '", views)}
    ids.add("terrain")                                                    # added to Conditions for resorts on the Terrain page
    assert VIEWS <= ids, VIEWS - ids
    assert "views: [...g.views, ['terrain', 'Terrain']]" in JS
    for v in VIEWS:                                                       # and each one is still drawn
        assert f"tab === '{v}'" in JS or v == "changes", v
    assert "else await drawChanges(" in JS                                # changes is the chain's last branch


def test_the_tab_parameter_names_a_view_not_a_group():
    assert "setParam('tab', k)" in JS
    assert "g.views[0][0]" in JS                                           # a top tab opens its group's first view
    assert "groups.find((g) => g.views.some(([k]) => k === want))" in JS   # ?tab=changes finds the Models group
