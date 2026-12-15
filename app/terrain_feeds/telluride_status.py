"""Telluride: the snow-report page (https://tellurideskiresort.com/snow-report/) is rendered on the server. A lift table
(`#tsr-report-app-lift-table`: status icon, name, area, hours) and, grouped by lift, one `<p class="tsr-report-app-trail-list-trail">`
per run with `data-level`, `data-closed`, `data-hold` and `data-groomed`. There is no JSON endpoint behind it, so this adapter reads the page.
It raises when no lift or no run is found (a changed page), so the last good document is kept.

Settings: "feed": {"kind": "telluride_status", "url": "https://tellurideskiresort.com/snow-report/"}
"""
from __future__ import annotations

import re
from html.parser import HTMLParser

_LEVEL = {"novice": "green", "advanced_novice": "green", "intermediate": "blue", "advanced_intermediate": "blue", "expert": "black", "extreme": "dbl"}
# Telluride lists a long run in sections ("Misty Maiden – Upper", "Boomerang – Lower"); the map has the run as one line, so the sections
# become one item that takes the most open section's status (the dedupe below), like Mtn Powder resorts' "(U)" / "(L)" marks.
_SECTION = re.compile(r"\s+[–—�-]\s+(?:upper|middle|lower)\b.*$", re.I)       # the page writes the dash as U+2013 or, mangled, U+FFFD
_ICON = re.compile(r"tsr-report-app-icon-(open|closed|hold)\b")


class _Report(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.lifts, self.trails = [], []
        self._in_lift_table = self._row = self._trail = None

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        cls = a.get("class") or ""
        if tag == "table":
            self._in_lift_table = a.get("id") == "tsr-report-app-lift-table"
        elif tag == "tr" and self._in_lift_table:
            self._row = {"status": None, "cells": []}
            self.lifts.append(self._row)
        elif tag == "td" and self._row is not None:
            self._row["cells"].append("")
        elif tag == "p" and "tsr-report-app-trail-list-trail" in cls.split():
            self._trail = {"level": a.get("data-level"), "closed": a.get("data-closed") == "1", "hold": a.get("data-hold") == "1",
                           "groomed": a.get("data-groomed") == "1", "texts": [], "hike": False}
            self.trails.append(self._trail)
        elif tag == "span":
            m = _ICON.search(cls)
            if m and self._row is not None and self._row["status"] is None:
                self._row["status"] = m.group(1)
            if "tsr-report-app-icon-hike" in cls and self._trail is not None:
                self._trail["hike"] = True
            if self._trail is not None and not cls:         # the name is the one plain <span> (the level and icons carry classes)
                self._trail["texts"].append("")

    def handle_endtag(self, tag):
        if tag == "table":
            self._in_lift_table = False
        elif tag == "tr":
            self._row = None
        elif tag == "p":
            self._trail = None

    def handle_data(self, data):
        if self._row is not None and self._row["cells"]:
            self._row["cells"][-1] += data
        elif self._trail is not None and self._trail["texts"]:
            self._trail["texts"][-1] += data


def items_of(page: str) -> list[dict]:
    from .. import terrain
    p = _Report()
    p.feed(page)
    items, seen = [], {}
    for row in p.lifts:
        cells = [re.sub(r"\s+", " ", c).strip() for c in row["cells"]]
        if row["status"] and len(cells) >= 2 and cells[1]:
            items.append({"kind": "lift", "name": cells[1], "status": terrain.status_of(row["status"]), "raw": row["status"],
                          "difficulty": None, "groomed": None, "note": ""})
    for t in p.trails:
        name = re.sub(r"\s+", " ", next((x for x in t["texts"] if x.strip()), "")).strip()
        name = _SECTION.sub("", name).strip()
        if not name:
            continue
        raw = "closed" if t["closed"] else "hold" if t["hold"] else "open"
        item = {"kind": "trail", "name": name, "status": terrain.status_of(raw), "raw": raw, "difficulty": _LEVEL.get(t["level"]),
                "groomed": t["groomed"], "note": "Hike-to terrain" if t["hike"] and raw == "open" else ""}
        old = seen.get(name)                                 # a run is listed under each lift that serves it
        if old is not None:
            if terrain._rank(item["status"]) < terrain._rank(old["status"]):
                old.update(item)
            continue
        seen[name] = item
        items.append(item)
    if not any(i["kind"] == "lift" for i in items) or not any(i["kind"] == "trail" for i in items):
        raise ValueError("no lift or no run found in the page")
    return items


def adapter(feed: dict):
    url = str(feed["url"])

    def fetch(client) -> list[dict]:
        return items_of(client.get_text(url, None, "meta", "terrain telluride"))
    return fetch
