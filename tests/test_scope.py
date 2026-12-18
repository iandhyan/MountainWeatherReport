"""Resort scope: the visitor picks resorts first, and every page follows the choice."""
import re
from pathlib import Path

from app.resorts import RESORTS, STATES, picker_payload

ROOT = Path(__file__).resolve().parent.parent
JS = ROOT / "static" / "js"
SHELL = (JS / "shell.js").read_text(encoding="utf-8")
CSS = (ROOT / "static" / "css" / "app.css").read_text(encoding="utf-8")


def src(name):
    return (JS / name).read_text(encoding="utf-8")


# ---------- the list the picker is built from ----------
def test_picker_lists_every_resort_under_a_known_state():
    p = picker_payload()
    states = {s["id"] for s in p["states"]}
    assert {"CO", "UT", "WY", "MT", "CA", "VT", "NH", "ME"} <= states
    assert [s["id"] for s in p["states"] if s["east"]] == ["VT", "NH", "ME"]
    assert [s["east"] for s in p["states"]] == sorted(s["east"] for s in p["states"])      # the West first, then New England
    assert len(p["resorts"]) == len(RESORTS) == len({r["id"] for r in p["resorts"]})
    assert all(r["state"] in states for r in p["resorts"])
    assert all(s["name"] and s["name"] != s["id"] for s in p["states"])          # a full name, not just the code


def test_every_listed_state_has_a_resort_and_colorado_comes_first():
    p = picker_payload()
    for s in p["states"]:
        assert any(r["state"] == s["id"] for r in p["resorts"])
    assert STATES[0] == "CO"                                                    # the state with the most resorts leads


def test_picker_payload_needs_no_forecast_data_and_carries_only_public_fields():
    r = picker_payload()["resorts"][0]
    assert set(r) == {"id", "name", "state", "lat", "lon", "elev_ft"}


# ---------- the shell ----------
def test_the_choice_travels_in_the_url_under_a_key_method_js_does_not_use():
    m = re.search(r"const KEYS = \{([^}]*)\}", SHELL)
    keys = dict(re.findall(r"(\w+): '(\w+)'", m.group(1)))
    assert keys["resorts"] == "sel"
    assert "getParam('r')" in src("method.js") and "r" not in keys.values()


def test_no_choice_yet_opens_the_picker_before_any_forecast_data_is_requested():
    start = SHELL[SHELL.index("async function start("):]
    assert start.index("ensureScope()") < start.index("waitReady()")
    assert "S.resorts === undefined" in SHELL and "showScopeGate" in SHELL


def test_picker_has_all_button_state_dropdowns_chips_and_load():
    pick = SHELL[SHELL.index("function scopePicker("):SHELL.index("function showScopeGate(")]
    assert "'All resorts'" in pick and "'details'" in pick and "pick-chip" in pick and "'Load'" in pick
    assert "loadBtn.disabled = !pending.size" in pick                           # nothing chosen, nothing to load
    assert "ROSTER.states" in pick                                              # one dropdown per state, from the server's list
    assert "'All West'" in pick and "'All East'" in pick


def test_changing_the_choice_redraws_the_page_the_way_the_page_asks():
    assert "PAGE.onScope" in SHELL and "scope-chip" in SHELL
    for name in ("outlook.js", "radar.js", "pattern.js", "performance.js"):
        assert "onScope()" in src(name), name


def test_reset_to_defaults_keeps_the_resort_choice():
    assert "resorts" not in re.search(r"const DEFAULTS = \{[^}]*\}", SHELL).group(0)


# ---------- every page follows the choice ----------
def test_data_pages_filter_to_the_chosen_resorts():
    for name in ("outlook.js", "resorts.js", "changes.js"):
        assert "inScope(" in src(name), name
    assert "scopedResorts()" in src("outlook.js") and "scopeBounds(" in src("outlook.js")
    assert "inScope(RID)" in src("resort.js")                                   # next and previous stay within the choice


def test_map_pages_show_and_zoom_to_the_chosen_resorts():
    assert "scopedResorts()" in src("radar.js") and "scopeBounds(" in src("radar.js")
    pattern = src("pattern.js")
    assert "inScope(" in pattern and "scopeBounds(" in pattern and "resorts: S.resorts.join" in pattern


def test_method_page_is_not_gated_on_a_choice():
    assert "scope: false" in src("method.js")


def test_picker_adds_no_outside_requests_and_has_a_phone_layout():
    block = CSS[CSS.index("10. resort scope"):]
    assert "http" not in block and "max-width: 640px" in block


def test_outlook_draws_one_map_layer_per_grid_and_tolerates_a_grid_with_no_data_yet():
    o = src("outlook.js")
    assert "region" in o and "/HTTP 404/" in o and "frs.map(" in o and "No map yet" in o


def test_a_choice_with_no_stored_forecast_says_so_instead_of_breaking():
    assert "showNoScopeData" in SHELL and "!scopedResorts().length" in SHELL
