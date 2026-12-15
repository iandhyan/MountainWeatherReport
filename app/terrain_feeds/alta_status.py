"""Alta: the lift-and-terrain status page (https://www.alta.com/lift-terrain-status) embeds its data in the HTML as
`window.Alta = {...}`; the page's own script reads `window.Alta.liftStatus.lifts` (each lift lists the runs it serves). There is no
separate JSON endpoint, so this adapter reads the page once and parses that object. It raises on a changed shape so the last good
document is kept.

Settings: "feed": {"kind": "alta_status", "url": "https://www.alta.com/lift-terrain-status"}
"""
from __future__ import annotations

import json
import re

_MARK = "window.Alta = "
_NOT_RUNS = re.compile(r"nordic|summer road", re.I)      # the list also holds a cross-country track and a summer road: no alpine status


def parse(page: str) -> dict:
    """The liftStatus object out of the page's HTML."""
    i = page.find(_MARK)
    if i < 0:
        raise ValueError("no window.Alta in the page")
    data, _ = json.JSONDecoder().raw_decode(page[i + len(_MARK):])
    status = data["liftStatus"]
    if not isinstance(status.get("lifts"), list):
        raise ValueError("liftStatus.lifts is not a list")
    return status


def _difficulty(raw):
    """Alta already says green / blue / black (its own symbols); anything else goes through the shared wording table."""
    from .. import terrain
    word = str(raw or "").strip().lower()
    return word if word in ("green", "blue", "black", "dbl") else terrain.diff_of(word)


def items_of(status: dict) -> list[dict]:
    from .. import terrain
    items, runs = [], {}
    for lift in status["lifts"]:
        raw = "open" if lift["open"] else "closed"
        items.append({"kind": "lift", "name": lift["name"], "status": terrain.status_of(raw), "raw": raw,
                      "difficulty": None, "groomed": None,
                      "note": terrain.operational(terrain.clean_note(lift.get("notes")))})
        for run in lift.get("runs", []):
            if _NOT_RUNS.search(run["name"]):
                continue
            # a run served by two lifts is listed under both: it is open if either entry is
            old = runs.get(run["name"])
            if old is not None and old["status"] == "open":
                continue
            raw = "open" if run["open"] else "closed"
            runs[run["name"]] = {"kind": "trail", "name": run["name"], "status": terrain.status_of(raw), "raw": raw,
                                 "difficulty": _difficulty(run.get("difficulty")), "groomed": bool(run.get("groomed")),
                                 "note": terrain.operational(terrain.clean_note(run.get("notes")))}
    return items + list(runs.values())


def adapter(feed: dict):
    url = str(feed["url"])

    def fetch(client) -> list[dict]:
        return items_of(parse(client.get_text(url, None, "meta", "terrain alta")))
    return fetch
