"""ReportPal-format status feeds. Brighton's conditions page loads `/api/reportpal?resortName=br&useReportPal=true` from its own host
(found in the page's public scripts); the answer lists the resort's areas, each with its lifts, its trails and its terrain parks.

Settings: "feed": {"kind": "reportpal", "url": "https://www.brightonresort.com/api/reportpal",
                    "params": {"resortName": "br", "useReportPal": "true"}}

The shape is read defensively: a missing `facilities.areas.area` raises, so the last good document is kept.

The same answer carries the resort's own snow report (`currentConditions`), returned as one extra `snow_report` row for
`app/snowreport.py`. A report with no numbers gives no row.
"""
from __future__ import annotations

from datetime import datetime

_DIFFICULTY = {"green": "green", "blue": "blue", "black": "black", "double black": "dbl"}


def _rows(node, key):
    """`{"lift": [...]}` or None -> the list. The feed writes null where an area has none."""
    return ((node or {}).get(key) or []) if isinstance(node, dict) or node is None else []


_NEW_SNOW = (("new24_in", "snow24Hours"), ("new48_in", "snow48Hours"), ("new7d_in", "snow7Days"))


def report_of(doc: dict) -> dict | None:
    """`currentConditions` -> the snow report document (the shape of `snowreport.parse`), or None. The feed gives one set of
    numbers for the whole mountain; a base depth of 0 is how it says "not measured", so it is left out."""
    from .. import snowreport
    try:
        loc = doc["currentConditions"]["resortLocations"]["location"][0]
    except (KeyError, IndexError, TypeError):
        return None
    inches = lambda k: snowreport.num((loc.get(k) or {}).get("inches"))          # noqa: E731
    whole = {k: v for k, src in _NEW_SNOW if (v := inches(src)) is not None}
    if base := inches("base"):
        whole["base_in"] = base
    season = inches("snowSeasonTotal")
    if not whole and season is None:
        return None
    reported = None
    for stamp in (doc.get("commentsUpdated"), doc.get("trailsUpdated")):     # when the resort last wrote, not when the answer was built
        try:
            reported = datetime.strptime(str(stamp), "%Y-%m-%dT%H:%M:%S%z").timestamp()
            break
        except ValueError:
            continue
    cond = str(loc.get("primarySurface") or "").strip()
    return {"reported": reported, "season_in": season, "headline": None, "areas": {}, "all": whole,
            "conditions": cond or None, "snowmaking": None, "making_trails": None}


def items_of(doc: dict) -> list[dict]:
    from .. import terrain
    try:
        areas = doc["facilities"]["areas"]["area"]
    except (KeyError, TypeError) as e:
        raise ValueError("no facilities.areas.area in the feed") from e
    if not isinstance(areas, list):
        raise ValueError("facilities.areas.area is not a list")
    items, seen = [], {}

    def add(kind, row, difficulty, groomed):
        raw = row.get("status")
        item = {"kind": kind, "name": row["name"], "status": terrain.status_of(raw), "raw": raw, "difficulty": difficulty,
                "groomed": groomed, "note": terrain.operational(terrain.clean_note(row.get("comment")))}
        old = seen.get((kind, item["name"]))
        if old is not None:                     # listed under two areas: show the more open entry
            if terrain._rank(item["status"]) < terrain._rank(old["status"]):
                old.update(item)
            return
        seen[(kind, item["name"])] = item
        items.append(item)

    for area in areas:
        for lift in _rows(area.get("lifts"), "lift"):
            add("lift", lift, None, None)
        for trail in _rows(area.get("trails"), "trail"):
            if trail.get("uphill"):
                continue                        # uphill routes are not lift-served runs
            word = str(trail.get("difficulty") or "").strip().lower()
            add("trail", trail, _DIFFICULTY.get(word) or terrain.diff_of(word), bool(trail.get("groomed")))
        free = area.get("freestyleTerrain") or {}
        for key, sub in (("parks", "park"), ("pipes", "pipe")):
            for park in _rows(free.get(key), sub):
                add("trail", park, "park", False)
    if report := report_of(doc):
        items.append({"kind": "snow_report", "report": report})
    return items


def adapter(feed: dict):
    url, params = str(feed["url"]), dict(feed.get("params") or {})

    def fetch(client) -> list[dict]:
        return items_of(client.get_json(url, params, "meta", f"terrain reportpal {params.get('resortName', '')}"))
    return fetch
