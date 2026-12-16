"""Snow reports the resorts publish themselves: new snow in the last 24 h / 48 h / 7 days, base depth, season total.

These are the resort's own numbers (measured by its snow safety or grooming crews, updated once or twice a day), not ours and not a
forecast. They come out of the same feed request the Terrain poll already makes (Mtn Powder's `SnowReport`), so they cost no extra
request. An adapter hands `poll()` one row `{"kind": "snow_report", "report": parse(...)}` beside its trails and lifts.

  kv `snow/<id>`        {"v": 1, "fetched": ts, "report": {...}}  the newest report, rewritten only when it changes
  kv `snow/<id>/days`   {"v": 1, "days": {YYYY-MM-DD: {...}}}      the last report of each resort day, kept (a season is about 15 KB)

The history is kept on purpose: a resort's feed only ever says "now", so a day not recorded cannot be rebuilt.
Nothing here fetches (rule 6): the website reads what the data job stored.
"""
from __future__ import annotations

import time
from datetime import datetime

KV_PREFIX = "snow/"
KEEP_DAYS = 400
AREAS = (("base", "BaseArea"), ("mid", "MidMountainArea"), ("summit", "SummitArea"))
_FIELDS = (("base_in", "BaseIn"), ("new24_in", "Last24HoursIn"), ("new48_in", "Last48HoursIn"), ("new7d_in", "Last7DaysIn"))


def num(v) -> float | None:
    """A feed number ("6", "0.5", 6) or its way of saying "none" ("--", "", null, "N/A") -> float or None."""
    try:
        x = float(str(v).strip())
    except (TypeError, ValueError):
        return None
    return x if x == x and 0 <= x < 1000 else None            # NaN and nonsense out; a real zero stays


def _stamp(v) -> float | None:
    """'2026-12-15T12:27:49-0700' -> unix seconds."""
    try:
        return datetime.strptime(str(v), "%Y-%m-%dT%H:%M:%S%z").timestamp()
    except ValueError:
        return None


def _flag(v) -> bool | None:
    s = str(v).strip().lower()
    return True if s == "true" else False if s == "false" else None


def _area(node) -> dict:
    out = {k: num((node or {}).get(src)) for k, src in _FIELDS}
    return {k: v for k, v in out.items() if v is not None}


def parse(sr) -> dict | None:
    """One resort's SnowReport (Mtn Powder shape) -> the document we keep, or None when it holds no numbers (a resort that has
    stopped reporting must not show an empty box). Areas the resort leaves at "--" are left out."""
    if not isinstance(sr, dict):
        return None
    areas = {name: a for name, src in AREAS if (a := _area(sr.get(src)))}
    whole = _area(sr.get("AllMountain"))
    season = num(sr.get("SeasonTotalIn"))
    if not areas and not whole and season is None:
        return None
    head = str(sr.get("PreferredBaseReporting") or "").strip().lower()
    cond = str(sr.get("BaseConditions") or "").strip()
    making = sr.get("TotalTrailsMakingSnow")
    doc = {"reported": _stamp(sr.get("LastUpdate")), "season_in": season, "headline": head if head in areas else (next(iter(areas), None)),
           "areas": areas, "all": {k: v for k, v in whole.items() if k != "base_in"},
           "conditions": cond if cond not in ("", "--") else None, "snowmaking": _flag(sr.get("SnowMakingActive")),
           "making_trails": int(making) if isinstance(making, (int, float)) and making > 0 else None}
    return doc


def key(rid: str) -> str:
    return KV_PREFIX + rid


def days_key(rid: str) -> str:
    return KV_PREFIX + rid + "/days"


def _day_row(report: dict) -> dict:
    """What one day keeps: the whole-mountain new snow, and the headline area's base depth."""
    head = report["areas"].get(report.get("headline") or "", {})
    row = {"base_in": head.get("base_in"), "season_in": report.get("season_in"), **report.get("all", {})}
    for k in ("new24_in", "new48_in", "new7d_in"):
        if k not in row and k in head:
            row[k] = head[k]
    row["reported"] = report.get("reported")
    return {k: v for k, v in row.items() if v is not None}


def store(archive, rid: str, report: dict, day: str, now: float | None = None) -> str:
    """Keep the newest report (only when it differs from the stored one) and the day's last report. 'stored' or 'have'.
    `day` is the resort's own calendar day (terrain.day_of)."""
    now = time.time() if now is None else now
    old = archive.kv_get(key(rid))
    if old and old.get("report") == report:
        return "have"
    archive.kv_set(key(rid), {"v": 1, "fetched": now, "report": report})
    doc = archive.kv_get(days_key(rid)) or {"v": 1, "days": {}}
    days = dict(doc.get("days") or {})
    days[day] = _day_row(report)
    for d in sorted(days)[:-KEEP_DAYS]:
        del days[d]
    archive.kv_set(days_key(rid), {"v": 1, "days": days})
    return "stored"


def _read(archive, k: str):
    return (getattr(archive, "kv_get_read", None) or archive.kv_get)(k)


def view(archive, rid: str, days: int = 60) -> dict:
    """What `/api/snowreport/<id>` serves: the newest report (None when this resort publishes none) and the recent days. Two small
    reads (about 1 KB and a few KB), reused for a minute on the web tier."""
    doc = _read(archive, key(rid))
    if not doc or not doc.get("report"):
        return {"report": None, "fetched": None, "days": []}
    hist = (_read(archive, days_key(rid)) or {}).get("days") or {}
    rows = [{"day": d, **hist[d]} for d in sorted(hist)[-days:]]
    return {"report": doc["report"], "fetched": doc.get("fetched"), "days": rows}
