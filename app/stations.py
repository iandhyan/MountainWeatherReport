"""SNOTEL stations that get their own forecast point, so a model can be scored against the gauge it is forecasting for.

The list is committed (stations_data.json, written by scripts/pick_stations.py): the nearest active SNTL stations that report
precipitation, a few per resort. A station near several resorts appears once. Each one is requested from the forecast API at the
station's own latitude, longitude and elevation, stored like any other point (id "st-<number>-<state>"), and kept out of LOCS so
the maps and outlook never see it.
"""
from __future__ import annotations

import json
from pathlib import Path

DATA = Path(__file__).with_name("stations_data.json")

# Where each resort sits, as a coarse storm-track proxy: a storm that favours one region and misses another shows up as
# a difference between the regions' scores.
REGION_BY_RESORT = {
    "winter-park": "co-north", "eldora": "co-north", "steamboat": "co-north",
    "copper": "co-central", "arapahoe-basin": "co-central", "loveland": "co-central", "vail": "co-central",
    "breckenridge": "co-central", "keystone": "co-central", "beaver-creek": "co-central", "aspen": "co-central", "aspen-highlands": "co-central", "buttermilk": "co-central", "snowmass": "co-central",
    "crested-butte": "co-south", "telluride": "co-south",
    "jackson-hole": "wy", "alta": "ut", "deer-valley": "ut", "park-city": "ut", "brighton": "ut", "snowbird": "ut", "solitude": "ut", "snowbasin": "ut", "big-sky": "mt",
    "palisades-tahoe": "ca", "northstar": "ca", "heavenly": "ca", "kirkwood": "ca", "mammoth": "ca", "big-bear": "ca",
    # New England has no SNOTEL gauges, so these regions never have a station to score
    **dict.fromkeys(["killington", "pico", "stratton", "sugarbush", "stowe", "okemo", "mount-snow", "jay-peak", "mad-river-glen", "smugglers-notch",
                     "bolton-valley", "burke", "bromley", "magic"], "vt"),
    **dict.fromkeys(["loon", "cannon", "bretton-woods", "waterville-valley", "wildcat", "attitash", "mount-sunapee", "cranmore", "gunstock", "ragged"], "nh"),
    **dict.fromkeys(["sunday-river", "sugarloaf", "saddleback", "pleasant-mountain"], "me"),
}
REGION_NAMES = {"co-north": "Colorado north", "co-central": "Colorado central", "co-south": "Colorado south",
                "ut": "Utah", "wy": "Wyoming", "mt": "Montana", "ca": "California",
                "vt": "Vermont", "nh": "New Hampshire", "me": "Maine"}


def point_id(triplet: str) -> str:
    num, state, _ = triplet.split(":")
    return f"st-{num}-{state.lower()}"


def _load() -> list[dict]:
    return json.loads(DATA.read_text(encoding="utf-8"))


def station_points(per_resort: int = 3, rows: list[dict] | None = None) -> list[dict]:
    """One forecast point per distinct station among each resort's `per_resort` nearest. 0 -> none (model performance off).
    A station shared by several resorts belongs to the nearest."""
    if per_resort <= 0:
        return []
    best: dict[str, dict] = {}
    for r in sorted(_load() if rows is None else rows, key=lambda r: (r["km"], r["rank"])):
        if r["rank"] > per_resort or r["triplet"] in best:
            continue
        best[r["triplet"]] = {"id": point_id(r["triplet"]), "triplet": r["triplet"], "name": r["name"], "lat": r["lat"], "lon": r["lon"],
                              "elev_m": r["elev_m"], "resort": r["resort"], "region": REGION_BY_RESORT.get(r["resort"], ""),
                              "kind": "station"}
    return sorted(best.values(), key=lambda s: s["id"])
