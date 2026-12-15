"""Build static trail/lift geometry for the Terrain page from OpenStreetMap.

One-time (re-run now and then) script, never run by the app or the data job:

    python scripts/build_terrain_geo.py                # every resort with a settings file
    python scripts/build_terrain_geo.py winter-park    # one resort
    python scripts/build_terrain_geo.py --cuts-only copper   # no download: cut the committed file's runs again

A run OSM draws as one line that the feed lists in sections (Copper's "Bouncer (U)" / "Bouncer (L)") is cut into pieces at the
vertices named in `cuts` of app/terrain_data/<id>_sections.json (`terrain.apply_cuts`); a rebuild redoes the cuts.

Writes static/data/terrain/<resort-id>.geojson with only what the page needs
(name, difficulty, grooming, lift type). Data (c) OpenStreetMap contributors,
ODbL: the page must credit it.
"""
from __future__ import annotations

import json
import sys
import time
from pathlib import Path

import requests

OVERPASS = "https://overpass-api.de/api/interpreter"
OUT = Path(__file__).resolve().parent.parent / "static" / "data" / "terrain"

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from app import terrain  # noqa: E402

# south, west, north, east: from each resort's settings file app/terrain_data/resorts/<id>.json
BBOXES = {rid: tuple(terrain.load_config(rid)["bbox"]) for rid in terrain.RESORT_IDS}

KEEP = {
    "name": "name",
    "piste:name": "name",
    "piste:difficulty": "difficulty",
    "piste:grooming": "grooming",
    "piste:type": "piste",
    "aerialway": "lift",
    "ref": "ref",
}


def query(bbox: tuple[float, float, float, float]) -> str:
    s, w, n, e = bbox
    box = f"({s},{w},{n},{e})"
    return (
        "[out:json][timeout:60];("
        # downhill only: cross-country loops have no status in the lift feeds and only cluttered the map
        f'way["piste:type"="downhill"]{box};'
        f'way["aerialway"]["aerialway"!~"^(station|pylon|zip_line)$"]{box};'
        ");out geom tags;"
    )


def fetch(bbox, contact: str = "snow-outlook terrain script", tries: int = 4) -> dict:
    """POST the query; the public Overpass servers often answer 502/504 when busy."""
    for attempt in range(tries):
        r = requests.post(
            OVERPASS,
            data={"data": query(bbox)},
            headers={"User-Agent": contact},
            timeout=90,
        )
        if r.status_code in (429, 502, 503, 504) and attempt < tries - 1:
            time.sleep(15 * (attempt + 1))
            continue
        r.raise_for_status()
        return r.json()
    raise RuntimeError("unreachable")


def to_geojson(osm: dict) -> dict:
    """Overpass `out geom` JSON -> a compact GeoJSON FeatureCollection."""
    feats = []
    for el in osm.get("elements", []):
        if el.get("type") != "way" or not el.get("geometry"):
            continue
        tags = el.get("tags", {})
        if "piste:type" in tags and tags["piste:type"] != "downhill" and "aerialway" not in tags:
            continue
        props = {}
        for k, v in KEEP.items():
            if k in tags and v not in props:
                props[v] = tags[k]
        coords = [[round(p["lon"], 5), round(p["lat"], 5)] for p in el["geometry"]]
        if len(coords) < 2:
            continue
        props["kind"] = "lift" if "lift" in props else "trail"
        props["id"] = el["id"]
        closed = coords[0] == coords[-1] and len(coords) >= 4 and tags.get("area") == "yes"
        geom = {"type": "Polygon", "coordinates": [coords]} if closed else {
            "type": "LineString", "coordinates": coords}
        feats.append({"type": "Feature", "properties": props, "geometry": geom})
    return {"type": "FeatureCollection", "features": feats}


def report(rid: str, gj: dict) -> None:
    f = gj["features"]
    trails = [x for x in f if x["properties"]["kind"] == "trail"]
    lifts = [x for x in f if x["properties"]["kind"] == "lift"]
    nm = lambda xs: sum(1 for x in xs if x["properties"].get("name"))
    print(f"{rid}: {len(trails)} trail ways ({nm(trails)} named), "
          f"{len(lifts)} lift ways ({nm(lifts)} named)")


def main(argv: list[str]) -> int:
    cuts_only = "--cuts-only" in argv
    argv = [a for a in argv if a != "--cuts-only"]
    ids = argv or list(BBOXES)
    OUT.mkdir(parents=True, exist_ok=True)
    for i, rid in enumerate(ids):
        if rid not in BBOXES:
            print(f"unknown resort {rid!r}; known: {', '.join(BBOXES)}")
            return 2
        if cuts_only:
            gj = json.loads((OUT / f"{rid}.geojson").read_text(encoding="utf-8"))
        else:
            if i:
                time.sleep(5)  # be polite to the public Overpass instance
            gj = to_geojson(fetch(BBOXES[rid]))
        gj = terrain.apply_cuts(gj, terrain.load_cuts(rid))
        (OUT / f"{rid}.geojson").write_text(
            json.dumps(gj, separators=(",", ":")), encoding="utf-8")
        report(rid, gj)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
