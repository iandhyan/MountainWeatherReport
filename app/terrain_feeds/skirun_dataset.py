"""Vail Resorts' mountains (Vail, Beaver Creek, Breckenridge, Keystone, Crested Butte, Park City; in New England Stowe, Okemo,
Mount Snow, Wildcat, Attitash), read from the
community dataset "Ski Run Scraper" (github.com/jacobschulman/ski-run-scraper, MIT, published on purpose as a public JSON API:
https://jacobschulman.github.io/ski-run-scraper/data/index.html). Vail Resorts' own sites refuse automated reads, and this adapter
never touches them: it reads the dataset's files from raw.githubusercontent.com only.

Settings: "feed": {"kind": "skirun_dataset", "resort": "keystone"}   (the dataset's resort key: vail, beavercreek, breckenridge,
                                                                       keystone, crestedbutte, parkcity, stowe, okemo, mountsnow, wildcat, attitash)

What it reads, per resort:
  <resort>/terrain/index.json          the day files there are, newest first          (about 4 KB)
  <resort>/terrain/<YYYY-MM-DD>.json   runs (IsOpen, IsGroomed, Difficulty) and lifts   (50-130 KB; one snapshot a day)
  <resort>/lifts/index.json            lift status, refreshed about every 15 minutes   (about 11 KB)
Runs are as fresh as the day's snapshot; lifts come from the 15-minute file.

Stale data is never shown as live: a terrain snapshot older than MAX_TERRAIN_AGE_H, or a lift file older than MAX_LIFT_AGE_H, raises,
so the last stored document is kept and the data job's summary names the resort. (The dataset has one maintainer and stops scraping
off-season: expect this to fire in summer, and if the repository goes away these resorts go quiet rather than wrong.)
"""
from __future__ import annotations

import time
from datetime import datetime

BASE = "https://raw.githubusercontent.com/jacobschulman/ski-run-scraper/main/data"
KEYS = ("vail", "beavercreek", "breckenridge", "keystone", "crestedbutte", "parkcity", "stowe", "okemo", "mountsnow", "wildcat", "attitash")
MAX_TERRAIN_AGE_H = 48
MAX_LIFT_AGE_H = 6

_DIFFICULTY = {"green": "green", "blue": "blue", "black": "black", "doubleblack": "dbl", "extreme": "dbl", "terrainpark": "park"}


def _age_h(stamp, now: float) -> float | None:
    """Hours since an ISO time stamp (with a Z or an offset); None when it cannot be read."""
    try:
        return (now - datetime.fromisoformat(str(stamp).replace("Z", "+00:00")).timestamp()) / 3600
    except (TypeError, ValueError):
        return None


def _lift_item(name, raw) -> dict:
    from .. import terrain
    return {"kind": "lift", "name": str(name).strip(), "status": terrain.status_of(raw), "raw": raw, "difficulty": None, "groomed": None, "note": ""}


def trail_items(doc: dict, now: float | None = None) -> list[dict]:
    """Runs from one day's terrain file. Backcountry gates (type "Unknown") and the summer-terrain area are dropped."""
    from .. import terrain
    now = time.time() if now is None else now
    if not isinstance(doc, dict) or not doc.get("IsSuccessful", True) or not isinstance(doc.get("GroomingAreas"), list):
        raise ValueError("no usable GroomingAreas in the terrain file")
    age = _age_h(doc.get("scrapedAt"), now)
    if age is None or age > MAX_TERRAIN_AGE_H:
        raise ValueError(f"terrain snapshot is stale or undated (scrapedAt {doc.get('scrapedAt')!r})")
    items = []
    for area in doc["GroomingAreas"]:
        if "summer" in str(area.get("Name", "")).lower():
            continue
        for t in area.get("Trails") or []:
            name = str(t.get("Name") or "").strip()
            if not name or str(t.get("TrailType") or "").lower() != "skiing":
                continue
            is_open = bool(t.get("IsOpen"))
            raw = "Open" if is_open else "Closed"
            diff = _DIFFICULTY.get(str(t.get("Difficulty") or "").lower()) or terrain.diff_of(t.get("Difficulty"))
            items.append({"kind": "trail", "name": name, "status": terrain.status_of(raw), "raw": raw, "difficulty": diff,
                          "groomed": bool(t.get("IsGroomed")) if is_open else False, "note": ""})
    if not items:
        raise ValueError("the terrain file lists no runs")
    return items


def lift_items(doc: dict, now: float | None = None) -> list[dict]:
    """Lifts from the 15-minute file (`lifts[]`: name, status), or from the terrain file's own `Lifts` (Name, Status)."""
    now = time.time() if now is None else now
    if not isinstance(doc, dict):
        raise ValueError("lift file is not an object")
    rows = doc.get("lifts") if "lifts" in doc else doc.get("Lifts")
    if not isinstance(rows, list) or not rows:
        raise ValueError("no lifts in the lift file")
    if "lifts" in doc:
        age = _age_h(doc.get("generated"), now)
        if age is None or age > MAX_LIFT_AGE_H:
            raise ValueError(f"lift status is stale or undated (generated {doc.get('generated')!r})")
    out, seen = [], set()
    for r in rows:
        name = str(r.get("name") or r.get("Name") or "").strip()
        if not name or name in seen:
            continue
        seen.add(name)
        out.append(_lift_item(name, r.get("status") or r.get("Status")))
    return out


def adapter(feed: dict):
    key = str(feed["resort"])
    if key not in KEYS:
        raise ValueError(f"unknown dataset resort {key!r}")

    def fetch(client) -> list[dict]:
        idx = client.get_json(f"{BASE}/{key}/terrain/index.json", None, "meta", f"terrain dataset {key} index")
        files = idx.get("files") if isinstance(idx, dict) else None
        if not isinstance(files, list) or not files:
            raise ValueError("the terrain index lists no days")
        day = str(files[0]).removesuffix(".json")
        terrain_doc = client.get_json(f"{BASE}/{key}/terrain/{day}.json", None, "meta", f"terrain dataset {key} {day}")
        trails = trail_items(terrain_doc)
        lifts = lift_items(client.get_json(f"{BASE}/{key}/lifts/index.json", None, "meta", f"terrain dataset {key} lifts"))
        return lifts + trails
    return fetch
