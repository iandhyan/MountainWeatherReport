"""Killington and Pico: the lifts-and-trails page (https://www.killington.com/lifts-and-trails-status) is rendered on the server,
one element per lift and per trail carrying its status as an attribute (`data-lift-status`, `data-trail-status`, `data-type`,
`data-difficulty`) with the name in a `lift-name` / `trail-name` element inside it. There is no JSON endpoint behind it, so this
adapter reads the page. Lifts are listed twice (all lifts, then by area) and are folded by name. It raises when no lift or no trail
row is found (a changed page), so the last good document is kept.

Settings: "feed": {"kind": "dor_html", "url": "https://www.killington.com/lifts-and-trails-status"}
"""
from __future__ import annotations

import re
from html.parser import HTMLParser

_DIFFICULTY = {"green": "green", "blue": "blue", "black": "black", "double_black": "dbl"}
_TRAIL_TYPES = {"alpine_trail", "terrain_park_trail"}            # not uphill routes, cross-country or bike trails
_FIELDS = {"lift-name": "name", "trail-name": "name", "item-notes": "note"}


class _Rows(HTMLParser):
    """Every element with a lift or trail status attribute -> {"kind", "attrs", "name", "note"}."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.rows: list[dict] = []
        self._field, self._tag, self._depth, self._svg = None, None, 0, 0

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        kind = "lift" if "data-lift-status" in a else "trail" if "data-trail-status" in a else None
        if kind:
            self.rows.append({"kind": kind, "attrs": a, "name": "", "note": ""})
            self._field = None
            return
        if tag == "svg":                                             # the lift-type icon sits inside the name element
            self._svg += 1
        if self._field:
            self._depth += tag == self._tag
            return
        classes = (a.get("class") or "").split()
        field = next((f for c, f in _FIELDS.items() if c in classes), None)
        if field and self.rows and "dor-bar-notes" not in classes:    # the bar's own note belongs to no row
            self._field, self._tag, self._depth = field, tag, 1

    def handle_endtag(self, tag):
        if tag == "svg" and self._svg:
            self._svg -= 1
        if self._field and tag == self._tag:
            self._depth -= 1
            if not self._depth:
                self._field = None

    def handle_data(self, data):
        if self._field and not self._svg:
            self.rows[-1][self._field] += data


def items_of(page: str) -> list[dict]:
    from .. import terrain
    p = _Rows()
    p.feed(page)
    items, seen = [], {}
    for row in p.rows:
        a, kind = row["attrs"], row["kind"]
        name = re.sub(r"\s+", " ", row["name"]).strip()
        type_ = a.get("data-type")
        if not name or (kind == "trail" and type_ and type_ not in _TRAIL_TYPES):
            continue
        raw = a.get(f"data-{kind}-status")
        diff = None
        if kind == "trail":
            diff = "park" if type_ == "terrain_park_trail" else _DIFFICULTY.get(a.get("data-difficulty") or "")
        item = {"kind": kind, "name": name, "status": terrain.status_of(raw), "raw": raw, "difficulty": diff,
                "groomed": "trail-feature::groomed" in (a.get("data-filter-values") or "") if kind == "trail" else None,
                "note": terrain.operational(terrain.clean_note(row["note"]))}
        old = seen.get((kind, name))
        if old is not None:                     # listed twice: show the more open entry
            if terrain._rank(item["status"]) < terrain._rank(old["status"]):
                old.update(item)
            continue
        seen[(kind, name)] = item
        items.append(item)
    if not any(i["kind"] == "lift" for i in items) or not any(i["kind"] == "trail" for i in items):
        raise ValueError("no lift or no trail rows found in the page")
    return items


def adapter(feed: dict):
    url = str(feed["url"])

    def fetch(client) -> list[dict]:
        return items_of(client.get_text(url, None, "meta", "terrain dor page"))
    return fetch
