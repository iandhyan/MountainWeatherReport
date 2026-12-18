"""Build static trail/lift geometry for the Terrain page from OpenStreetMap.

One-time (re-run now and then) script, never run by the app or the data job:

    python scripts/build_terrain_geo.py                # every resort with a settings file
    python scripts/build_terrain_geo.py winter-park    # one resort
    python scripts/build_terrain_geo.py --cuts-only copper   # no download: cut the committed file's runs again
    python scripts/build_terrain_geo.py --no-prune copper    # keep lines the resort's feed knows nothing about (see below)

Each trail drawn uphill (its end higher than its start, by the elevation tiles) is stamped `top: end`.

After the cuts, lines that belong to a neighbouring area are dropped: a group of lines 500 m or more from every other line that none
of the resort's live status rows matched (`terrain.detached_ids`; Copper's box takes in Vail Pass's Serenity Bowl). It reads the
resort's feed once; if the feed is down nothing is dropped and the script says so.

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


def prune_detached(rid: str, gj: dict) -> dict:
    """`gj` without the lines the resort's own feed does not know and that touch nothing the feed does (`terrain.detached_ids`)."""
    import tempfile
    from app.archive import Archive
    from app.fetch import Client
    try:
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            items = terrain.clean_items(terrain.make_adapter(terrain.load_config(rid)["feed"])(Client(Archive(Path(tmp) / "prune.db"))))
    except Exception as e:                                   # noqa: BLE001: a feed that is down must not stop a rebuild
        print(f"{rid}: feed not read ({type(e).__name__}: {str(e)[:80]}); nothing pruned")
        return gj
    v = terrain.build_view(rid, items, gj, terrain.load_aliases(rid), terrain.load_sections(rid)["ways"])
    gone = terrain.detached_ids(gj["features"], {f["id"] for f in v["features"] if f["matched"] != "none"})
    if gone:
        names = sorted({f["properties"].get("name") or "(unnamed)" for f in gj["features"] if f["properties"]["id"] in gone})
        print(f"{rid}: dropped {len(gone)} detached lines no feed row matches: {', '.join(names)[:200]}")
    return {**gj, "features": [f for f in gj["features"] if f["properties"]["id"] not in gone]}


TOP_MIN_M = 5.0      # an end must be this much higher than the start before the line is said to be drawn uphill


def stamp_tops(rid: str, gj: dict) -> dict:
    """`gj` with `top: end` on every trail whose END is its higher end, read from the resort's own elevation tiles. OSM draws pistes
    downhill, so most carry nothing; the note rules (`terrain.stop_vertex`) need to know the few that are not. No tiles: unchanged."""
    from section_audit import elevation
    for f in gj["features"]:
        p, c = f["properties"], f["geometry"]["coordinates"]
        if p["kind"] != "trail" or f["geometry"]["type"] != "LineString":
            continue
        a, b = elevation(rid, *c[0]), elevation(rid, *c[-1])
        if a is None or b is None:
            continue
        p.pop("top", None)
        if b - a > TOP_MIN_M:
            p["top"] = "end"
    return gj


def main(argv: list[str]) -> int:
    cuts_only = "--cuts-only" in argv
    prune = "--no-prune" not in argv
    argv = [a for a in argv if a not in ("--cuts-only", "--no-prune")]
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
        if prune:
            gj = prune_detached(rid, gj)
        gj = stamp_tops(rid, gj)
        (OUT / f"{rid}.geojson").write_text(
            json.dumps(gj, separators=(",", ":")), encoding="utf-8")
        report(rid, gj)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
