"""The committed SNOTEL verification stations: well formed, near their resorts, and never mixed into the resort dataset."""
from datetime import date

from app import stations as S
from app.archive import Archive
from app.ingest import MODELS
from app.resorts import BY_ID, LOC_BY_ID, LOCS
from app.service import Service, assemble
from app.snotel import km_between
from tests.test_archive import all_points, payload


def test_every_row_is_an_sntl_station_near_a_resort():
    rows = S._load()
    assert rows
    for r in rows:
        num, state, net = r["triplet"].split(":")
        assert net == "SNTL" and num.isdigit() and state in ("CO", "UT", "WY", "MT")
        resort = BY_ID[r["resort"]]
        assert km_between(resort["lat"], resort["lon"], r["lat"], r["lon"]) < 65 and abs(r["km"] - km_between(resort["lat"], resort["lon"], r["lat"], r["lon"])) < 1.0
        assert 1500 < r["elev_m"] < 4300 and r["rank"] in (1, 2, 3)


def test_every_resort_has_a_station_and_a_region():
    have = {r["resort"] for r in S._load()}
    # California's resorts have a region but no verification stations yet: scripts/pick_stations.py would have to be re-run, which
    # re-picks every resort's stations and would break the continuity of the scores already stored
    # The resorts added with the Ikon/Epic terrain batch (Dec 2026) have no stations of their own either, for the same reason; four of
    # them sit among stations that other resorts already have (Snowbird by Alta, Solitude by Brighton, Snowbasin and Telluride alone).
    no_stations_yet = {"snowbird", "solitude", "snowbasin", "telluride", "aspen-highlands", "buttermilk", "snowmass", "beaver-creek", "park-city"}
    # New England has no SNOTEL gauges at all, so its resorts are never scored.
    assert have == {i for i, r in BY_ID.items() if r["state"] != "CA" and r["region"] != "northeast"} - no_stations_yet
    assert set(S.REGION_BY_RESORT) == set(BY_ID) and set(S.REGION_BY_RESORT.values()) <= set(S.REGION_NAMES)


def test_the_per_resort_setting_trims_the_list_and_zero_turns_it_off():
    three, one = S.station_points(3), S.station_points(1)
    assert S.station_points(0) == [] and 0 < len(one) < len(three)
    assert {s["id"] for s in one} <= {s["id"] for s in three}
    assert len({s["id"] for s in three}) == len(three) == len({s["triplet"] for s in three})        # a shared station is one point
    assert {s["resort"] for s in three} <= set(BY_ID)


def test_station_points_look_like_forecast_points_but_are_not_locations():
    pts = S.station_points(3)
    assert all(p["id"].startswith("st-") and p["kind"] == "station" and p["id"] not in LOC_BY_ID for p in pts)
    assert all({"lat", "lon", "elev_m"} <= set(p) for p in pts)
    assert S.point_id("415:CO:SNTL") == "st-415-co"


def test_a_stored_station_point_never_reaches_the_dataset():
    pt = S.station_points(1)[0]
    start = date(2026, 11, 16)
    runs = {m["id"]: {**all_points(start, {date(2026, 11, 20): 1.0}), pt["id"]: payload(start, {date(2026, 11, 20): 5.0})} for m in MODELS[:2]}
    ds = assemble(runs, {}, full=False)
    assert pt["id"] not in ds.locs and set(ds.locs) == {loc["id"] for loc in LOCS}


def test_the_service_fetches_station_points_beside_the_locations(tmp_path):
    pts = S.station_points(1)
    svc = Service(Archive(tmp_path / "a.db"), offline=True, poll=False, extra_locs=pts)
    ids = [r["id"] for r in svc.ingestor.locs]
    assert ids[:len(LOCS)] == [loc["id"] for loc in LOCS] and ids[len(LOCS):] == [p["id"] for p in pts]
    assert [r["id"] for r in Service(Archive(tmp_path / "b.db"), offline=True, poll=False).ingestor.locs] == [loc["id"] for loc in LOCS]
