"""Storm scenarios: members grouped by how their snow accumulates, stored by the data job, read lightly by the website."""
import json
from datetime import date

import numpy as np
import pytest

from app import derive, scenarios
from app.archive import Archive
from app.resorts import LOC_BY_ID, LOCS, POINTS, RESORTS
from tests.test_archive import payload
from tests.test_archive_backends import arch as backend_arch    # noqa: F401  (fixture: SQLite, and Postgres when SNOW_TEST_PG_URL is set)

START = date(2026, 11, 16)
LOC = LOCS[0]
H = 384


def members_payload(storms, hours=H, nan_after=None, nan_members=None):
    """A payload whose member i has `storms[i]` = {hour index: liquid inches} (20F everywhere: ratio 16)."""
    p = payload(START, {}, members=len(storms), hours=hours)
    for i, storm in enumerate(storms):
        col = "precipitation" if i == 0 else f"precipitation_member{i:02d}"
        v = [0.0] * hours
        for k, inch in storm.items():
            v[k] = inch
        if nan_after is not None and (nan_members is None or i in nan_members):
            v[nan_after:] = [None] * (hours - nan_after)
        p["hourly"][col] = v
    return p


def bimodal(n=20):
    early, late = 2 * 24 + 12, 10 * 24 + 12             # storm on day 3 (0.5 in liquid) or on day 11 (0.25 in)
    return [{early: 0.5} if i < n // 2 else {late: 0.25} for i in range(n)]


def doc_of(p, loc=LOC):
    return scenarios.from_payload(p, loc)


# ---------------------------------------------------------------- grouping
def test_members_split_into_an_early_big_storm_and_a_late_small_one():
    doc = doc_of(members_payload(bimodal()))
    g = doc["levels"]["mid"]["groups"]
    assert [x["n"] for x in g] == [10, 10] and [x["w"] for x in g] == [0.5, 0.5]
    assert g[0]["cum"][-1] == pytest.approx(8.0, abs=0.1) and g[1]["cum"][-1] == pytest.approx(4.0, abs=0.1)     # largest total first
    first_rise = lambda cum: next(i for i, v in enumerate(cum) if v and v > 0.5)
    assert first_rise(g[0]["cum"]) < first_rise(g[1]["cum"])                                                       # the big one lands earlier
    assert (np.array(g[0]["cum"][:4]) == 0).all()                                                                  # nothing before the storm


def test_members_that_agree_are_one_group():
    rng = np.random.default_rng(1)
    storms = [{3 * 24 + 12: 0.4 + 0.02 * float(rng.random())} for _ in range(20)]
    g = doc_of(members_payload(storms))["levels"]["mid"]["groups"]
    assert len(g) == 1 and g[0]["w"] == 1.0 and g[0]["n"] == 20


def test_a_dry_ensemble_is_one_group_of_zeros():
    g = doc_of(members_payload([{} for _ in range(12)]))["levels"]["mid"]["groups"]
    assert len(g) == 1 and max(g[0]["cum"]) == 0


def test_three_storm_timings_give_three_groups_and_a_stray_member_does_not_make_a_fourth_or_a_group_of_one():
    storms = [{1 * 24 + 12: 0.5} for _ in range(8)] + [{6 * 24 + 12: 0.4} for _ in range(8)] + [{12 * 24 + 12: 0.3} for _ in range(8)]
    assert [x["n"] for x in doc_of(members_payload(storms))["levels"]["mid"]["groups"]] == [8, 8, 8]
    stray = bimodal(20)
    stray[0] = {6 * 24 + 12: 0.5}                          # one member of its own: below the minimum group
    assert sorted(x["n"] for x in doc_of(members_payload(stray))["levels"]["mid"]["groups"]) in ([10, 10], [9, 11], [11, 9])


def test_grouping_is_deterministic():
    p = members_payload(bimodal(24))
    assert json.dumps(doc_of(p)) == json.dumps(doc_of(p))


def test_group_weights_sum_to_one_and_their_lines_average_to_the_mean_line():
    storms = bimodal(20)
    storms[3] = {5 * 24 + 12: 0.3}
    for lv, d in doc_of(members_payload(storms))["levels"].items():
        assert sum(g["w"] for g in d["groups"]) == pytest.approx(1.0, abs=0.01)
        avg = sum(g["w"] * g["cum"][-1] for g in d["groups"])
        assert avg == pytest.approx(d["mean"][-1], abs=0.3), lv


def test_every_group_is_the_same_members_at_every_level():
    d = doc_of(members_payload(bimodal()), dict(LOC, base_m=LOC["elev_m"] - 400, top_m=LOC["elev_m"] + 400))
    assert set(d["levels"]) == {"base", "mid", "top"}
    shapes = {lv: [(g["n"], g["w"]) for g in v["groups"]] for lv, v in d["levels"].items()}
    assert shapes["base"] == shapes["mid"] == shapes["top"]


# ---------------------------------------------------------------- the 6 hour steps
def test_steps_end_on_utc_multiples_of_six_hours_and_follow_each_other():
    doc = doc_of(members_payload(bimodal()))
    assert doc["step"] == 6 * 3600 and doc["t0"] % (6 * 3600) == 0
    assert 55 <= doc["n"] <= 64
    for lv in doc["levels"].values():
        assert len(lv["mean"]) == len(lv["p10"]) == len(lv["p90"]) == doc["n"]
        assert all(len(g["cum"]) == doc["n"] for g in lv["groups"])
        assert lv["mean"] == sorted(lv["mean"])                                  # running totals never fall
        assert all(a <= m <= b for a, m, b in zip(lv["p10"], lv["mean"], lv["p90"]))


def test_a_storm_is_counted_in_the_step_that_holds_its_hour():
    """Liquid stamped 12:00 local on Nov 18 (19:00 UTC) fell in the hour 18:00-19:00 UTC, so in the step that ends at 00:00 UTC Nov 19."""
    doc = doc_of(members_payload([{2 * 24 + 12: 1.0}] * 8))
    mean = doc["levels"]["mid"]["mean"]
    rise = next(i for i, v in enumerate(mean) if v > 0)
    from datetime import datetime, timezone
    end = datetime.fromtimestamp(doc["t0"] + rise * doc["step"], timezone.utc)
    assert (end.month, end.day, end.hour) == (11, 19, 0)
    assert mean[-1] == pytest.approx(16.0, abs=0.1)


def test_the_last_step_is_dropped_unless_whole_and_a_model_that_stops_early_ends_its_lines():
    doc = doc_of(members_payload(bimodal(), nan_after=200))
    assert 30 <= doc["n"] <= 34
    assert None not in doc["levels"]["mid"]["mean"] and None not in doc["levels"]["mid"]["groups"][0]["cum"]


def test_members_that_stop_early_leave_the_line_to_the_rest():
    doc = doc_of(members_payload(bimodal(20), nan_after=250, nan_members=set(range(0, 20, 5))))
    mean = doc["levels"]["mid"]["mean"]
    assert doc["n"] > 41 and None not in mean and mean[-1] > 0


# ---------------------------------------------------------------- same numbers as the rest of the app
def test_final_totals_match_the_daily_arrays():
    p = members_payload(bimodal())
    d = derive.derive_point(p, LOC)
    want = float(d.snow["mid"].sum(axis=1).mean())
    assert doc_of(p)["levels"]["mid"]["mean"][-1] == pytest.approx(want, abs=0.1)


def test_a_document_is_small():
    storms = [{1 * 24 + 12: 0.5} for _ in range(8)] + [{6 * 24 + 12: 0.4} for _ in range(8)] + [{12 * 24 + 12: 0.3} for _ in range(8)]
    doc = doc_of(members_payload(storms), dict(LOC, base_m=LOC["elev_m"] - 400, top_m=LOC["elev_m"] + 400))
    assert len(json.dumps(doc, separators=(",", ":"))) < 8000


# ---------------------------------------------------------------- stored in kv
def _put(a, model, run, n=12):
    pts = {loc["id"]: members_payload(bimodal(n)) for loc in LOCS}
    a.put_points(model, run, 1_700_000_000, pts)
    return pts


def test_kv_many_round_trips(backend_arch):
    a = backend_arch
    assert a.kv_get_many(["x", "y"]) == {} and a.kv_set_many({}) == 0
    a.kv_set_many({"x": {"a": 1}, "y": [1, 2]})
    a.kv_set_many({"x": {"a": 2}})                                   # overwritten, not duplicated
    assert a.kv_get_many(["x", "y", "z"]) == {"x": {"a": 2}, "y": [1, 2]}


def test_store_run_writes_one_document_per_resort_and_none_for_gauges(backend_arch):
    a = backend_arch
    pts = {**{loc["id"]: members_payload(bimodal(12)) for loc in LOCS}, "st-123-co": members_payload(bimodal(12))}
    assert scenarios.store_run(a, "gfs_seamless", "r1", 1_700_000_000, pts) == len(RESORTS)      # resorts only
    w = a.kv_get(scenarios.key("gfs_seamless", LOCS[0]["id"]))
    assert w["run"] == "r1" and w["v"] == scenarios.ALGO_VERSION and w["doc"]["levels"]["mid"]["groups"]
    assert a.kv_get(scenarios.key("gfs_seamless", "st-123-co")) is None
    assert a.kv_get(scenarios.key("gfs_seamless", POINTS[0]["id"])) is None                       # nor for a map-grid point


def test_lookup_returns_only_documents_built_from_exactly_these_runs(backend_arch):
    a = backend_arch
    scenarios.store_run(a, "gfs_seamless", "r1", 1, {LOCS[0]["id"]: members_payload(bimodal(12))})
    rid = LOCS[0]["id"]
    assert set(scenarios.lookup(a, {"gfs_seamless": "r1"}, rid)) == {"gfs_seamless"}
    assert scenarios.lookup(a, {"gfs_seamless": "r2"}, rid) == {}                     # a newer run is loaded: the stored one is stale
    assert scenarios.lookup(a, {"ecmwf_ifs025": "r1"}, rid) == {}                     # never stored
    w = a.kv_get(scenarios.key("gfs_seamless", rid))
    a.kv_set(scenarios.key("gfs_seamless", rid), {**w, "v": scenarios.ALGO_VERSION + 1})
    assert scenarios.lookup(a, {"gfs_seamless": "r1"}, rid) == {}                     # another version of the grouping


def test_repair_builds_what_is_missing_once_and_reads_nothing_when_all_is_there(tmp_path):
    a = Archive(tmp_path / "a.db")
    _put(a, "gfs_seamless", "r1")
    out = scenarios.repair(a)
    assert out == {"runs": 1, "docs": len(RESORTS)}
    reads = []
    orig = a.get_run_lazy
    a.get_run_lazy = lambda *x, **k: reads.append(x) or orig(*x, **k)
    assert scenarios.repair(a) == {"runs": 0, "docs": 0} and reads == []              # nothing missing: no payload is read
    a.kv_set(scenarios.key("gfs_seamless", RESORTS[2]["id"]), {"v": 0, "run": "r1", "doc": {}})
    assert scenarios.repair(a) == {"runs": 1, "docs": 1}                              # one stale document: only it is rebuilt
    assert len(reads) == 1 and list(reads[0][2]) == [RESORTS[2]["id"]]


def test_the_ingest_stores_the_documents_next_to_the_derived_rows(tmp_path):
    from app.ingest import Ingestor
    a = Archive(tmp_path / "a.db")
    ing = Ingestor(a, None, LOCS)
    pts = {loc["id"]: members_payload(bimodal(12)) for loc in LOCS}
    a.put_points("gfs_seamless", "r1", 1_700_000_000, pts)
    from types import SimpleNamespace
    ing._derive("gfs_seamless", SimpleNamespace(key="r1", init_utc=1_700_000_000), pts)
    assert ing.derive_error is None
    assert a.kv_get(scenarios.key("gfs_seamless", LOCS[1]["id"]))["run"] == "r1"
    assert len(a.derived_points("gfs_seamless", "r1")) == len(LOCS)


# ---------------------------------------------------------------- the route
CORE = ("ecmwf_ifs025", "gfs_seamless")


@pytest.fixture
def web(tmp_path, monkeypatch):
    """app.main imported against a throwaway archive (never data/archive.db, never a database named by a .env file), offline."""
    import importlib
    import sys
    import app.config
    for k, v in {"SNOW_ARCHIVE": str(tmp_path / "a.db"), "SNOW_DB_URL": "", "SNOW_OFFLINE": "1", "SNOW_ROLE": "all", "SNOW_POLL": "0",
                 "SNOW_CACHE_DIR": "", "SNOW_STORAGE": "local", "SNOW_RADAR": "0"}.items():
        monkeypatch.setenv(k, v)
    importlib.reload(app.config)
    sys.modules.pop("app.main", None)
    main = importlib.import_module("app.main")
    for mid in CORE:
        main.archive.put_points(mid, f"{mid}-k0", 1_700_000_000, {loc["id"]: members_payload(bimodal(12)) for loc in LOCS})
    derive.fill_missing(main.archive, CORE)
    main.svc.reload()
    from fastapi.testclient import TestClient
    yield main, TestClient(main.app)
    sys.modules.pop("app.main", None)
    monkeypatch.undo()
    importlib.reload(app.config)


def _count_payload_reads(main):
    reads = []
    orig = main.archive.get_run_lazy
    main.archive.get_run_lazy = lambda *a, **k: reads.append(a) or orig(*a, **k)
    return reads


def test_the_route_serves_the_stored_documents_without_reading_a_payload(web):
    main, cl = web
    rid = LOCS[0]["id"]
    for mid in CORE:
        scenarios.store_run(main.archive, mid, f"{mid}-k0", 1_700_000_000, {rid: members_payload(bimodal(12))})
    reads = _count_payload_reads(main)
    body = cl.get(f"/api/scenarios/{rid}").json()
    assert reads == []
    assert [m["id"] for m in body["models"]] == list(CORE) and {m["source"] for m in body["models"]} == {"stored"}
    m = body["models"][0]
    assert body["step_h"] == 6 and m["run"] == f"{CORE[0]}-k0" and m["levels"]["mid"]["groups"][0]["w"] == 0.5 and m["short"] and "ai" in m


def test_the_route_builds_a_missing_or_stale_document_from_the_payload(web):
    main, cl = web
    rid = LOCS[0]["id"]
    want = scenarios.from_payload(members_payload(bimodal(12)), LOC_BY_ID[rid])
    body = cl.get(f"/api/scenarios/{rid}").json()                       # nothing stored yet
    assert {m["source"] for m in body["models"]} == {"computed"}
    got = body["models"][0]
    assert got["levels"]["mid"]["groups"] == want["levels"]["mid"]["groups"] and got["t0"] == want["t0"] and got["n"] == want["n"]


def test_a_document_of_another_run_is_not_used_but_a_current_one_beside_it_is(web):
    main, cl = web
    rid = LOCS[0]["id"]
    want = scenarios.from_payload(members_payload(bimodal(12)), LOC_BY_ID[rid])
    main.archive.kv_set(scenarios.key(CORE[0], rid), scenarios.wrap(f"{CORE[0]}-k0", want))                         # current
    main.archive.kv_set(scenarios.key(CORE[1], rid), scenarios.wrap("some-older-run", {**want, "n": 1, "levels": {}}))   # stale
    body = cl.get(f"/api/scenarios/{rid}").json()
    assert {m["id"]: m["source"] for m in body["models"]} == {CORE[0]: "stored", CORE[1]: "computed"}
    assert body["models"][1]["levels"]["mid"]["groups"] == want["levels"]["mid"]["groups"]


def test_the_route_knows_its_resorts(web):
    _, cl = web
    assert cl.get("/api/scenarios/nowhere").status_code == 404


# ---------------------------------------------------------------- the page (read as text, like the other front-end suites)
def _read(path):
    from pathlib import Path
    return (Path(__file__).resolve().parent.parent / path).read_text(encoding="utf-8")


def test_the_models_tab_draws_the_scenario_lines_above_the_ranked_list():
    html, js = _read("static/pages/resort.html"), _read("static/js/resort.js")
    assert html.index("hourly.js") < html.index("scenarios.js") < html.index("resort.js")          # it uses hourOf() from hourly.js
    models = js[js.index("tab === 'models'"):js.index("tab === 'observed'")]
    assert "'/api/scenarios/' + RID" in models and "drawScenarios(" in models and "drawModels(" in models
    assert models.index("drawScenarios(") < models.index("drawModels(")


def test_the_scenario_chart_takes_its_colours_from_tokens_and_its_scale_from_the_settings():
    import re
    js, css = _read("static/js/scenarios.js"), _read("static/css/app.css")
    assert not re.search(r"#[0-9a-fA-F]{3,8}\b", js)                                                # no typed hex: hues are --m1..--m6
    assert all(f"--m{i}:" in css for i in range(1, 7))
    assert "S.orog" in js and "S.level" in js and "S.models" in js                                  # the answer is one for every setting; the page applies them
    assert "fetch(" not in js and "api(" not in js                                                 # it only draws what resort.js fetched


def test_the_chart_shows_the_dashed_scenarios_by_default_and_the_solid_median_on_request():
    js = _read("static/js/scenarios.js")
    assert "let SCEN_VIEW = 'scen'" in js                                                          # default: the dashed scenario lines
    assert all(f"['{k}'," in js for k in ("scen", "med", "both")) and "dominant" not in js.lower()
    assert "showScen()" in js and "showMed()" in js                                                # the same switches for the lines and the tooltip
    assert "'stroke-dasharray': SCEN_DASH" in js                                                   # scenarios dashed
    assert "L.p50" in js and "L.mean" not in js                                                    # the solid line is the median of all members



def test_the_chart_can_show_the_running_total_or_the_snow_of_each_6_hour_step():
    js = _read("static/js/scenarios.js")
    assert "let SCEN_METRIC = 'cum'" in js and "['cum', 'Accumulation'" in js and "['step', '6 h totals'" in js
    assert "stepsOf(" in js and "scenarioPath(m, v, x, y, cumMode)" in js          # per-step lines start at their first step, totals at zero
    assert "one && cumMode" in js                                                  # the 10-90% band and end labels belong to the running total only


def test_the_scenarios_of_a_model_hold_all_of_its_members_at_every_level():
    three = [{1 * 24 + 12: 0.5} for _ in range(8)] + [{6 * 24 + 12: 0.4} for _ in range(8)] + [{12 * 24 + 12: 0.3} for _ in range(8)]
    for storms in (bimodal(20), three, [{3 * 24 + 12: 0.4}] * 12):
        doc = doc_of(members_payload(storms), dict(LOC, base_m=LOC["elev_m"] - 400, top_m=LOC["elev_m"] + 400))
        for lv, d in doc["levels"].items():
            assert sum(g["n"] for g in d["groups"]) == doc["members"] == len(storms), lv
            assert sum(g["w"] for g in d["groups"]) == pytest.approx(1.0, abs=0.002), lv


def test_the_page_prints_every_share_from_one_rounding_that_adds_up_to_100():
    js = _read("static/js/scenarios.js")
    assert "function sharesOf(" in js and "pc: pcs[i]" in js
    assert "pct(g.w)" not in js                                                    # no second rounding of the stored weights
    assert js.count("g.pc}%") >= 3                                                 # end label, tooltip and the split line use the same numbers
    assert "split.hidden = !iso" in js and "total ${L.groups.reduce" in js        # the isolated model's whole split, which adds up to 100%
    assert "add up to 100%" in js


def test_hovering_a_model_fades_the_others_and_the_lines_are_thin():
    js = _read("static/js/scenarios.js")
    css = _read("static/css/app.css")
    assert "class: 'scen-m'" in js and "focus = (id)" in js and "scen-dim" in js
    assert "onpointerenter: () => focus(m.id)" in js and "focus(near)" in js
    assert ".scen-dim" in css and ".scen-m" in css
    assert "1.5 + 1.5 * g.w" not in js and "1.1 + 1.1 * g.w" in js                  # thinner scenario lines
    assert "Hover a model" in js


# ---------------------------------------------------------------- the model's own line: the median of all its members
def test_the_model_line_is_the_sites_median_of_all_members_running_totals():
    """Same quantile as every accumulation view (stats.wquantile: the lower middle member), not an interpolated one."""
    from app import stats
    doc = doc_of(members_payload(bimodal(20)))                 # 10 members end at 8 in, 10 at 4 in
    lv = doc["levels"]["mid"]
    assert lv["p50"][-1] == 4.0 and lv["mean"][-1] == pytest.approx(6.0, abs=0.1)                 # the lower middle value, where a mean says 6
    assert all(a <= m <= b for a, m, b in zip(lv["p10"], lv["p50"], lv["p90"])) and lv["p50"] == sorted(lv["p50"])
    rng = np.random.default_rng(7)
    storms = [{3 * 24 + 12: float(rng.uniform(0.05, 0.9))} for _ in range(31)]
    p = members_payload(storms)
    totals = derive.derive_point(p, LOC).snow["mid"].sum(axis=1)
    want = stats.wquantile(totals, np.ones(len(totals)), 0.5)
    assert doc_of(p)["levels"]["mid"]["p50"][-1] == pytest.approx(want, abs=0.1)


def test_the_median_line_does_not_follow_the_biggest_scenario():
    storms = [{2 * 24 + 12: 0.25}] * 8 + [{2 * 24 + 12: 0.5}] * 7 + [{2 * 24 + 12: 0.75}] * 7          # 4 in, 8 in, 12 in
    lv = doc_of(members_payload(storms))["levels"]["mid"]
    biggest = max(lv["groups"], key=lambda g: g["n"])
    assert lv["p50"][-1] == 8.0 and biggest["cum"][-1] == pytest.approx(4.0, abs=0.1)
    assert sum(g["n"] for g in lv["groups"]) == 22


def test_the_documents_carry_the_new_layout_version_so_older_ones_are_rebuilt():
    assert scenarios.ALGO_VERSION >= 2
    assert "p50" in doc_of(members_payload(bimodal(12)))["levels"]["mid"]
