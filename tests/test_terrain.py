"""Terrain status: name matching, storage, the joined view, and the geometry files. Network-free."""
import collections
import json
import re
import sys
import subprocess
import shutil
import math

import pytest

from app import terrain
from app.archive import Archive


def feat(i, name, kind="trail", diff="intermediate"):
    return {"type": "Feature", "properties": {"id": i, "name": name, "kind": kind, "difficulty": diff},
            "geometry": {"type": "LineString", "coordinates": [[0, 0], [1, 1]]}}


def item(name, status="open", kind="trail", **kw):
    return {"kind": kind, "name": name, "status": status, "difficulty": None, "groomed": None, **kw}


GEO = {"type": "FeatureCollection", "features": [
    feat(1, "Sleepers"), feat(2, "Mary Jane Trail"), feat(3, "Cats & Dogs"), feat(4, "Zephyr Express", "lift", None),
    feat(5, "Gold Dust"), feat(6, "Gold Dust"), feat(7, "Unnamed-ish")]}


def test_norm_agrees_across_spellings():
    assert terrain.norm("Sleeper's Run") == terrain.norm("sleepers")
    assert terrain.norm("Cats & Dogs") == terrain.norm("Cats and Dogs")
    assert terrain.norm("Café  Trail") == "cafe"
    assert terrain.norm("Run II") == "2"           # filler dropped, roman numeral folded
    assert terrain.norm("") == ""


def test_exact_alias_fuzzy_and_unmatched():
    items = [item("Sleeper's Run"), item("Mary Jane", "closed"), item("Cats and Dogs", "hold"),
             item("Zephyr Express", "open", kind="lift"), item("Gold Dust", "open"),
             item("Gldust Gulch"), item("Brand New Chute")]
    v = terrain.build_view("x", items, GEO, aliases={terrain.norm("Gldust Gulch"): terrain.norm("Gold Dust")})
    by = {f["id"]: f for f in v["features"]}
    assert by[1]["status"] == "open" and by[1]["matched"] == "exact"
    assert by[2]["status"] == "closed"
    assert by[3]["status"] == "hold"
    assert by[4]["status"] == "open"                 # the lift
    assert by[5]["status"] == by[6]["status"] == "open"   # a trail drawn in two pieces: both take the status
    assert by[7]["status"] == "unknown" and by[7]["matched"] == "none"
    assert v["unmatched"] == ["Brand New Chute"]
    assert v["counts"]["trail"] == {"open": 4, "hold": 1, "scheduled": 0, "total": 6}
    assert v["counts"]["lift"] == {"open": 1, "hold": 0, "scheduled": 0, "total": 1}


def test_fuzzy_match_is_flagged_and_kinds_do_not_cross():
    v = terrain.build_view("x", [item("Sleeperss", "open")], GEO)
    assert {f["id"]: f["matched"] for f in v["features"]}[1] == "fuzzy"
    # a trail named like a lift must not light the lift
    v = terrain.build_view("x", [item("Zephyr Express", "open", kind="trail")], GEO)
    assert {f["id"]: f["status"] for f in v["features"]}[4] == "unknown"


def test_an_alias_target_may_be_spelled_a_little_differently():
    # one alias serves two spellings of the target (A-Basin: OSM "Chisolm Trail", printed "CHISHOLM")
    al = {terrain.norm("Big Chute"): terrain.norm("Mary Jayne Trail")}
    v = terrain.build_view("x", [item("Big Chute", "open")], GEO, aliases=al)
    assert {f["id"]: (f["status"], f["matched"]) for f in v["features"]}[2] == ("open", "alias")
    assert v["unmatched"] == []


def test_very_difficult_is_double_black():
    assert terrain.diff_of("Very Difficult") == "dbl"      # A-Basin's feed wording
    assert terrain.diff_of("Most Difficult") == "black"


def test_duplicate_rows_for_one_name_show_the_most_open():
    v = terrain.build_view("x", [item("Sleepers", "closed"), item("Sleepers", "open")], GEO)
    assert {f["id"]: f["status"] for f in v["features"]}[1] == "open"


VW_GEO = {"type": "FeatureCollection", "features": [
    feat(10, "Village Way"), feat(11, "Village Way"), feat(12, "Village Way"), feat(13, "Village Way"), feat(14, "To Village Way")]}
VW_ROWS = [item("Village Way - Bowl", "closed"), item("Village Way - Switchyard", "scheduled"), item("Village Way - Mountain Road", "open")]


def test_sections_of_one_run_each_light_their_own_pieces():
    sec = {terrain.skey("Village Way - Bowl"): frozenset({10}), terrain.skey("Village Way - Switchyard"): frozenset({11}),
           terrain.skey("Village Way - Mountain Road"): frozenset({12, 13})}
    v = terrain.build_view("x", VW_ROWS, VW_GEO, sections=sec)
    by = {f["id"]: f for f in v["features"]}
    assert [by[i]["status"] for i in (10, 11, 12, 13)] == ["closed", "scheduled", "open", "open"]
    assert by[12]["matched"] == "section" and by[14]["status"] == "unknown"      # a piece nobody listed stays unknown
    assert v["unmatched"] == []                                                 # a section row is never "not on the map"
    assert v["counts"]["trail"] == {"open": 1, "hold": 0, "scheduled": 1, "total": 3}      # counts still come from the feed's own rows


def test_without_sections_the_pieces_of_one_name_all_take_the_most_open_row():
    # the behaviour sections replace: any open section lit every Village Way line
    al = {terrain.norm(i["name"]): terrain.norm("Village Way") for i in VW_ROWS}
    v = terrain.build_view("x", VW_ROWS, VW_GEO, aliases=al)
    assert {f["id"]: f["status"] for f in v["features"]}[10] == "open"


def test_a_section_row_the_feed_drops_leaves_its_pieces_unknown():
    sec = {terrain.skey("Village Way - Bowl"): frozenset({10}), terrain.skey("Village Way - Tunnel"): frozenset({11})}
    v = terrain.build_view("x", [item("Village Way - Bowl", "open")], VW_GEO, sections=sec)
    assert {f["id"]: f["status"] for f in v["features"]}[11] == "unknown"


def test_section_rows_whose_names_differ_only_in_a_parenthesis_stay_apart():
    # norm() strips "(U)" / "(L)", so these two rows are one key there; sections key on the feed's own name
    assert terrain.norm("Bouncer (U)") == terrain.norm("Bouncer (L)")
    assert terrain.skey("Bouncer (U)") != terrain.skey("Bouncer (L)") and terrain.skey("  Bouncer   (U) ") == terrain.skey("bouncer (u)")
    geo = {"type": "FeatureCollection", "features": [feat(1, "Bouncer"), feat(2, "Bouncer")]}
    sec = {terrain.skey("Bouncer (U)"): frozenset({1}), terrain.skey("Bouncer (L)"): frozenset({2})}
    v = terrain.build_view("x", [item("Bouncer (U)", "closed"), item("Bouncer (L)", "open")], geo, sections=sec)
    assert {f["id"]: f["status"] for f in v["features"]} == {1: "closed", 2: "open"}
    v = terrain.build_view("x", [item("Bouncer (U)", "closed"), item("Bouncer (L)", "open")], geo)
    assert {f["id"]: f["status"] for f in v["features"]} == {1: "open", 2: "open"}     # without sections: the most open row wins


def test_a_row_with_no_labels_listed_is_matched_by_name_on_the_published_map(tmp_path, monkeypatch):
    # Copper prints "Bouncer" once for both sections: its rows have `ways` but no `labels`, so the label must not go blank
    sec = terrain.load_sections("copper")
    assert terrain.skey("Bouncer (U)") in sec["ways"] and terrain.skey("Bouncer (U)") not in sec["labels"]
    a = Archive(tmp_path / "a.db")
    terrain.store(a, "copper", [item("Bouncer (U)", "closed"), item("Bouncer (L)", "open")], now=1.0)
    lab = terrain.label_view(a, "copper")
    bouncer = [l["id"] for l in lab["labels"] if l["text"] == "Bouncer"]
    assert bouncer and all({f["id"]: f["status"] for f in lab["features"]}[i] == "open" for i in bouncer)


# ---- a run open only part of the way down: read from its note and the map, no per-run setup ----
def _x(i, name, xs, y=0.0, kind="trail"):
    """A line along y: (x in 0.0001 degrees) points, so a run and the trails that cross it can be laid out by hand."""
    return {"type": "Feature", "properties": {"id": i, "name": name, "kind": kind, "difficulty": "easy"},
            "geometry": {"type": "LineString", "coordinates": [[x * 1e-4, y] for x in xs]}}


def _cross(i, name, x):                           # a trail running across the run at x
    return {"type": "Feature", "properties": {"id": i, "name": name, "kind": "trail", "difficulty": "easy"},
            "geometry": {"type": "LineString", "coordinates": [[x * 1e-4, -1e-3], [x * 1e-4, 1e-3]]}}


RUN = _x(1, "Too Much", range(0, 101, 10))        # 11 vertices, vertex k at x = 10 k


def test_a_note_is_read_for_which_side_is_open_and_where_it_ends():
    t = terrain.stop_targets
    assert t("Upper Too Much is open to the traverse to Oh No Bowl. Alpine Lift is not open.") == ("upper", [("Oh No Bowl", False), ("the traverse", True)])
    assert t("Upper Cabin Shoot is open to the road with access to Slot Car Track.") == ("upper", [("Slot Car Track", False), ("the road", True)])
    assert t("Open from the top down to Easy Road then Easy Road to carefree") == ("upper", [("Easy Road", False)])
    assert t("Open to A-Road") == ("upper", [("A-Road", False)])
    assert t("Upper American Flyer to High Point Bypass") == ("upper", [("High Point Bypass", False)])
    assert t("Closed below the traverse") == ("upper", [("the traverse", True)])
    assert t("Open through Easy Road") == ("upper", [("Easy Road", False)])
    assert t("Closed above Easy Road") == ("lower", [("Easy Road", False)])
    assert t("Lower Drain Pipe is open from the traverse") == ("lower", [("the traverse", True)])
    assert t("Open below Skid Road") == ("lower", [("Skid Road", False)])
    for plain in ("CLOSES AT 3:00PM.", "Open in the morning, closed for race training in the afternoon.", "From Main Vein to East Village Only.",
                  "Open from Main Vein to East Village", "No access back to Center Village", "Lower Jack Rabbit is open to the public", ""):
        assert t(plain) is None, plain


def test_a_named_place_outranks_the_kind_of_trail():
    others = [_cross(2, "Oh No", 20), _cross(3, "Bee Traverse", 70)]
    note = "Upper Too Much is open to the traverse to Oh No Bowl. Alpine Lift is not open."
    assert terrain.stop_vertex(note, RUN["geometry"]["coordinates"], others) == (2, "Oh No", "upper")         # "Oh No Bowl" is where "Oh No" goes
    assert terrain.stop_vertex(note, RUN["geometry"]["coordinates"], others[1:]) == (7, "Bee Traverse", "upper")     # no such trail: the traverse


def test_a_generic_stop_is_never_a_closed_trail():
    others = [_cross(2, "Bee Traverse", 30), _cross(3, "Far Traverse", 70)]
    c, note = RUN["geometry"]["coordinates"], "Open to the traverse"
    assert terrain.stop_vertex(note, c, others) == (3, "Bee Traverse", "upper")                                     # first from the top
    assert terrain.stop_vertex(note, c, others, closed=frozenset({"bee traverse"})) == (7, "Far Traverse", "upper")
    assert terrain.stop_vertex(note, c, others, closed=frozenset({"bee traverse", "far traverse"})) is None


def test_a_named_stop_with_a_second_clause_and_the_resorts_own_spelling():
    others = [_cross(2, "Slot Car Track", 20), _cross(3, "EZ Road", 40), _cross(4, "EZ Road", 80)]
    c = RUN["geometry"]["coordinates"]
    assert terrain.stop_vertex("Open to the road with access to Slot Car Track.", c, others)[:2] == (2, "Slot Car Track")    # the named place
    assert terrain.stop_vertex("Open to the road.", c, others)[:2] == (4, "EZ Road")
    assert terrain.stop_vertex("Open from the top down to Easy Road", c, others) is None                      # the map says "EZ Road"
    assert terrain.stop_vertex("Open from the top down to Easy Road", c, others, {terrain.norm("Easy Road"): terrain.norm("EZ Road")})[:2] == (4, "EZ Road")


def test_no_stop_when_nothing_of_that_name_meets_the_run_or_it_meets_only_at_an_end():
    c = RUN["geometry"]["coordinates"]
    assert terrain.stop_vertex("Open to A-Road", c, [_cross(2, "EZ Road", 40)]) is None
    assert terrain.stop_vertex("Open to the traverse", c, [_cross(2, "Bee Traverse", 1)]) is None              # 1% down: not a stop
    assert terrain.stop_vertex("Open to the traverse", c, [{**_cross(2, "Bee Traverse", 50), "properties": {"id": 2, "name": "Bee Traverse", "kind": "lift"}}]) is None


def _split(items, geo):
    return terrain.build_view("x", items, {"type": "FeatureCollection", "features": geo})["features"][0].get("split")


def test_build_view_splits_a_part_open_run_only_while_its_note_says_so():
    geo = [RUN, _cross(2, "Bee Traverse", 70)]
    note = "Upper Too Much is open to the traverse to Oh No Bowl."
    assert _split([item("Too Much", "open", note=note)], geo) == {"at": 7, "status": ["open", "closed"], "by": "Bee Traverse"}
    assert _split([item("Too Much", "open")], geo) is None                                       # the note went: the whole run
    assert _split([item("Too Much", "open", note="Closes at 3pm")], geo) is None
    assert _split([item("Too Much", "closed", note=note)], geo) is None                          # closed: nothing to divide
    assert _split([item("Too Much", "scheduled", note=note)], geo)["status"] == ["scheduled", "closed"]
    assert _split([item("Too Much", "open", note=note), item("Bee Traverse", "closed")], geo) is None       # nobody leaves by a closed traverse
    assert _split([item("Too Much", "open", note="Closed above Bee Traverse")], geo)["status"] == ["closed", "open"]
    two = [RUN, {**RUN, "properties": {**RUN["properties"], "id": 9}}, _cross(2, "Bee Traverse", 70)]
    assert _split([item("Too Much", "open", note=note)], two) is None                            # drawn in two pieces: not guessed at


def test_a_line_drawn_uphill_is_read_from_its_higher_end():
    # the same run stored bottom-first: the top is its END, so the open part is the piece from the traverse to the end
    up = {**RUN, "properties": {**RUN["properties"], "top": "end"}, "geometry": {"type": "LineString", "coordinates": RUN["geometry"]["coordinates"][::-1]}}
    geo = [up, _cross(2, "Bee Traverse", 70)]
    assert _split([item("Too Much", "open", note="Open to the traverse")], geo) == {"at": 3, "status": ["closed", "open"], "by": "Bee Traverse"}


def test_a_section_row_is_never_split():
    geo = {"type": "FeatureCollection", "features": [RUN, _cross(2, "Bee Traverse", 70)]}
    v = terrain.build_view("x", [item("Too Much (U)", "open", note="Open to the traverse")], geo, sections={terrain.skey("Too Much (U)"): frozenset({1})})
    assert "split" not in v["features"][0]


def _metres_to(p, line):
    """Metres from a point to a line (flat maths, good enough across a ski hill)."""
    k = math.cos(math.radians(p[1]))
    px, py = p[0] * k * 111000, p[1] * 111000
    best = float("inf")
    for a, b in zip(line, line[1:]):
        ax, ay, bx, by = a[0] * k * 111000, a[1] * 111000, b[0] * k * 111000, b[1] * 111000
        t = max(0.0, min(1.0, ((px - ax) * (bx - ax) + (py - ay) * (by - ay)) / ((bx - ax) ** 2 + (by - ay) ** 2 or 1)))
        best = min(best, math.hypot(px - ax - t * (bx - ax), py - ay - t * (by - ay)))
    return best


COPPER_NOTES = {"Too Much": "<p>Upper Too Much is open to the traverse to Oh No Bowl. Alpine Lift is not open.</p>",
                "Triple Treat": "<p>Upper Triple Treat is open to the traverse to Oh No Bowl. Alpine Lift is not open.</p>",
                "Cabin Chute": "<p>Upper Cabin Shoot is open to the road with access to Slot Car Track.</p>",
                "Coppertone": "<p>Open from the top down to Easy Road then Easy Road to carefree</p>",
                "I-Dropper": "<p>Open to A-Road</p>"}


def _copper_view():
    geo = terrain.load_geo("copper")
    items = [item(n, "open", note=terrain.operational(terrain.clean_note(h))) for n, h in COPPER_NOTES.items()]
    items += [item("Bee Traverse", "closed"), item("Oh No (U)", "open"), item("Slot Car Track", "scheduled")]
    return geo, terrain.build_view("copper", items, geo, terrain.load_aliases("copper"), terrain.load_sections("copper")["ways"])


def test_coppers_live_notes_split_where_the_map_says():
    geo, v = _copper_view()
    names = {f["properties"]["id"]: f["properties"].get("name") for f in geo["features"]}
    got = {names[f["id"]]: f["split"]["by"] for f in v["features"] if f.get("split")}
    assert got == {"Too Much": "Oh No", "Triple Treat": "Oh No", "Cabin Chute": "Slot Car Track", "Coppertone": "EZ Road"}
    # the cut is where the two lines really meet, not at the nearest mapped vertex (Triple Treat's first segment is 425 m long)
    line = {f["properties"]["id"]: f["geometry"]["coordinates"] for f in geo["features"]}
    for f in v["features"]:
        if f.get("split"):
            at, c = f["split"]["at"], line[f["id"]]
            i, t = int(at), at - int(at)
            x, y = (c[i][0] + t * (c[i + 1][0] - c[i][0]), c[i][1] + t * (c[i + 1][1] - c[i][1])) if t else c[i]
            stop = [line[g["properties"]["id"]] for g in geo["features"] if g["properties"].get("name") == f["split"]["by"]]
            assert min(_metres_to((x, y), s) for s in stop) < 6, names[f["id"]]


@pytest.mark.skipif(not shutil.which("node"), reason="needs node")
def test_the_page_draws_coppers_part_open_runs_open_on_top_and_closed_below(tmp_path):
    """The real geometry and notes through the page's own `tsplit`: two pieces each, the top one open, the rest of the run closed."""
    geo, v = _copper_view()
    js = (Path(__file__).resolve().parent.parent / "static" / "js" / "terrain.js").read_text(encoding="utf-8")
    fn = js[js.index("function tsplit("):js.index("async function tload3d")]
    (tmp_path / "in.json").write_text(json.dumps({"geo": geo, "view": v}), encoding="utf-8")
    (tmp_path / "t.js").write_text(fn + """
const { geo, view } = JSON.parse(require('fs').readFileSync(process.argv[2]));
const [g, w] = tsplit(geo, view), st = new Map(w.features.map((f) => [f.id, f.status]));
const out = {};
for (const f of g.features) {
  const n = f.properties.name;
  if (n === 'Too Much' || n === 'Triple Treat') (out[n] = out[n] || []).push([st.get(f.properties.id), f.geometry.coordinates[0][1], f.properties.restOf ? 'unnamed' : 'named']);
}
console.log(JSON.stringify(out));
""", encoding="utf-8")
    out = json.loads(subprocess.run(["node", str(tmp_path / "t.js"), str(tmp_path / "in.json")], capture_output=True, text=True, check=True).stdout)
    for name, pieces in out.items():
        (top, top_lat, top_label), (rest, rest_lat, rest_label) = pieces
        assert (top, rest) == ("open", "closed") and (top_label, rest_label) == ("named", "unnamed"), name
        assert top_lat < rest_lat, name                                      # these two run north as they go down: the open piece starts at the top


def test_the_lines_stamped_as_drawn_uphill_end_higher_than_they_start():
    pytest.importorskip("PIL")
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
    from section_audit import elevation
    seen = 0
    for rid in ("copper", "vail", "park-city"):
        for f in terrain.load_geo(rid)["features"]:
            if f["properties"].get("top") == "end":
                c = f["geometry"]["coordinates"]
                assert elevation(rid, *c[-1]) > elevation(rid, *c[0]), (rid, f["properties"]["id"])
                seen += 1
    assert seen


def test_a_note_that_says_upper_x_to_y_is_kept_as_operating_information():
    assert terrain.operational("Upper American Flyer to High Point Bypass") == "Upper American Flyer to High Point Bypass"


def test_the_page_cuts_a_part_open_run_where_the_server_says():
    js = (Path(__file__).resolve().parent.parent / "static" / "js" / "terrain.js").read_text(encoding="utf-8")
    assert "function tsplit(" in js and js.count("tsplit(geo0, view0)") == 2 and "split.at" in js and "split.status" in js and "restOf" in js


# ---- lines that belong to a neighbouring area ----
def test_detached_lines_the_feed_does_not_know_are_dropped():
    main = _x(1, "Sleepers", range(0, 101, 10), y=39.0)                              # about 1 km of line
    near = _x(2, "Unlisted Glade", range(120, 201, 10), y=39.0)                      # 200 m on: part of the hill though no row names it
    far = _x(3, "Serenity Bowl", range(1000, 1101, 10), y=39.0)                      # 9 km on, unmatched: somebody else's
    park = _x(4, "Village Park", range(2000, 2101, 10), y=39.0)                      # also far off, but the feed lists it
    ring = {"type": "Feature", "properties": {"id": 5, "name": "Learning Area", "kind": "trail"},
            "geometry": {"type": "Polygon", "coordinates": [[[0, 39.0], [0.001, 39.0], [0.001, 39.001], [0, 39.0]]]}}
    feats = [main, near, far, park, ring]
    assert terrain.detached_ids(feats, {1, 4}) == {3}
    assert terrain.detached_ids(feats, set()) == set()                               # a feed that matched nothing says nothing


def _line(i, name, coords):
    return {"type": "Feature", "properties": {"id": i, "name": name, "kind": "trail", "difficulty": "easy"},
            "geometry": {"type": "LineString", "coordinates": coords}}


def test_lines_inside_a_neighbouring_ski_area_are_not_the_resorts():
    own = [[[0, 0], [10, 0], [10, 10], [0, 10], [0, 0]]]
    other = [[[10, 0], [20, 0], [20, 10], [10, 10], [10, 0]]]
    feats = [_line(1, "Ours", [[1, 1], [2, 2]]),
             _line(2, "Theirs", [[12, 1], [13, 2]]),
             _line(3, "Mostly ours", [[4, 5], [12, 5]]),            # crosses the boundary, three quarters on our side
             _line(4, "Mostly theirs", [[8, 5], [18, 5]]),          # two ends only: the points along the line decide
             _line(5, "Outside every area", [[4, 30], [5, 30]])]    # a boundary drawn tight never cuts a run
    assert terrain.foreign_ids(feats, own, [other]) == {2, 4}
    assert terrain.foreign_ids(feats, own, []) == set()
    assert terrain.foreign_ids(feats, own, [own]) == set()          # two areas that overlap: a line in both stays


def test_no_openstreetmap_line_is_drawn_for_two_resorts():
    seen = {}
    for rid in terrain.RESORT_IDS:
        for f in terrain.load_geo(rid)["features"]:
            seen.setdefault(f["properties"]["id"], []).append(rid)
    shared = collections.Counter(tuple(r) for r in seen.values() if len(r) > 1)
    assert not shared, f"run scripts/build_terrain_geo.py --areas-only: {dict(shared)}"


def test_apply_cuts_splits_a_line_at_the_vertex_and_is_idempotent():
    coords = [[0, 0], [1, 0], [2, 0], [3, 0], [4, 0]]
    geo = {"type": "FeatureCollection", "features": [_line(7, "Run", coords), _line(8, "Other", [[0, 1], [1, 1]])]}
    cut = terrain.apply_cuts(geo, {"7": {"at": [2]}})
    by = {f["properties"]["id"]: f for f in cut["features"]}
    assert set(by) == {71, 72, 8} and by[8] == geo["features"][1]
    assert by[71]["geometry"]["coordinates"] == coords[:3] and by[72]["geometry"]["coordinates"] == coords[2:]    # they share the cut vertex
    assert by[71]["properties"]["name"] == "Run" and by[72]["properties"]["difficulty"] == "easy"
    assert terrain.apply_cuts(cut, {"7": {"at": [2]}}) == cut                                                     # a second run changes nothing
    three = {f["properties"]["id"] for f in terrain.apply_cuts(geo, {"7": {"at": [3, 1]}})["features"]}
    assert three == {71, 72, 73, 8}
    assert geo["features"][0]["geometry"]["coordinates"] == coords                                                # the input is not edited


def test_apply_cuts_refuses_a_cut_at_an_end_or_an_id_that_is_taken():
    geo = {"type": "FeatureCollection", "features": [_line(7, "Run", [[0, 0], [1, 0], [2, 0]])]}
    for bad in ([0], [2], [5], []):
        with pytest.raises(ValueError):
            terrain.apply_cuts(geo, {"7": {"at": bad}})
    clash = {"type": "FeatureCollection", "features": [_line(7, "Run", [[0, 0], [1, 0], [2, 0]]), _line(71, "Taken", [[5, 5], [6, 6]])]}
    with pytest.raises(ValueError):
        terrain.apply_cuts(clash, {"7": {"at": [1]}})


def test_a_null_alias_keeps_a_row_from_matching_a_different_run_by_spelling():
    geo = {"type": "FeatureCollection", "features": [feat(1, "East Face")]}
    assert terrain.build_view("x", [item("West Face", "closed")], geo)["features"][0]["matched"] == "fuzzy"       # the mistake
    v = terrain.build_view("x", [item("West Face", "closed")], geo, aliases={terrain.norm("West Face"): None})
    assert v["features"][0]["status"] == "unknown" and v["unmatched"] == ["West Face"]
    v = terrain.build_view("x", [item("East Face", "open")], geo, aliases={terrain.norm("East Face"): None})      # an exact name still wins
    assert v["features"][0]["status"] == "open"


def test_the_committed_geometry_already_holds_every_cut(rid=None):
    for rid in terrain.RESORT_IDS:
        geo = terrain.load_geo(rid)
        assert terrain.apply_cuts(geo, terrain.load_cuts(rid)) == geo, f"{rid}: run scripts/build_terrain_geo.py --cuts-only {rid}"
        ids = {f["properties"]["id"] for f in geo["features"]}
        for way, cut in terrain.load_cuts(rid).items():
            assert cut.get("why"), f"{rid}: say why way {way} is cut where it is"
            assert {int(way) * 10 + k for k in range(1, len(cut["at"]) + 2)} <= ids and int(way) not in ids


def test_a_cut_run_lights_each_part_from_its_own_row(tmp_path):
    a = Archive(tmp_path / "a.db")
    terrain.store(a, "copper", [item("Andy's Encore (U)", "open"), item("Andy's Encore (L)", "closed"),
                                item("Carefree (U)", "closed"), item("Carefree (L)", "open")], now=1.0)
    v = terrain.view(a, "copper")
    st = {f["id"]: f["status"] for f in v["features"]}
    assert (st[871036171], st[871036172]) == ("open", "closed")
    assert (st[888461649], st[268365919]) == ("closed", "open")                      # Carefree (L) is OSM's own "Lower Carefree" way
    lab = terrain.label_view(a, "copper")
    ls = {f["id"]: f["status"] for f in lab["features"]}
    assert (ls[58], ls[96]) == ("open", "closed") and (ls[104], ls[121]) == ("closed", "open")


def test_clean_items_drops_junk_and_defaults_unknown_status_to_closed():
    out = terrain.clean_items([{"kind": "trail", "name": " A ", "status": "OPEN"}, {"kind": "trail", "name": ""},
                               {"kind": "chair", "name": "B"}, {"kind": "lift", "name": "C", "status": "weird"}])
    assert [(o["name"], o["status"]) for o in out] == [("A", "open"), ("C", "closed")]


def test_store_writes_only_on_change_and_update_never_replaces_good_data_with_nothing(tmp_path):
    a = Archive(tmp_path / "a.db")
    items = [item("Sleepers")]
    assert terrain.store(a, "winter-park", items, now=1.0) == "stored"
    assert terrain.store(a, "winter-park", items, now=2.0) == "have"
    assert terrain.load(a, "winter-park")["fetched"] == 1.0
    # a poll that finds nothing new still counts as a check, but only once in ten minutes (no write on every poll)
    assert terrain.store(a, "winter-park", items, now=700.0) == "have"
    d = terrain.load(a, "winter-park")
    assert d["fetched"] == 1.0 and d["checked"] == 700.0 and terrain.confirmed(d) == 700.0
    terrain.store(a, "winter-park", items, now=800.0)
    assert terrain.load(a, "winter-park")["checked"] == 700.0
    terrain.PROVIDERS["t-empty"] = lambda client: []
    try:
        assert terrain.update(a, None, "t-empty") == "empty"
        assert terrain.load(a, "t-empty") is None
    finally:
        del terrain.PROVIDERS["t-empty"]
    assert terrain.update(a, None, "no-such-provider") == "skipped"


@pytest.mark.parametrize("rid", terrain.RESORT_IDS)
def test_geometry_files_are_usable(rid):
    gj = terrain.load_geo(rid)
    assert gj and gj["features"]
    trails = [f for f in gj["features"] if f["properties"]["kind"] == "trail"]
    lifts = [f for f in gj["features"] if f["properties"]["kind"] == "lift"]
    few = terrain.lifts_only(rid) or rid == "wildcat"                                  # Highlands and Wildcat: 4 lifts on OSM
    assert len(trails) > 25 and len(lifts) > (3 if few else 4)
    # unnamed ones are short connectors: judged by length, because Deer Valley's OSM has many tiny unnamed ways (22% of the ways, 4% of the length)
    def km(f):
        c = f["geometry"]["coordinates"]
        return sum(math.hypot((a[0] - b[0]) * math.cos(math.radians(a[1])), a[1] - b[1]) for a, b in zip(c, c[1:])) * 111.2
    share = 0.75 if rid == "wildcat" else 0.85                     # Wildcat: OSM outlines six glade areas without naming them
    assert sum(km(f) for f in trails if f["properties"].get("name")) / sum(km(f) for f in trails) > share
    assert len({f["properties"]["id"] for f in gj["features"]}) == len(gj["features"])   # ids unique: the join keys on them
    # no cross-country loops: no feed reports them, so they were only grey clutter (Eldora had 43)
    assert all(f["properties"].get("piste", "downhill") == "downhill" for f in trails)


def test_geometry_script_keeps_downhill_runs_only():
    import sys
    sys.path.insert(0, str(terrain.ALIAS_DIR.parents[1] / "scripts"))
    import build_terrain_geo as b
    assert "nordic" not in b.query((0, 0, 1, 1))
    way = lambda i, **t: {"type": "way", "id": i, "tags": t, "geometry": [{"lat": 0, "lon": 0}, {"lat": 1, "lon": 1}]}
    gj = b.to_geojson({"elements": [way(1, **{"piste:type": "nordic", "name": "Loop"}),
                                    way(2, **{"piste:type": "downhill", "name": "Run"}),
                                    way(3, aerialway="chair_lift", name="Lift")]})
    assert [f["properties"]["id"] for f in gj["features"]] == [2, 3]


def test_view_with_and_without_stored_status(tmp_path):
    a = Archive(tmp_path / "a.db")
    v = terrain.view(a, "winter-park")
    assert v["available"] is False and v["fetched"] is None and v["resort"]["id"] == "winter-park"
    assert all(f["status"] == "unknown" for f in v["features"])
    name = next(f["properties"]["name"] for f in terrain.load_geo("winter-park")["features"]
                if f["properties"]["kind"] == "trail" and f["properties"].get("name"))
    terrain.store(a, "winter-park", [item(name, "open")], now=5.0)
    v = terrain.view(a, "winter-park")
    assert v["available"] is True and v["fetched"] == 5.0
    assert any(f["status"] == "open" for f in v["features"])
    assert terrain.view(a, "loveland") is None             # a resort without a terrain map
    json.dumps(v)                                       # serialisable as served


def test_view_survives_a_database_error(tmp_path):
    class Down:
        def kv_get(self, key):
            raise RuntimeError("database unreachable")
    v = terrain.view(Down(), "copper")
    assert v["available"] is False and v["features"]      # geometry-only map, not a 500


# ---------- adapters, against trimmed copies of what the two feeds really return ----------
class FakeFeeds:
    """get_json(url, params, kind, label) like app.fetch.Client; records calls so a test can see what was asked."""
    def __init__(self, routes):
        self.routes, self.calls = routes, []

    def get_json(self, url, params, kind, label):
        self.calls.append((url, params, label))
        return self.routes[url]


MP = {"Resorts": [{"MountainAreas": [
    {"Name": "Mary Jane", "Trails": [
        {"Name": "Arrowhead Loop Lower", "StatusEnglish": "closed", "Difficulty": "Intermediate", "Grooming": "No", "TrailIcon": "BlueSquare"},
        {"Name": "Sleepers", "StatusEnglish": "open", "Difficulty": "Advanced Intermediate", "Grooming": "Yes", "TrailIcon": "BlueBlackSquare"},
        {"Name": "Rail Yard", "StatusEnglish": "lower_open", "Difficulty": "Easy", "Grooming": "No", "TrailIcon": "Park"}],
     "Lifts": [{"Name": "Challenger", "StatusEnglish": "open_ski_ride_school_only"}, {"Name": "Zephyr Express", "StatusEnglish": "open"}]},
    # Steamboat's feed also lists these: not runs, so they must not show as unmatched
    {"Name": "Boundary Access Gates", "Trails": [{"Name": "Gate 1", "StatusEnglish": "open", "TrailIcon": "Gate"}]},
    {"Name": "Snowshoe Trails", "Trails": [{"Name": "Duster", "StatusEnglish": "open", "TrailIcon": "Snowshoe"}]},
    {"Name": "Storm Peak", "Trails": [{"Name": "Chisholm Trail", "StatusEnglish": "open", "TrailIcon": "Snowshoe"},
                                      {"Name": "Heavenly Daze", "StatusEnglish": "closed", "Difficulty": "Intermediate", "TrailIcon": "BlueSquare"}]}]}]}


def test_mtnpowder_adapter_reads_token_from_widget_config_and_never_stores_it():
    f = FakeFeeds({terrain.MTNFEED_CONFIG.format(path="winter-park"): {"bearerToken": "SECRET-TOKEN", "resortIds": [5]},
                   terrain.MTNPOWDER_FEED: MP})
    items = terrain.clean_items(terrain.mtnpowder("winter-park")(f))
    assert f.calls[1][1] == {"bearer_token": "SECRET-TOKEN", "resortId[]": [5]}
    by = {i["name"]: i for i in items}
    assert by["Sleepers"]["status"] == "open" and by["Sleepers"]["difficulty"] == "blue" and by["Sleepers"]["groomed"] is True
    assert by["Rail Yard"]["difficulty"] == "park" and by["Rail Yard"]["status"] == "open"      # lower_open counts as open
    assert by["Challenger"]["status"] == "hold"                                                   # school only: not open to the public
    assert by["Zephyr Express"]["kind"] == "lift" and by["Arrowhead Loop Lower"]["status"] == "closed"
    assert "Heavenly Daze" in by and not {"Gate 1", "Duster", "Chisholm Trail"} & set(by)          # gates and snowshoe routes dropped
    assert "SECRET-TOKEN" not in json.dumps(items) and all("SECRET" not in c[2] for c in f.calls)  # not in the stored data or the log label


CU_TRAILS = [
    {"name": "Bouncer (L)", "season": "winter", "include": True, "type": "alpine_trail", "status": "open", "difficulty": "easiest", "groom_status": "groomed"},
    {"name": "Bouncer (U)", "season": "winter", "include": True, "type": "alpine_trail", "status": "closed", "difficulty": "easiest", "groom_status": "not_groomed"},
    {"name": "Superpipe", "season": "winter", "include": True, "type": "terrain_park_trail", "status": "closed", "difficulty": "N/A", "groom_status": "not_groomed"},
    {"name": "1 Buck", "season": "summer", "include": True, "type": "mountain_bike_trail", "status": "closed", "difficulty": "more_difficult"},
    {"name": "Uphill Route", "season": "winter", "include": True, "type": "uphill_trail", "status": "open", "difficulty": "easiest"},
    {"name": "Hidden", "season": "winter", "include": False, "type": "alpine_trail", "status": "open", "difficulty": "easiest"},
    {"name": "Hoodoo", "season": "winter", "include": True, "type": "alpine_trail", "status": "open", "difficulty": "extreme_terrain", "groom_status": "not_groomed"}]
CU_LIFTS = [{"name": "Super Bee", "season": "winter", "status": "open"}, {"name": "Summer Lift", "season": "summer", "status": "open"}]


def test_copper_adapter_keeps_winter_alpine_terrain_only():
    api = terrain.load_config("copper")["feed"]["api"]
    f = FakeFeeds({api + "/dor/drupal/trails": CU_TRAILS, api + "/dor/drupal/lifts": CU_LIFTS})
    items = terrain.clean_items(terrain.PROVIDERS["copper"](f))
    assert [i["name"] for i in items] == ["Bouncer (L)", "Bouncer (U)", "Superpipe", "Hoodoo", "Super Bee"]
    by = {i["name"]: i for i in items}
    assert by["Hoodoo"]["difficulty"] == "dbl" and by["Superpipe"]["difficulty"] == "park" and by["Bouncer (L)"]["groomed"] is True
    # "(L)" / "(U)" sections are one line on the map, and the more open section decides
    geo = {"features": [feat(1, "Bouncer"), feat(2, "Hoodoo"), feat(3, "Super Bee", "lift", None)]}
    v = terrain.build_view("copper", items, geo)
    assert {x["id"]: x["status"] for x in v["features"]} == {1: "open", 2: "open", 3: "open"}


# ---------- notes: the "!" beside a name and what it says ----------
def test_clean_note_gives_plain_one_line_text():
    assert terrain.clean_note("<p>CLOSES AT 3:00PM.&nbsp;</p><p>&nbsp;</p>") == "CLOSES AT 3:00PM."
    assert terrain.clean_note("<p>Must detour<br>to Soil Sample</p>") == "Must detour to Soil Sample"
    assert terrain.clean_note("<p>Red�s Backyard</p>") == "Red's Backyard"
    assert terrain.clean_note("<p>A &amp; B &lt;ok&gt;</p>") == "A & B <ok>"
    out = terrain.clean_note("<p>Hi</p><script>alert(1)</script><b onclick=x>there</b>")
    assert "<" not in out and "onclick" not in out
    assert len(terrain.clean_note("x" * 500)) == terrain.NOTE_MAX
    assert terrain.clean_note(None) == "" and terrain.clean_note("<p> </p>") == ""


@pytest.mark.parametrize("note,kept", [
    ("Open in the morning, closed for race training in the afternoon.", True),
    ("CLOSES AT 3:00PM.", True),
    ("CLOSES AT 2:30PM.", True),
    ("From Main Vein to East Village Only.", True),
    ("No access back to Center Village", True),
    ("Open from the top down to Easy Road then Easy Road to carefree", True),
    ("10-15 minute hike/skin out to lift access. Closes at 2pm.", True),
    ("Tech Trail", False), ("Flow Trail", False), ("Jump Skills Required", False), ("Bi-directional XC Trail", False),
    ("CLOSED", False), ("Open.", False), ("", False),
    ("Woodward Progression Parks feature beginner-friendly jumps, boxes, and rails designed to help riders build skills and progress "
     "confidently on a fun, flowing line from the top of the lift all the way down to the base area.", False)])
def test_only_operating_notes_are_kept(note, kept):
    assert terrain.operational(note) == (note if kept else "")


def test_mtnpowder_lower_and_upper_open_and_school_only_become_notes():
    mp = {"Resorts": [{"MountainAreas": [{"Name": "A", "Trails": [
        {"Name": "Low", "StatusEnglish": "lower_open", "Difficulty": "Easy", "TrailSummary": "--"},
        {"Name": "Up", "StatusEnglish": "upper_open", "Difficulty": "Easy"},
        {"Name": "Plain", "StatusEnglish": "open", "Difficulty": "Easy", "TrailSummary": "--"},
        {"Name": "Said", "StatusEnglish": "open", "Difficulty": "Easy", "TrailSummary": "<p>Closes at 3pm</p>"}],
        "Lifts": [{"Name": "Chair", "StatusEnglish": "open_ski_ride_school_only"}]}]}]}
    f = FakeFeeds({terrain.MTNFEED_CONFIG.format(path="x"): {"bearerToken": "T", "resortIds": [1]}, terrain.MTNPOWDER_FEED: mp})
    by = {i["name"]: i for i in terrain.clean_items(terrain.mtnpowder("x")(f))}
    assert by["Low"]["status"] == "open" and by["Low"]["note"] == "Lower section only"        # still open: only the "!" says more
    assert by["Up"]["note"] == "Upper section only"
    assert "note" not in by["Plain"]                                                          # no note, no key: same bytes as before
    assert by["Said"]["note"] == "Closes at 3pm"
    assert by["Chair"]["status"] == "hold" and by["Chair"]["note"] == "Open to ski and ride school only"


def test_powdr_adapter_keeps_operating_notes_on_trails_and_lifts_and_drops_blurbs():
    trails = [{"name": "Copperopolis", "season": "winter", "type": "alpine_trail", "status": "open", "difficulty": "easiest",
               "notes": "<p>Open in the morning, closed for race training in the afternoon.&nbsp;</p>"},
              {"name": "Skid Road", "season": "winter", "type": "alpine_trail", "status": "open", "notes": "<p>From Main Vein to East Village Only.</p>"},
              {"name": "Blurb", "season": "winter", "type": "terrain_park_trail", "status": "open", "notes": "<p>Tech Trail</p>"},
              {"name": "Shut", "season": "winter", "type": "alpine_trail", "status": "closed", "notes": "<p>CLOSED</p>"}]
    lifts = [{"name": "Super Bee", "season": "winter", "status": "open", "notes": "<p>Wind hold until 10am</p>"}]
    api = terrain.load_config("copper")["feed"]["api"]
    f = FakeFeeds({api + "/dor/drupal/trails": trails, api + "/dor/drupal/lifts": lifts})
    by = {i["name"]: i for i in terrain.clean_items(terrain.PROVIDERS["copper"](f))}
    assert by["Copperopolis"]["note"] == "Open in the morning, closed for race training in the afternoon."
    assert by["Skid Road"]["note"] == "From Main Vein to East Village Only." and by["Super Bee"]["note"] == "Wind hold until 10am"
    assert "note" not in by["Blurb"] and "note" not in by["Shut"]


def test_a_changed_note_alone_is_stored_and_an_unchanged_one_is_not(tmp_path):
    a = Archive(tmp_path / "a.db")
    assert terrain.store(a, "copper", [item("Sleepers")], now=1.0) == "stored"
    assert terrain.store(a, "copper", [item("Sleepers", note="Closes at 3pm")], now=2.0) == "stored"
    assert terrain.store(a, "copper", [item("Sleepers", note="Closes at 3pm")], now=3.0) == "have"


def test_the_note_reaches_the_view_and_follows_the_row_that_is_shown():
    v = terrain.build_view("x", [item("Sleepers", "closed", note="Closed for racing"), item("Sleepers", "open", note="Closes at 3pm"),
                                 item("Cats and Dogs")], GEO)
    by = {f["id"]: f for f in v["features"]}
    assert by[1]["note"] == "Closes at 3pm"            # the most open row decides, note included
    assert by[3]["note"] is None and by[2]["note"] is None
    json.dumps(v)


def test_notes_are_not_kept_in_the_day_history(tmp_path):
    a = Archive(tmp_path / "a.db")
    day = terrain.record_day(a, "copper", [item("Sleepers", note="Closes at 3pm")], now=1_800_000_000.0)
    doc = a.kv_get(terrain.day_key("copper", day))
    assert doc["trail"] == {"Sleepers": "open"} and "Closes" not in json.dumps(a.kv_get(terrain.days_key("copper")))


def test_status_vocabulary_never_shows_unknown_wording_as_open():
    assert terrain.status_of("Open") == "open" and terrain.status_of("expected") == "scheduled"
    assert terrain.status_of("on hold") == "hold" and terrain.status_of("weird") == "closed" and terrain.status_of(None) == "closed"


def test_update_all_one_failing_resort_does_not_stop_the_others(tmp_path):
    a = Archive(tmp_path / "a.db")
    good = lambda client: [item("Sleepers")]
    def bad(client):
        raise KeyError("Resorts")                      # the feed changed shape
    saved = dict(terrain.PROVIDERS)
    terrain.PROVIDERS.clear(); terrain.PROVIDERS.update({"winter-park": good, "copper": bad})
    try:
        status, detail = terrain.update_all(a, None)
    finally:
        terrain.PROVIDERS.clear(); terrain.PROVIDERS.update(saved)
    assert status == "error" and "winter-park stored" in detail and "copper: KeyError" in detail
    assert terrain.load(a, "winter-park") and terrain.load(a, "copper") is None


# ---------- day-over-day history ----------
DEC6_10AM, DEC6_11PM, DEC7_10AM = 1765040400.0, 1765087200.0, 1765126800.0     # Denver times (UTC-7)


def test_a_day_keeps_each_names_best_status_and_a_new_denver_day_starts_a_new_document(tmp_path):
    a = Archive(tmp_path / "a.db")
    assert terrain.day_of(DEC6_11PM) == "2025-12-06" and terrain.day_of(DEC7_10AM) == "2025-12-07"   # 06:00 UTC is still the 6th
    terrain.record_day(a, "winter-park", [item("Zephyr Express", "open", "lift"), item("Sleepers", "closed")], now=DEC6_10AM)
    terrain.record_day(a, "winter-park", [item("Zephyr Express", "closed", "lift"), item("Sleepers", "open")], now=DEC6_11PM)
    d6 = a.kv_get(terrain.day_key("winter-park", "2025-12-06"))
    assert d6["lift"] == {"Zephyr Express": "open"} and d6["trail"] == {"Sleepers": "open"} and d6["polls"] == 2
    terrain.record_day(a, "winter-park", [item("Zephyr Express", "closed", "lift"), item("Sleepers", "open")], now=DEC7_10AM)
    d7 = a.kv_get(terrain.day_key("winter-park", "2025-12-07"))
    assert d7["lift"] == {"Zephyr Express": "closed"} and d7["polls"] == 1
    days = a.kv_get(terrain.days_key("winter-park"))["days"]
    assert days["2025-12-06"] == {"trail": [1, 1], "lift": [1, 1], "polls": 2}
    assert days["2025-12-07"] == {"trail": [1, 1], "lift": [0, 1], "polls": 1}


def test_an_unchanged_poll_still_records_the_day(tmp_path, monkeypatch):
    a = Archive(tmp_path / "a.db")
    terrain.PROVIDERS["t-same"] = lambda client: [item("Sleepers")]
    try:
        monkeypatch.setattr(terrain.time, "time", lambda: DEC6_10AM)
        assert terrain.update(a, None, "t-same") == "stored"
        monkeypatch.setattr(terrain.time, "time", lambda: DEC7_10AM)
        assert terrain.update(a, None, "t-same") == "have"          # same items: the status document is not rewritten
    finally:
        del terrain.PROVIDERS["t-same"]
    assert sorted(a.kv_get(terrain.days_key("t-same"))["days"]) == ["2025-12-06", "2025-12-07"]


def test_history_lists_days_and_what_opened_or_closed(tmp_path):
    a = Archive(tmp_path / "a.db")
    assert terrain.history(a, "loveland") is None
    empty = terrain.history(a, "copper")
    assert empty["days"] == [] and empty["latest"] is None
    terrain.record_day(a, "copper", [item("Super Bee", "open", "lift"), item("Hoodoo", "closed"), item("Bouncer", "open")], now=DEC6_10AM)
    terrain.record_day(a, "copper", [item("Super Bee", "closed", "lift"), item("Hoodoo", "open"), item("Bouncer", "open")], now=DEC7_10AM)
    terrain.record_day(a, "copper", [item("American Eagle", "open", "lift")], now=DEC7_10AM)      # a lift runs, so Super Bee's stop counts
    h = terrain.history(a, "copper", days=30)
    assert [d["day"] for d in h["days"]] == ["2025-12-06", "2025-12-07"]
    assert h["latest"] == "2025-12-07" and h["previous"] == "2025-12-06"
    assert h["opened"] == [{"kind": "trail", "name": "Hoodoo"}]
    assert h["closed"] == [{"kind": "lift", "name": "Super Bee"}]
    assert [d["day"] for d in terrain.history(a, "copper", days=1)["days"]] == ["2025-12-07"]
    json.dumps(h)


def test_visitor_reads_reuse_one_answer_for_the_read_ttl(tmp_path):
    a = Archive(tmp_path / "a.db")
    a.read_ttl = 60.0                                   # what open_archive sets on the web tier
    terrain.store(a, "copper", [item("Hoodoo")], now=1.0)
    calls = []
    real = a.kv_get
    a.kv_get = lambda key: calls.append(key) or real(key)
    terrain.view(a, "copper"); terrain.view(a, "copper"); terrain.label_view(a, "copper")
    assert calls == [terrain.kv_key("copper")]          # one database read for three visitor requests


# ---------- the pages' scripts share one global scope: a name declared twice is a SyntaxError that blanks the page ----------
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BS = chr(92)                                                   # a backslash, spelled out so no editor or shell can eat it
STRING_LITERAL = "|".join(f"{q}(?:[^{q}{BS}{BS}]|{BS}{BS}.)*{q}" for q in ("'", '"', "`"))


def top_level_names(src: str) -> list[str]:
    """Names declared at column 0 (const/let/var/function/class; the names of a one-line `let a = 1, b = 2;` too)."""
    names = []
    for line in src.splitlines():
        m = re.match(r"(?:async\s+)?function\s*\*?\s*([A-Za-z_$][\w$]*)|class\s+([A-Za-z_$][\w$]*)", line)
        if m:
            names.append(m.group(1) or m.group(2))
            continue
        m = re.match(r"(?:const|let|var)\s+(.*)", line)
        if not m:
            continue
        rest = re.sub(STRING_LITERAL, "''", m.group(1))   # string contents hold commas
        depth, part, parts = 0, "", []
        for ch in rest:
            depth += ch in "([{"
            depth -= ch in ")]}"
            if ch == "," and depth == 0:
                parts.append(part)
                part = ""
            else:
                part += ch
        parts.append(part)
        for p in parts:
            n = re.match(r"\s*([A-Za-z_$][\w$]*)\s*(?:=|;|$)", p)
            if n:
                names.append(n.group(1))
    return names


def test_top_level_name_extractor():
    src = "const ago = (s) => s;\nlet A = null, b = new Set(['x', 'y']), c;\nasync function go() {}\n  const inner = 1;\n"
    assert top_level_names(src) == ["ago", "A", "b", "c", "go"]


def test_no_page_declares_a_top_level_name_twice():
    for page in sorted((ROOT / "static" / "pages").glob("*.html")):
        seen: dict[str, str] = {}
        for src in re.findall(r'<script[^>]+src="/static/(js/[^"]+)"', page.read_text(encoding="utf-8")):
            for name in top_level_names((ROOT / "static" / src).read_text(encoding="utf-8")):
                assert name not in seen, f"{page.name}: `{name}` is declared in both {seen[name]} and {src}"
                seen[name] = src


def topo_source() -> str:
    src = (ROOT / "static" / "js" / "terrain.js").read_text(encoding="utf-8")
    start, end = src.index("async function tloadTopo"), src.index("async function tload(")
    return src, src[start:end]


def test_topo_map_can_rotate_without_leaflet_controls_turning_with_it():
    """The topo view rotates the map box by CSS, so Leaflet's pointer maths, drag and controls must not be the stock ones."""
    src, topo = topo_source()
    assert "zoomControl: false" in topo and "attributionControl: false" in topo   # they would rotate out of the viewport
    assert "dragging: false" in topo                                              # stock drag pans along the unrotated axes
    assert "trotHook()" in topo and "tmap.mouseEventToContainerPoint =" in src    # pointer read through the rotation
    assert "World_Hillshade" in topo and "Tiles © Esri" in src                   # relief only, credited in the panel
    assert "e.button === 2" in src and "'contextmenu'" in src                     # right-click and drag rotates
    assert "tsetBear(entry().bearing" in topo                                     # opens turned like the published trail map


def test_topo_map_opens_tilted_and_reads_the_pointer_through_the_tilt():
    """The topo view leans back (CSS perspective + rotateX); pointer, pan, labels and framing must use the same projection."""
    src, topo = topo_source()
    assert "TTILT = TTILT_HOME" in topo                                           # opens at a slight angle, not straight down
    assert "perspective(${TPERSP}px) rotateX(${TTILT}deg) rotate(${-TBEAR}deg)" in src
    hook = src[src.index("function trotHook"):src.index("function tdragMove")]
    assert "tunproj(" in hook                                                     # wheel zoom / pinch land under the pointer
    drag = src[src.index("function tdragMove"):src.index("function tdragEnd")]
    assert "tunproj(" in drag and "tsetTilt(" in drag                             # pan follows the pointer; right-drag tilts
    assert "tproj(" in src[src.index("function tlabelsLayout"):]                  # labels decluttered where they really are
    assert "tproj(" in src[src.index("function tframe"):src.index("function tctl")]
    assert "TTILT_MAX = 55" in src                                                # the horizon stays off the screen
    css = (ROOT / "static" / "css" / "app.css").read_text(encoding="utf-8")
    assert "scaleY(var(--unsquish" in css                                         # names are not flattened by the tilt
    assert "TTILT_HOME = 45" in src                                               # a clear lean, not a hint of one
    assert "className: 'trelief'" in topo and ".trelief { filter: contrast(" in css   # relief dark enough to read in depth
    assert "'thaze'" in topo and "'--haze'" in src[src.index("function tapply"):src.index("function tsetBear")]


def test_topo_map_is_3d_on_our_own_elevation_tiles_with_the_leaflet_view_as_fallback():
    src = (ROOT / "static" / "js" / "terrain.js").read_text(encoding="utf-8")
    three = src[src.index("async function tload3d"):src.index("// ---------- loading ----------")]
    assert "'/static/vendor/maplibre/maplibre-gl.js'" in src                      # vendored, no CDN
    assert "maplibre" not in (ROOT / "static" / "pages" / "terrain.html").read_text(encoding="utf-8")   # loaded only for the 3D view
    assert "type: 'raster-dem'" in three and "encoding: 'terrarium'" in three
    assert "/static/data/terrain/dem/${TID}/{z}/{x}/{y}.png" in three             # our own tiles: no elevation host in the browser
    assert "terrain: { source: 'dem'" in three
    load = src[src.index("async function tload("):src.index("start({")]
    assert load.index("tload3d()") < load.index("await tloadTopo()")            # 3D first, Leaflet when it fails or there is no WebGL
    assert "if (twebgl())" in load
    assert "Terrain Tiles" in src and "USGS" in src and "MapLibre" in src         # credited on the page
    lic = ROOT / "static" / "vendor" / "maplibre" / "LICENSE.txt"
    assert lic.exists() and "MapLibre" in lic.read_text(encoding="utf-8")
    assert (ROOT / "static" / "vendor" / "maplibre" / "maplibre-gl.css").exists()


@pytest.mark.parametrize("rid", sorted(terrain.RESORT_IDS))
def test_every_terrain_resort_has_elevation_tiles(rid):
    """Built by scripts/build_terrain_dem.py; a new resort needs them (see the terrain-resort skill)."""
    import importlib.util
    spec = importlib.util.spec_from_file_location("build_terrain_dem", ROOT / "scripts" / "build_terrain_dem.py")
    b = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(b)
    dem = ROOT / "static" / "data" / "terrain" / "dem" / rid
    meta = json.loads((dem / "meta.json").read_text(encoding="utf-8"))
    assert meta["encoding"] == "terrarium" and meta["minzoom"] < meta["maxzoom"] <= 14
    cfg = terrain.load_config(rid)
    s, w, n, e = cfg["bbox"]
    for z in range(meta["minzoom"], meta["maxzoom"] + 1):                         # the middle of the ski area at every zoom
        x, y = b.tile_of((s + n) / 2, (w + e) / 2, z)
        assert (dem / str(z) / str(x) / f"{y}.png").exists(), (rid, z, x, y)
    size = sum(p.stat().st_size for p in dem.rglob("*.png"))
    assert size <= b.BUDGET_MB * 1e6, f"{rid}: {size / 1e6:.1f} MB of elevation tiles"


def test_elevation_build_helpers():
    import importlib.util

    import numpy as np
    spec = importlib.util.spec_from_file_location("build_terrain_dem", ROOT / "scripts" / "build_terrain_dem.py")
    b = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(b)
    bbox = (39.6, -105.92, 39.66, -105.84)
    for z in (9, 12, 14):
        x0, x1, y0, y1 = b.tile_range(bbox, z, 2)
        for lat, lon in ((39.6 - 0.017, -105.92 - 0.022), (39.66 + 0.017, -105.84 + 0.022)):   # just inside the 2 km margin
            x, y = b.tile_of(lat, lon, z)
            assert x0 <= x <= x1 and y0 <= y <= y1
    rgb = np.random.default_rng(1).integers(0, 256, (8, 8, 3), dtype=np.uint8)
    rgb[..., 0] = np.clip(rgb[..., 0], 128, 140)                                 # 0-3000 m or so
    q = b.quantize(rgb)
    assert np.abs(b.heights(q) - b.heights(rgb)).max() <= b.STEP / 2 + 1e-9
    assert set(np.unique(q[..., 2])) <= {0, 64, 128, 192}                        # quarter metres: blue in steps of 64


def test_topo_map_prints_trail_and_lift_names():
    src, topo = topo_source()
    assert "tlabelsBuild()" in topo and "tlabelsLayout" in topo
    assert "permanent: true" in src
    css = (ROOT / "static" / "css" / "app.css").read_text(encoding="utf-8")
    assert "rotate(var(--bearing" in css                                          # labels are turned back upright


def test_terrain_script_requests_no_new_outside_hosts():
    hosts = set(re.findall(r"https?://([^/'\"`]+)", (ROOT / "static" / "js" / "terrain.js").read_text(encoding="utf-8")))
    assert hosts <= {"server.arcgisonline.com", "basemap.nationalmap.gov", "www.w3.org"}, hosts


def test_the_page_shows_a_bang_and_the_note_on_every_view():
    t = (ROOT / "static" / "js" / "terrain.js").read_text(encoding="utf-8")
    assert "tnoteHtml(st)" in t and "st.note" in t and 'class="tbang"' in t              # hover box and topo name labels
    assert "dataset.note" in t and "r.addEventListener('click'" in t                      # published map: badge, hover and tap
    assert "tbang" in (ROOT / "static" / "css" / "app.css").read_text(encoding="utf-8")


def test_resort_page_has_a_terrain_tab_for_resorts_with_a_map():
    src = (ROOT / "static" / "js" / "resort.js").read_text(encoding="utf-8")
    assert "api('/api/terrain')" in src and "tids.has(RID)" in src            # only resorts on the Terrain page get the tab
    assert "['terrain', 'Terrain']" in src and "tab === 'terrain'" in src
    assert "/terrain?resort=${RID}&embed=1" in src                              # the map itself, in a frame (no clashing globals)
    assert "/api/terrain/${RID}/history" in src
    assert not re.findall(r"https?://", src)                                    # no outside hosts
    t = (ROOT / "static" / "js" / "terrain.js").read_text(encoding="utf-8")
    assert "get('embed') === '1'" in t and "classList.add('embed')" in t
    assert "if (!TEMBED) try { localStorage.setItem('snow.terrain'" in t        # an embedded map never changes the remembered resort
    assert "body.embed .appbar { display: none; }" in (ROOT / "static" / "css" / "app.css").read_text(encoding="utf-8")


# ---------------------------------------------------------------- per-resort settings files (app/terrain_data/resorts/<id>.json)
@pytest.mark.parametrize("rid", terrain.RESORT_IDS)
def test_resort_settings_are_complete(rid):
    from app.resorts import BY_ID
    c = terrain.load_config(rid)
    assert rid in BY_ID, f"{rid} is not a resort in app/resorts.py"
    s_, w, n, e = c["bbox"]
    assert s_ < BY_ID[rid]["lat"] < n and w < BY_ID[rid]["lon"] < e, "the map area must contain the resort"
    assert 0 < n - s_ < 0.3 and 0 < e - w < 0.3
    terrain.make_adapter(c["feed"])                                        # the feed kind exists (built in or app/terrain_feeds/)
    assert re.fullmatch(r"(way|relation)/\d+", c["osm_area"]), "the resort's ski-area boundary, so a neighbour's lines are dropped"
    assert (terrain.GEO_DIR / f"{rid}.geojson").exists()
    assert (terrain.ALIAS_DIR / f"{rid}_aliases.json").exists()
    if "map" in c:
        m = c["map"]
        assert m["url"].startswith("https://") and m["page"].startswith("https://") and "(c)" in m["credit"]
        assert 1500 <= m["width"] <= 4000 and 0.3 < m["map_x1"] <= 1.0
        assert terrain.load_labels(rid), f"{rid} has a map set up but no labels file"
    # a sections file (optional) may only name pieces that exist, and no piece may belong to two rows
    sec = terrain.load_sections(rid)
    geo_ids = {f["properties"]["id"] for f in terrain.load_geo(rid)["features"]}
    label_ids = {l["id"] for l in (terrain.load_labels(rid) or {"labels": []})["labels"]}
    for part, known in (("ways", geo_ids), ("labels", label_ids)):
        seen: set = set()
        for name, ids in sec[part].items():
            assert ids <= known, f"{rid} sections: {name} names {part} that do not exist: {sorted(ids - known)}"
            assert not ids & seen, f"{rid} sections: {part} {sorted(ids & seen)} belong to two rows"
            seen |= ids


def test_winter_parks_village_way_sections_are_all_set_up():
    sec = terrain.load_sections("winter-park")
    rows = ["Bowl", "Switchyard", "Switchyard to Mountain Road", "Mountain Road", "Parkway Bypass", "Tunnel to Parkway"]
    vw = {terrain.skey(f"Village Way - {r}") for r in rows}
    assert vw <= set(sec["ways"]) and vw <= set(sec["labels"])
    assert all(sec["ways"][terrain.skey(f"Village Way - {r}")] and sec["labels"][terrain.skey(f"Village Way - {r}")] for r in rows)
    # and the sections no longer share one alias target, which would make the most open one win again
    assert terrain.norm("Village Way") not in terrain.load_aliases("winter-park").values()


def test_a_bad_settings_file_only_breaks_its_own_resort(monkeypatch):
    with pytest.raises(ValueError):
        terrain.make_adapter({"kind": "../evil"})
    with pytest.raises(ModuleNotFoundError):
        terrain.make_adapter({"kind": "no_such_feed"})
    broken = terrain._broken(ModuleNotFoundError("x"))
    with pytest.raises(RuntimeError):
        broken(None)


# ---------- "scheduled" wording ----------
@pytest.mark.parametrize("raw", ["Scheduled", "scheduled to open", "Expected", "Expected to Open", "Expected 10:00 AM", "Opening Soon",
                                 "Planned", "Opens later today", "Pending", "SCHEDULED_TO_OPEN"])
def test_wording_that_means_it_will_open_later_is_scheduled(raw):
    assert terrain.status_of(raw) == "scheduled" and terrain.classify(raw)[1] is True


@pytest.mark.parametrize("raw", ["Closed for Season", "Not Scheduled", "Unscheduled", "Closed - expected next week", "weird", "", None])
def test_wording_that_says_it_is_not_happening_or_is_unknown_stays_closed(raw):
    assert terrain.status_of(raw) == "closed"


def test_unknown_wording_is_reported_but_known_closed_wording_is_not(tmp_path):
    a = Archive(tmp_path / "a.db")
    feed = lambda client: [item("A", "closed", raw="Closed"), item("B", "closed", raw="Closed for Season"),
                           item("C", "closed", raw="Temporarily Unavailable"), item("D", "scheduled", raw="Scheduled to Open"),
                           item("E", "open", raw="Open")]
    saved = dict(terrain.PROVIDERS)
    terrain.PROVIDERS.clear(); terrain.PROVIDERS["winter-park"] = feed
    try:
        out, words = terrain.poll(a, None, "winter-park", now=DEC6_10AM)
        status, detail = terrain._poll_each(a, None, ["winter-park"], DEC6_10AM)
    finally:
        terrain.PROVIDERS.clear(); terrain.PROVIDERS.update(saved)
    assert words == ["Temporarily Unavailable"]
    assert "unmapped status wording (shown closed): winter-park: 'Temporarily Unavailable'" in detail
    stored = terrain.load(a, "winter-park")["items"]
    assert all("raw" not in i for i in stored)                   # the feed's word is only for the report, the document keeps its shape
    assert {i["name"]: i["status"] for i in stored}["D"] == "scheduled"


def test_scheduled_lifts_are_counted_and_not_counted_as_open():
    geo = {"features": [feat(1, "Zephyr Express", "lift", None), feat(2, "Sleepers")]}
    v = terrain.build_view("x", [item("Zephyr Express", "scheduled", "lift"), item("Sleepers", "open")], geo)
    assert v["features"][0]["status"] == "scheduled"
    assert v["counts"]["lift"] == {"open": 0, "hold": 0, "scheduled": 1, "total": 1}
    assert v["counts"]["trail"] == {"open": 1, "hold": 0, "scheduled": 0, "total": 1}


def test_expected_and_on_hold_are_two_statuses_with_their_own_colour_and_meaning():
    geo = {"features": [feat(1, "Sleepers"), feat(2, "Mary Jane")]}
    v = terrain.build_view("x", [item("Sleepers", terrain.status_of("expected")), item("Mary Jane", terrain.status_of("on-hold"))], geo)
    assert [f["status"] for f in v["features"]] == ["scheduled", "hold"]
    assert (v["counts"]["trail"]["scheduled"], v["counts"]["trail"]["hold"]) == (1, 1)
    js = (Path(__file__).resolve().parents[1] / "static" / "js" / "terrain.js").read_text(encoding="utf-8")
    wait, sched = re.search(r"const WAIT = '(#\w{6})', SCHED = '(#\w{6})'", js).groups()
    assert sched == "#d6248f" and wait == "#d98e04"                 # yellow beside amber read as one status
    assert "scheduled: 'expected'" in js and "STAT_DEF.scheduled" in js and "STAT_DEF.hold" in js      # both are defined in the key


# ---------- any hour, but lifts only when they can be running ----------
from datetime import datetime, timezone                                    # noqa: E402
from zoneinfo import ZoneInfo                                              # noqa: E402

DEN, LA = "America/Denver", "America/Los_Angeles"


def utc(y, mo, d, h, mi=7):
    return datetime(y, mo, d, h, mi, tzinfo=timezone.utc).timestamp()


def at_local(tz, h, mi=7, day=(2026, 1, 15)):
    return datetime(*day, h, mi, tzinfo=ZoneInfo(tz)).timestamp()


@pytest.mark.parametrize("tz", [DEN, LA])
def test_lifts_can_be_trusted_from_nine_to_four_on_the_resorts_own_clock(tz):
    assert [terrain.lifts_live(at_local(tz, h), tz) for h in (0, 5, 8, 9, 12, 15, 16, 17, 23)] == \
        [False, False, False, True, True, True, False, False, False]
    assert terrain.lifts_live(at_local(tz, 8, 59), tz) is False and terrain.lifts_live(at_local(tz, 15, 59), tz) is True


def test_a_resorts_lift_hours_follow_its_time_zone_and_daylight_saving():
    t = utc(2026, 1, 15, 16)                     # 09:07 Denver, 08:07 Los Angeles (winter)
    assert terrain.lifts_live(t, DEN) and not terrain.lifts_live(t, LA)
    t = utc(2026, 7, 15, 15)                     # 09:07 Denver, 08:07 Los Angeles (summer: both clocks an hour later in UTC)
    assert terrain.lifts_live(t, DEN) and not terrain.lifts_live(t, LA)


def test_a_night_poll_updates_trails_and_keeps_the_stored_lifts(tmp_path):
    a = Archive(tmp_path / "a.db")
    day = [item("Sleepers", "open"), item("Zephyr Express", "open", "lift"), item("Gondola", "open", "lift")]
    assert terrain.store(a, "winter-park", day, now=1.0) == "stored"
    night = [item("Sleepers", "closed"), item("Zephyr Express", "closed", "lift"), item("Gondola", "closed", "lift"), item("Mary Jane", "open")]
    assert terrain.store(a, "winter-park", night, now=2.0, live=False) == "stored"
    doc = terrain.load(a, "winter-park")
    got = {(i["kind"], i["name"]): i["status"] for i in doc["items"]}
    assert got == {("trail", "Sleepers"): "closed", ("trail", "Mary Jane"): "open",
                   ("lift", "Zephyr Express"): "open", ("lift", "Gondola"): "open"}
    assert doc["fetched"] == 2.0
    assert terrain.store(a, "winter-park", night, now=3.0, live=False) == "have"          # the same night reading again: nothing to write
    assert terrain.store(a, "winter-park", night, now=4.0, live=True) == "stored"         # a daytime reading of the same words is believed
    assert {i["status"] for i in terrain.load(a, "winter-park")["items"] if i["kind"] == "lift"} == {"closed"}


def test_a_night_poll_with_nothing_stored_yet_takes_the_feeds_lifts(tmp_path):
    a = Archive(tmp_path / "a.db")
    items = [item("Sleepers"), item("Zephyr Express", "closed", "lift")]
    assert terrain.store(a, "winter-park", items, now=1.0, live=False) == "stored"
    assert terrain.load(a, "winter-park")["items"] == items


def test_a_night_poll_leaves_the_days_lifts_alone_but_folds_in_trails(tmp_path):
    a = Archive(tmp_path / "a.db")
    day = [item("Sleepers", "open"), item("Zephyr Express", "open", "lift")]
    terrain.record_day(a, "winter-park", day, now=utc(2026, 1, 15, 18))                # 11:07 Denver
    night = [item("Sleepers", "closed"), item("Mary Jane", "open"), item("Zephyr Express", "closed", "lift")]
    terrain.record_day(a, "winter-park", night, now=utc(2026, 1, 15, 23, 30), live=False)    # 16:30 Denver, still the 15th
    doc = a.kv_get(terrain.day_key("winter-park", "2026-01-15"))
    assert doc["trail"] == {"Sleepers": "open", "Mary Jane": "open"} and doc["lift"] == {"Zephyr Express": "open"}
    assert doc["polls"] == 2
    assert a.kv_get(terrain.days_key("winter-park"))["days"]["2026-01-15"]["lift"] == [1, 1]


def test_a_day_with_only_night_polls_has_trails_and_no_lift_count(tmp_path):
    a = Archive(tmp_path / "a.db")
    terrain.record_day(a, "winter-park", [item("Sleepers"), item("Zephyr Express", "closed", "lift")], now=utc(2026, 1, 15, 8), live=False)
    row = a.kv_get(terrain.days_key("winter-park"))["days"]["2026-01-15"]      # 01:07 Denver
    assert row["trail"] == [1, 1] and row["lift"] == [0, 0] and row["polls"] == 1


def test_poll_decides_by_the_resorts_clock_and_any_run_updates_the_trails(tmp_path, monkeypatch):
    """The reported failure: the only runs GitHub delivered came after dark and were thrown away. Now they update the trails."""
    a = Archive(tmp_path / "a.db")
    feed = {"v": [item("Sleepers", "open"), item("Zephyr Express", "open", "lift")]}
    monkeypatch.setattr(terrain, "PROVIDERS", {"winter-park": lambda client: feed["v"]})
    monkeypatch.setattr(terrain, "load_config", lambda rid: {})
    terrain.poll(a, None, "winter-park", now=utc(2026, 12, 11, 20))                     # 13:07 Denver, lifts running
    feed["v"] = [item("Sleepers", "closed"), item("Zephyr Express", "closed", "lift"), item("Mary Jane", "open")]
    out, _ = terrain.poll(a, None, "winter-park", now=utc(2026, 12, 14, 5, 38))         # 22:38 Denver, the run that finally came
    assert out == "stored"
    got = {i["name"]: i["status"] for i in terrain.load(a, "winter-park")["items"]}
    assert got == {"Sleepers": "closed", "Mary Jane": "open", "Zephyr Express": "open"}
    assert terrain.day_of(utc(2026, 12, 14, 5, 38)) == "2026-12-13"
    assert a.kv_get(terrain.day_key("winter-park", "2026-12-13"))["trail"] == {"Sleepers": "closed", "Mary Jane": "open"}


def test_a_resorts_day_follows_its_own_time_zone(tmp_path, monkeypatch):
    a = Archive(tmp_path / "a.db")
    monkeypatch.setattr(terrain, "load_config", lambda rid: {"tz": "Pacific/Auckland"})
    now = utc(2026, 1, 15, 15)                         # still the 15th in Denver, already the 16th in Auckland
    assert terrain.day_of(now) == "2026-01-15" and terrain.day_of(now, "Pacific/Auckland") == "2026-01-16"
    assert terrain.record_day(a, "winter-park", [item("Sleepers")], now=now) == "2026-01-16"


# ---------------------------------------------------------------- lifts-only resorts (Aspen Snowmass: the feed has lifts and no runs)
LIFTS_ONLY = {"aspen", "aspen-highlands", "buttermilk", "snowmass"}


def test_aspen_snowmass_is_lifts_only_and_nobody_else_is():
    assert {r for r in terrain.RESORT_IDS if terrain.lifts_only(r)} == LIFTS_ONLY
    assert not terrain.lifts_only("not-a-resort")
    for rid in LIFTS_ONLY:
        assert terrain.load_config(rid)["feed"]["kind"] == "aspen_lifts" and "map" not in terrain.load_config(rid)


def test_the_view_says_lifts_only_and_counts_no_runs(tmp_path):
    a = Archive(tmp_path / "a.db")
    assert terrain.view(a, "snowmass")["lifts_only"] is True and terrain.view(a, "winter-park")["lifts_only"] is False
    terrain.store(a, "snowmass", [{"kind": "lift", "name": "Big Burn", "status": "open", "difficulty": None, "groomed": None}], now=5.0)
    v = terrain.view(a, "snowmass")
    assert v["lifts_only"] is True and v["counts"]["trail"]["total"] == 0 and v["counts"]["lift"]["open"] == 1
    geo = {f["properties"]["id"]: f["properties"] for f in terrain.load_geo("snowmass")["features"]}
    assert all(f["status"] == "unknown" for f in v["features"] if geo[f["id"]]["kind"] == "trail")      # no run has a status


def test_the_page_tells_a_lifts_only_resort_apart():
    t = (ROOT / "static" / "js" / "terrain.js").read_text(encoding="utf-8")
    assert "const tlo = () =>" in t and "run status not published" in t and "Lifts only:" in t
    assert "(z < 13 || tlo())" in t                                             # no run names on a map whose runs have no status
    r = (ROOT / "static" / "js" / "resort.js").read_text(encoding="utf-8")
    assert "TERRAIN_LO.has(RID)" in r and "lifts_only" in r
