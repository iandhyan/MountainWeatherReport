"""Snowbasin: the mountain-report page (https://www.snowbasin.com/the-mountain/mountain-report/) is rendered on the server, with one
lift table (`mc-lifts__table`) and several trail tables (`mc-trails__table`) whose cells carry an icon class (`mc__icon-open`,
`mc__icon-closed`, a difficulty icon) and the same words as hidden text ("Trail Open"). There is no JSON endpoint behind it, so this
adapter reads the page and takes those tables. It raises when no lift table or no trail row is found (a changed page), so the last
good document is kept.

Settings: "feed": {"kind": "snowbasin_status", "url": "https://www.snowbasin.com/the-mountain/mountain-report/"}
"""
from __future__ import annotations

import re
from html.parser import HTMLParser

_DIFFICULTY = {"easy": "green", "moderate": "blue", "difficult": "black", "most-difficult": "dbl", "terrain-park": "park"}
_NOT_RUNS = re.compile(r"\bgates?\b", re.I)          # backcountry access gates ("Easter Bowl Gate") are listed with the trails


class _Tables(HTMLParser):
    """Every <table> of class mc-lifts__table / mc-trails__table as rows of cells: {"text", "icons"}."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.tables, self._cur, self._row, self._cell = [], None, None, None

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        cls = a.get("class") or ""
        if tag == "table":
            kind = "lift" if "mc-lifts__table" in cls else "trail" if "mc-trails__table" in cls else None
            self._cur = {"kind": kind, "rows": []} if kind else None
            if self._cur:
                self.tables.append(self._cur)
        elif self._cur is not None and tag == "tr":
            self._row = []
            self._cur["rows"].append(self._row)
        elif self._row is not None and tag in ("td", "th"):
            self._cell = {"text": "", "icons": []}
            self._row.append(self._cell)
        elif self._cell is not None and tag == "span":
            self._cell["icons"] += [c[len("mc__icon-"):] for c in cls.split() if c.startswith("mc__icon-")]

    def handle_endtag(self, tag):
        if tag in ("td", "th"):
            self._cell = None
        elif tag == "tr":
            self._row = None
        elif tag == "table":
            self._cur = None

    def handle_data(self, data):
        if self._cell is not None:
            self._cell["text"] += " " + data


def _text(cell) -> str:
    return re.sub(r"\s+", " ", cell["text"].replace("\xa0", " ")).strip()


def _state(cell) -> str | None:
    """"open" / "closed" (or another icon word such as "hold") from a status cell's icon."""
    for icon in cell["icons"]:
        if icon in ("open", "closed", "hold", "scheduled", "expected"):
            return icon
    return None


def items_of(page: str) -> list[dict]:
    from .. import terrain
    p = _Tables()
    p.feed(page)
    items, seen = [], {}
    for table in p.tables:
        for row in table["rows"]:
            # trail rows hold a name+difficulty cell, a status cell, then (a second name/status pair or an extra cell)
            pairs = [(row[i], row[i + 1]) for i in range(0, len(row) - 1, 2)] if table["kind"] == "trail" else [(row[0], row[2])] if len(row) >= 3 else []
            for name_cell, status_cell in pairs:
                name, raw = _text(name_cell), _state(status_cell)
                if not name or raw is None or name in ("Trail Name", "Lift Name"):
                    continue                                                # a header row, an empty half-row, or a cell with no status icon
                if table["kind"] == "trail" and _NOT_RUNS.search(name):
                    continue
                diff = next((_DIFFICULTY[i] for i in name_cell["icons"] if i in _DIFFICULTY), None)
                item = {"kind": table["kind"], "name": name, "status": terrain.status_of(raw), "raw": raw,
                        "difficulty": diff, "groomed": (any("groomed" in c["icons"] for c in row) if table["kind"] == "trail" else None)}
                old = seen.get((item["kind"], name))
                if old is not None:
                    if terrain._rank(item["status"]) < terrain._rank(old["status"]):
                        old.update(item)
                    continue
                seen[(item["kind"], name)] = item
                items.append(item)
    if not any(i["kind"] == "lift" for i in items) or not any(i["kind"] == "trail" for i in items):
        raise ValueError("no lift or no trail rows found in the page")
    return items


def adapter(feed: dict):
    url = str(feed["url"])

    def fetch(client) -> list[dict]:
        return items_of(client.get_text(url, None, "meta", "terrain snowbasin"))
    return fetch
