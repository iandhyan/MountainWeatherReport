"""Aspen Snowmass lift status. Each mountain's lift-status page loads
`/AspenSnowmass/LiftStatus/Feed?mountain=<key>` from its own host (found in the page's public script: the `data-feed-key` of the
page's `liftStatusReport` element is the `mountain` parameter). The answer is `{"lastUpdated", "liftStatuses": [{"status", "liftName",
"type", "area", "hoursOfOperation", ...}]}`: LIFTS ONLY. Aspen publishes no per-run status, so the resorts that use this adapter set
`"lifts_only": true` and the page says so.

Settings: "feed": {"kind": "aspen_lifts", "mountain": "AspenMountain"}   (AspenMountain, AspenHighlands, Buttermilk, Snowmass)

The posted hours are each lift's regular schedule, not news, so no note is made from them (every closed lift would get a "!").
A missing or empty `liftStatuses` raises, so the last good document is kept.
"""
from __future__ import annotations

URL = "https://www.aspensnowmass.com/AspenSnowmass/LiftStatus/Feed"
KEYS = ("AspenMountain", "AspenHighlands", "Buttermilk", "Snowmass")


def items_of(doc: dict) -> list[dict]:
    from .. import terrain
    rows = doc.get("liftStatuses") if isinstance(doc, dict) else None
    if not isinstance(rows, list) or not rows:
        raise ValueError("no liftStatuses in the feed")
    items, seen = [], set()
    for row in rows:
        name = str(row.get("liftName") or "").strip()
        if not name or name in seen:
            continue
        seen.add(name)
        raw = row.get("status")
        status = terrain.status_of(raw)
        items.append({"kind": "lift", "name": name, "status": status, "raw": raw, "difficulty": None, "groomed": None, "note": ""})
    return items


def adapter(feed: dict):
    key = str(feed["mountain"])
    if key not in KEYS:
        raise ValueError(f"unknown Aspen Snowmass mountain {key!r}")

    def fetch(client) -> list[dict]:
        return items_of(client.get_json(URL, {"mountain": key}, "meta", f"terrain aspen {key}"))
    return fetch
