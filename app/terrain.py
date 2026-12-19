"""Terrain status: which trails and lifts are open, joined to map geometry.

Resorts publish open/closed as a list of names; their PDF maps carry no state. We join the two:

  status items (name + open/closed, from the resort's own feed)   -> kv `terrain/<resort-id>`
  geometry (named lines from OpenStreetMap, built once by scripts/build_terrain_geo.py)
                                                                  -> static/data/terrain/<resort-id>.geojson

`build_view` matches them by normalised name (exact, then an alias file, then a close fuzzy match) and returns, per map
feature, its status and how it was matched, plus the status names that matched nothing. Nothing here fetches: the website
only reads what the data job stored (rule 6). Adding a resort (the full procedure: .claude/skills/terrain-resort/SKILL.md) =
one settings file `app/terrain_data/resorts/<id>.json` (map area, feed, published PDF), its GeoJSON, an alias file
`app/terrain_data/<id>_aliases.json` and, optionally, the published map's labels. A feed of a kind not in FEEDS goes in its own
module `app/terrain_feeds/<kind>.py` with `adapter(feed_settings) -> Adapter`. Every resort's files are its own, so resorts can
be added side by side without touching shared code.

Status item shape (what every adapter must return):
    {"kind": "trail"|"lift", "name": str, "status": "open"|"closed"|"hold"|"scheduled",
     "difficulty": str|None, "groomed": bool|None, "raw": str|None, "note": str|None}
`note` is what the resort says beside the status ("Lower section only", "CLOSES AT 3:00PM"): see `operational`. `raw` is the feed's own status word; it is only used to report wording we do not know (`update_all`) and is never stored.

When it is polled: every run of the data job's own workflow (`terrain.yml`) polls every resort, at whatever hour GitHub delivers
it (its scheduler is late and lossy, so no schedule can be relied on). Trails take the new status at any hour. Lifts take it only
while they can be running (`lifts_live`: 09:00 to 16:00 on the resort's own clock, its `tz` setting, default America/Denver):
overnight every lift reads "closed", which says nothing about the next morning, so outside that window the stored lift status is
kept and only the trails are updated.
"""
from __future__ import annotations

import collections
import difflib
import html
import importlib
import json
import re
import time
import unicodedata
from functools import lru_cache
from pathlib import Path
from typing import Callable, Iterable

from . import snowreport

HERE = Path(__file__).resolve().parent
GEO_DIR = HERE.parent / "static" / "data" / "terrain"
ALIAS_DIR = HERE / "terrain_data"

KV_PREFIX = "terrain/"
STATUSES = ("open", "closed", "hold", "scheduled")
FUZZY_CUTOFF = 0.88

CONFIG_DIR = ALIAS_DIR / "resorts"


# Resorts on the Terrain page: one settings file each (see the module docstring).
RESORT_IDS = tuple(sorted(p.stem for p in CONFIG_DIR.glob("*.json")))


@lru_cache(maxsize=64)
def load_config(rid: str) -> dict:
    """{"bbox": [s, w, n, e], "feed": {"kind": ..., ...}, "map": {url, width, map_x1, credit, page} (optional),
    "tz": IANA time zone of the resort (optional, default America/Denver),
    "lifts_only": true when the resort's feed lists lifts and no runs (optional; the page then says run status is not published),
    "snowline_m": elevation the 3D view's painted snow starts at (optional, see `snowline_m`),
    "osm_area": the resort's OpenStreetMap ski-area boundary, "way/<id>" or "relation/<id>" (see `foreign_ids`),
    "osm_area_ignore": boundaries that must not take lines from it (optional)}"""
    return json.loads((CONFIG_DIR / f"{rid}.json").read_text(encoding="utf-8"))

_WORDS_DROPPED = {"trail", "run", "the", "ski", "way", "lift"}
_ROMAN = {"i": "1", "ii": "2", "iii": "3", "iv": "4", "v": "5", "vi": "6"}


def norm(name: str) -> str:
    """A name reduced to what two sources agree on: lowercase, no accents, no punctuation, 'and' for '&', and a few
    filler words ('Trail', 'The') dropped, so "Sleeper's Run" and "Sleepers" meet."""
    s = unicodedata.normalize("NFKD", name or "").encode("ascii", "ignore").decode()
    s = s.lower().replace("&", " and ")
    s = re.sub(r"\([a-z ]{1,6}\)", " ", s)   # section marks such as "Bouncer (L)" / "Vein Glory (U)": one line on the map
    s = re.sub(r"[’'`]s\b", "s", s)          # possessive: sleeper's -> sleepers
    s = re.sub(r"[^a-z0-9]+", " ", s)
    words = [_ROMAN.get(w, w) for w in s.split() if w not in _WORDS_DROPPED]
    return " ".join(words)


@lru_cache(maxsize=8)
def load_aliases(rid: str) -> dict[str, str]:
    """feed name -> map name, both normalised. Missing file = no aliases. A target of null says the row is a different run that
    the map does not draw: `build_view` then skips the fuzzy pass for it (so "West Face" cannot light "East Face") and lists it
    as not on the map."""
    p = ALIAS_DIR / f"{rid}_aliases.json"
    if not p.exists():
        return {}
    raw = json.loads(p.read_text(encoding="utf-8"))
    return {norm(k): (norm(v) if v else None) for k, v in raw.items() if not k.startswith("_")}


def skey(name: str) -> str:
    """A feed row's name for `sections`: lowercase with whitespace folded, and nothing else. NOT `norm`, which strips "(U)", "(L)",
    "(Upper)" and "(Mid)" and so would make "Bouncer (U)" and "Bouncer (L)" one key."""
    return " ".join(str(name or "").lower().split())


@lru_cache(maxsize=8)
def _sections_doc(rid: str) -> dict:
    p = ALIAS_DIR / f"{rid}_sections.json"
    return json.loads(p.read_text(encoding="utf-8")) if p.exists() else {}


@lru_cache(maxsize=8)
def load_sections(rid: str) -> dict[str, dict[str, frozenset]]:
    """{"ways": {feed name: map feature ids}, "labels": {...}}, feed names folded with `skey`. Missing file = no sections.

    For a feed row that is ONE SECTION of a run the map draws under a single name (Winter Park's "Village Way - Bowl",
    "Village Way - Switchyard" ...): name matching cannot tell the pieces apart, so the file lists which pieces each row lights.
    `ways` are ids in the resort's geojson (relief map; a run OSM draws as one line is first cut into pieces, see `load_cuts`),
    `labels` are ids in its labels file (published map)."""
    out: dict[str, dict[str, frozenset]] = {"ways": {}, "labels": {}}
    for name, spec in _sections_doc(rid).items():
        if name.startswith("_") or name == "cuts":
            continue
        for part in out:
            if spec.get(part):              # a row with no `labels` (one printed name for both sections) is matched by name there
                out[part][skey(name)] = frozenset(spec[part])
    return out


def load_cuts(rid: str) -> dict[str, dict]:
    """{"<OSM way id>": {"at": [vertex index, ...], "why": "..."}}: the runs OSM draws as one line that the feed lists in
    sections, and where the line is to be cut (a junction where the sections logically part)."""
    return dict(_sections_doc(rid).get("cuts") or {})


def apply_cuts(geo: dict, cuts: dict[str, dict]) -> dict:
    """A copy of `geo` with each way named in `cuts` split at the given vertex indices into pieces that share the cut vertex.
    A piece's id is way id * 10 + 1, 2, ... in the way's own direction (the sections file names them). Idempotent: a way
    that is already cut (its id is gone and its pieces are there) is left alone. Raises if a piece id would collide with
    another feature's id, or a vertex index is not inside the line."""
    wanted = {int(k): v for k, v in cuts.items()}
    have = {f["properties"]["id"] for f in geo.get("features", [])}
    out = []
    for f in geo.get("features", []):
        wid = f["properties"]["id"]
        if wid not in wanted:
            out.append(f)
            continue
        coords = f["geometry"]["coordinates"]
        at = sorted(set(wanted[wid]["at"]))
        if f["geometry"]["type"] != "LineString" or not at or at[0] <= 0 or at[-1] >= len(coords) - 1:
            raise ValueError(f"cut of way {wid}: vertices {at} are not inside a line of {len(coords)} vertices")
        bounds = [0, *at, len(coords) - 1]
        for k, (a, b) in enumerate(zip(bounds, bounds[1:]), 1):
            pid = wid * 10 + k
            if pid in have:
                raise ValueError(f"cut of way {wid}: piece id {pid} is already a feature")
            out.append({**f, "properties": {**f["properties"], "id": pid},
                        "geometry": {"type": "LineString", "coordinates": coords[a:b + 1]}})
    return {**geo, "features": out}


@lru_cache(maxsize=8)
def load_geo(rid: str) -> dict | None:
    p = GEO_DIR / f"{rid}.geojson"
    if not p.exists():
        return None
    return json.loads(p.read_text(encoding="utf-8"))


def build_view(rid: str, items: list[dict], geo: dict, aliases: dict[str, str] | None = None,
               sections: dict[str, frozenset] | None = None) -> dict:
    """Join status `items` to the `geo` features.

    Returns {"features": [{"id", "status", "matched"}...], "unmatched": [item names], "counts": {...}}.
    A map feature with no status keeps status "unknown" (drawn faint); several map ways can share one name (a trail drawn
    in pieces) and all take that name's status.
    `sections` (feed name folded with `skey` -> feature ids, see `load_sections`) takes a row to exactly those features, whatever
    they are called: a run the feed lists in sections that the map draws as one name. Such a row never goes through
    name matching, so it is never "unmatched" and never merges with its sibling rows.
    A feature may carry `split` {"at": position, "status": [first, second], "by": trail name}: its note says only one side of where `by`
    meets it is open (`stop_vertex`). The page cuts the line there (`at` = vertex index, plus a fraction of the next segment); `status`
    is for the two pieces in the line's own order."""
    aliases = aliases or {}
    sections = sections or {}
    by_key: dict[tuple[str, str], list[dict]] = {}
    claimed: dict = {}                               # feature id -> the section row that owns it
    for it in items:
        if skey(it["name"]) in sections:
            for fid in sections[skey(it["name"])]:
                if fid not in claimed or _rank(it["status"]) < _rank(claimed[fid]["status"]):
                    claimed[fid] = it
            continue
        by_key.setdefault((it["kind"], norm(it["name"])), []).append(it)

    # map names per kind, for alias targets and the fuzzy pass
    feats = geo.get("features", [])
    names: dict[str, set[str]] = {"trail": set(), "lift": set()}
    for f in feats:
        n = norm(f["properties"].get("name", ""))
        if n:
            names[f["properties"]["kind"]].add(n)

    # resolve each status item to a map name: exact, alias, fuzzy
    resolved: dict[str, tuple[dict, str]] = {}     # "<kind>|<mapname>" -> (item, how)
    unmatched: list[str] = []
    for (kind, key), group in by_key.items():
        item = _worst(group)
        target, how = None, None
        if key in names[kind]:
            target, how = key, "exact"
        elif aliases.get(key) in names[kind]:
            target, how = aliases[key], "alias"
        else:
            # an alias target may itself be spelled a little differently (OSM "Chisolm" vs printed "Chisholm")
            via = aliases.get(key)
            close = via and difflib.get_close_matches(via, names[kind], n=1, cutoff=FUZZY_CUTOFF)
            if close:
                target, how = close[0], "alias"
            else:
                # a null alias says "a different run, not drawn": no guessing by spelling
                close = [] if (key in aliases and aliases[key] is None) else difflib.get_close_matches(key, names[kind], n=1, cutoff=FUZZY_CUTOFF)
                if close:
                    target, how = close[0], "fuzzy"
        if target is None:
            unmatched.append(item["name"])
            continue
        slot = f"{kind}|{target}"
        # if two status rows land on one map name keep the more open one: the map line is one piece of terrain
        if slot not in resolved or _rank(item["status"]) < _rank(resolved[slot][0]["status"]):
            resolved[slot] = (item, how)

    out, counts = [], {k: {"open": 0, "hold": 0, "scheduled": 0, "total": 0} for k in ("trail", "lift")}
    pieces = collections.Counter(f"{f['properties']['kind']}|{norm(f['properties'].get('name', ''))}" for f in feats)
    states: dict[str, set[str]] = collections.defaultdict(set)      # trail name -> what its pieces read: which names are wholly closed
    for f in feats:
        p = f["properties"]
        hit = claimed.get(p["id"]) or resolved.get(f"{p['kind']}|{norm(p.get('name', ''))}", (None,))[0]
        if p["kind"] == "trail" and hit:
            states[norm(p.get("name", ""))].add(hit["status"])
    closed = frozenset(n for n, seen in states.items() if seen == {"closed"})
    for f in feats:
        p = f["properties"]
        slot = f"{p['kind']}|{norm(p.get('name', ''))}"
        hit = (claimed[p["id"]], "section") if p["id"] in claimed else resolved.get(slot)
        row = {"id": p["id"],
               "status": hit[0]["status"] if hit else "unknown",
               "matched": hit[1] if hit else "none",
               "difficulty": (hit[0].get("difficulty") if hit else None),
               "groomed": (hit[0].get("groomed") if hit else None),
               "note": (hit[0].get("note") if hit else None)}
        # open only part of the way (see "a run that is open only part of the way down"): one line, drawn in one piece, whose note says where
        if (hit and hit[1] != "section" and p["kind"] == "trail" and hit[0].get("note") and hit[0]["status"] != "closed" and pieces[slot] == 1
                and f["geometry"]["type"] == "LineString"):
            coords = f["geometry"]["coordinates"]
            down = p.get("top") != "end"                         # the line's start is its top unless the elevation says otherwise
            stop = stop_vertex(hit[0]["note"], coords if down else coords[::-1], (g for g in feats if g is not f), aliases, closed)
            if stop:
                j, by, side = stop
                status = [hit[0]["status"], "closed"] if side == "upper" else ["closed", hit[0]["status"]]      # [top, bottom]
                row["split"] = {"at": j if down else len(coords) - 1 - j, "status": status if down else status[::-1], "by": by}
        out.append(row)
    for it in items:                                 # counts come from the feed itself, not from what drew on the map
        c = counts[it["kind"]]
        c["total"] += 1
        c["open"] += it["status"] == "open"
        c["hold"] += it["status"] == "hold"
        c["scheduled"] += it["status"] == "scheduled"
    return {"features": out, "unmatched": sorted(set(unmatched)), "counts": counts}


# ---------- a run that is open only part of the way down ----------
# The feeds give a run ONE status and put the rest in its note: "Upper Too Much is open to the traverse to Oh No Bowl. Alpine Lift is not
# open.", "Open from the top down to Easy Road", "Closed below the traverse". The map used to draw the whole line open. The rule below is
# general, not a list of runs: read WHICH side is open and WHERE it ends from the note (`stop_targets`), find the trail it names where that
# trail meets this one on the map (`stop_vertex`), and `build_view` reports `split` on the feature: the page cuts the line at that vertex.
# Every placement is checked, and a note we cannot place changes nothing (the run keeps one status and its "!" note): no trail of that
# name meets the run away from its ends, a generic "the traverse" whose only candidate is closed, a run drawn in several pieces.
# A line's start is its top unless the geometry says `top: end` (stamped from the elevation tiles by scripts/build_terrain_geo.py).
_T = r"\s+(?P<t>[^.;]+)"
_UPPER_OPEN = (re.compile(r"\bopen(?:s|ed)?\s+(?:from the top\s+)?(?:(?:down\s+)?to|through|above)" + _T, re.I),
               re.compile(r"\bclosed\s+below" + _T, re.I))
_LOWER_OPEN = (re.compile(r"\bopen(?:s|ed)?\s+(?:below|from(?!\s+the\s+top))" + _T, re.I),
               re.compile(r"\bclosed\s+above" + _T, re.I))
_UPPER_TO = re.compile(r"^\s*upper\b[^.;]*?\bto" + _T, re.I)                        # "Upper American Flyer to High Point Bypass"
_STOP_SEP = re.compile(r"\s+(with access to|past|to|then|and)\s+", re.I)
_STOP_FOLLOW = {"with access to", "past"}      # a later clause names a stop too: "to the road with access to Slot Car Track"
_AREA_WORDS = {"bowl", "area", "side", "glade", "glades"}      # "Oh No Bowl" is where the run called "Oh No" goes
SPLIT_EDGE = 0.04                              # a meeting this near either end of the run is not a stop


def stop_targets(note: str) -> tuple[str, list[tuple[str, bool]]] | None:
    """("upper" or "lower": the side that is open, [(name as the note says it, generic)] in the order to try them), or None when the
    note does not say a run is open only as far as somewhere. `generic` is "the traverse" / "the road": a kind of trail, not its name.
    A place the note names outranks that: in "the traverse to Oh No Bowl" the stop is where the run meets the way to Oh No."""
    note = note or ""
    lower_note = note.strip().lower().startswith("lower")         # "Lower X is open to the public" says nothing about an upper part
    found = None
    for side, patterns in (("upper", () if lower_note else _UPPER_OPEN), ("lower", _LOWER_OPEN)):
        for pattern in patterns:
            m = pattern.search(note)
            if m and not (side == "lower" and re.search(r"\bfrom\b.+\bto\b", m.group(0), re.I)):     # "from A to B": a middle stretch
                found = side, m.group("t")
                break
        if found:
            break
    if not found and not lower_note:
        m = _UPPER_TO.match(note)
        found = ("upper", m.group("t")) if m else None
    if not found:
        return None
    parts = _STOP_SEP.split(found[1].strip())                 # [clause, separator, clause, separator, clause ...]
    first = parts[0].strip()
    generic = first.lower().startswith("the ")
    later = [parts[i + 1].strip() for i in range(1, len(parts) - 1, 2)
             if parts[i].lower() in _STOP_FOLLOW or (generic and i == 1 and parts[i].lower() == "to")]
    targets = [(c, False) for c in later if c and not c.lower().startswith("the ")] + ([(first, generic)] if first else [])
    return (found[0], targets) if targets else None


def meetings(coords: list, others: Iterable[dict]) -> list[tuple[float, str]]:
    """[(position along `coords`, name)] where another named trail ends on the line, shares a vertex with it or crosses it, away from
    the line's two ends, along the line. A position is a vertex index, with a fraction of the next segment for a crossing between two
    vertices (a mapped segment can be hundreds of metres long). Several for one trail when it meets the line more than once."""
    import numpy as np

    def metres(c):
        c = np.asarray(c, float)
        return np.c_[c[:, 0] * np.cos(np.radians(coords[0][1])), c[:, 1]] * 111000.0

    P = metres(coords)
    seg = np.r_[0.0, np.cumsum(np.linalg.norm(np.diff(P, axis=0), axis=1))]
    total = float(seg[-1]) or 1.0
    found: dict[tuple[float, str], None] = {}
    for f in others:
        name = f["properties"].get("name")
        if not name or f["properties"].get("kind") != "trail" or f["geometry"]["type"] != "LineString" or len(f["geometry"]["coordinates"]) < 2:
            continue
        Q = metres(f["geometry"]["coordinates"])
        d = np.linalg.norm(P[:, None, :] - Q[None, :, :], axis=2)                  # vertex to vertex
        for qi in range(len(Q)):
            j = int(d[:, qi].argmin())
            if d[j, qi] < (6 if qi in (0, len(Q) - 1) else 2):
                found[(j, name)] = None
        a, b = P[:-1, None, :], P[1:, None, :]                                       # segment crossings, no shared vertex
        c, e = Q[None, :-1, :], Q[None, 1:, :]
        r, s2 = b - a, e - c
        den = r[..., 0] * s2[..., 1] - r[..., 1] * s2[..., 0]
        den = np.where(np.abs(den) < 1e-9, np.nan, den)
        t = ((c[..., 0] - a[..., 0]) * s2[..., 1] - (c[..., 1] - a[..., 1]) * s2[..., 0]) / den
        u = ((c[..., 0] - a[..., 0]) * r[..., 1] - (c[..., 1] - a[..., 1]) * r[..., 0]) / den
        for i, _k in zip(*np.nonzero((t >= 0) & (t <= 1) & (u >= 0) & (u <= 1))):
            found[(round(float(i) + float(t[i, _k]), 3), name)] = None
    along = np.arange(len(seg))
    return sorted((j, n) for j, n in found if SPLIT_EDGE * total < np.interp(j, along, seg) < (1 - SPLIT_EDGE) * total)


def stop_vertex(note: str, coords: list, others: Iterable[dict], aliases: dict[str, str] | None = None,
                closed: frozenset = frozenset()) -> tuple[float, str, str] | None:
    """(position along `coords` (see `meetings`), name of the trail it stops at, "upper" or "lower": the open side) for a run whose note says it is open only as
    far as somewhere that meets it on the map, else None. `coords` run from the top down. Targets are tried in `stop_targets` order: a
    named one ("Easy Road", "Oh No Bowl") takes a trail of that name (spelled a little differently is fine, and so is the resort's alias
    file), a generic one ("the traverse") a trail whose last word is that word and is not in `closed` (nobody leaves by a closed trail).
    When a trail meets the run more than once, the first meeting from the top."""
    read = stop_targets(note)
    if not read:
        return None
    side, targets = read
    met = meetings(coords, others)
    for text, generic in targets:
        want = norm(text)
        if not want:
            continue
        words = want.split()
        wants = [want] + ([" ".join(words[:-1])] if len(words) > 1 and words[-1] in _AREA_WORDS else [])
        wants = [(aliases or {}).get(w) or w for w in wants]
        for j, name in met:                                    # top first
            n = norm(name)
            if generic:
                if n.split()[-1:] == words[-1:] and n not in closed:
                    return j, name, side
            elif any(n == w or difflib.SequenceMatcher(None, n, w).ratio() >= FUZZY_CUTOFF for w in wants):
                return j, name, side
    return None


# ---------- lines that are not the resort's ----------
# OSM's piste lines come from a bounding box, so a neighbouring area gets in (Copper's box takes in Vail Pass's Serenity Bowl and Beyond
# Bowl, across the highway and 3 km east). The resort's own status feed is the judge: a group of lines that touches no other line (a
# gap of DETACH_GAP_M or more) and that NO feed row matched is not part of this resort, whatever it is called on the map.
DETACH_GAP_M = 500.0


def detached_ids(feats: list[dict], matched: set, gap_m: float = DETACH_GAP_M) -> set:
    """Ids of the features that sit in a group (lines linked when they come within `gap_m` of each other) in which no feature is in
    `matched` (the ids the feed's rows landed on). Nothing is dropped unless at least one group is matched: a feed that matched
    nothing says nothing about the map."""
    import numpy as np
    feats = [f for f in feats if f["geometry"]["type"] in ("LineString", "Polygon")]
    if not feats or not matched & {f["properties"]["id"] for f in feats}:
        return set()
    k = float(np.cos(np.radians(np.mean([f["geometry"]["coordinates"][0][1] if f["geometry"]["type"] == "LineString"
                                         else f["geometry"]["coordinates"][0][0][1] for f in feats]))))
    xy, own = [], []
    for i, f in enumerate(feats):
        c = np.asarray(f["geometry"]["coordinates"] if f["geometry"]["type"] == "LineString" else f["geometry"]["coordinates"][0], float)
        a = np.c_[c[:, 0] * k, c[:, 1]] * 111000.0
        for p, q in zip(a[:-1], a[1:]):                                   # points every ~100 m, so a long line with few vertices still links
            n = max(1, int(np.hypot(*(q - p)) // 100))
            xy.extend(p + (q - p) * t / n for t in range(n))
            own.extend([i] * n)
        xy.append(a[-1]); own.append(i)
    xy, own = np.asarray(xy), np.asarray(own)
    parent = list(range(len(feats)))

    def find(x):
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    cell = np.floor(xy / gap_m).astype(int)
    buckets: dict[tuple[int, int], list[int]] = collections.defaultdict(list)
    for n, (cx, cy) in enumerate(cell):
        buckets[(int(cx), int(cy))].append(n)
    for (cx, cy), mine in buckets.items():
        near = [n for dx in (-1, 0, 1) for dy in (-1, 0, 1) for n in buckets.get((cx + dx, cy + dy), ())]
        d = np.linalg.norm(xy[mine][:, None, :] - xy[near][None, :, :], axis=2)
        for a, b in {(int(own[mine[i]]), int(own[near[j]])) for i, j in zip(*np.nonzero(d <= gap_m))}:
            if find(a) != find(b):
                parent[find(a)] = find(b)
    good = {find(i) for i, f in enumerate(feats) if f["properties"]["id"] in matched}
    return {f["properties"]["id"] for i, f in enumerate(feats) if find(i) not in good}


# Resorts that touch (Utah's, Killington and Pico) sit inside each other's boxes and their lines connect, so distance cannot tell them
# apart. OSM's ski-area boundaries (landuse=winter_sports) can.
def foreign_ids(feats: list[dict], own: list, others: list[list]) -> set:
    """Ids of the features that belong to another ski area: more than half of the line is inside one of `others` and more of it is
    there than inside `own`. An area is a list of rings of [lon, lat]. A line outside every boundary stays, so a boundary drawn
    tight never cuts a resort's own runs."""
    import numpy as np

    def shape(area):
        rings = [np.asarray(r, float) for r in area if len(r) > 2]
        a = np.concatenate([np.stack([r, np.roll(r, -1, axis=0)], axis=1) for r in rings])      # every edge: (n, 2 ends, lon/lat)
        return a[:, 0], a[:, 1], a.min(axis=(0, 1)), a.max(axis=(0, 1))

    def share(pts, s):
        p, q, lo, hi = s
        if (pts.max(axis=0) < lo).any() or (pts.min(axis=0) > hi).any():
            return 0.0
        x, y = pts[:, 0:1], pts[:, 1:2]
        with np.errstate(divide="ignore", invalid="ignore"):
            hit = ((p[:, 1] > y) != (q[:, 1] > y)) & (x < (q[:, 0] - p[:, 0]) * (y - p[:, 1]) / (q[:, 1] - p[:, 1]) + p[:, 0])
        return float((hit.sum(axis=1) % 2 == 1).mean())

    mine, theirs = shape(own), [shape(a) for a in others if any(len(r) > 2 for r in a)]
    out = set()
    for f in feats:
        c, kind = f["geometry"]["coordinates"], f["geometry"]["type"]
        if kind not in ("LineString", "Polygon"):
            continue
        c = np.asarray(c if kind == "LineString" else c[0], float)
        t = np.linspace(0, 1, 8, endpoint=False)[:, None]                  # points along the line: a lift may have only its two ends
        pts = np.concatenate([a + (b - a) * t for a, b in zip(c[:-1], c[1:])] + [c[-1:]])
        there = max((share(pts, s) for s in theirs), default=0.0)
        if there > 0.5 and there > share(pts, mine):
            out.add(f["properties"]["id"])
    return out


_ORDER = {"open": 0, "hold": 1, "scheduled": 2, "closed": 3}


def _rank(status: str) -> int:
    return _ORDER.get(status, 4)


def _worst(group: list[dict]) -> dict:
    """Same name listed twice by a feed (a trail split in sections): show the most open one."""
    return min(group, key=lambda g: _rank(g["status"]))


# ---------- storage (kv; small, overwritten, no schema change) ----------
def kv_key(rid: str) -> str:
    return KV_PREFIX + rid


def store(archive, rid: str, items: list[dict], now: float | None = None, live: bool = True) -> str:
    """Write the status document if the items changed. Returns 'stored' or 'have'. With `live` False (lifts cannot be trusted
    now, see `lifts_live`) the lifts already stored are kept and only the trails are taken from `items`."""
    return _store(archive, rid, items, now, live)[0]


def _store(archive, rid: str, items: list[dict], now: float | None, live: bool) -> tuple[str, dict | None, list[dict]]:
    """`store`, also returning the document that was there before and the items that are stored now (what the digest counts)."""
    old = archive.kv_get(kv_key(rid))
    if not live and old:
        kept = [i for i in old.get("items", []) if i.get("kind") == "lift"]
        if kept:                              # none stored yet: the feed's lifts are the best there is
            items = [i for i in items if i["kind"] == "trail"] + kept
    now = now if now is not None else time.time()
    if old and old.get("items") == items:
        # Nothing changed, but the poll DID happen: the page's "status X ago" must say when the feed was last read, not when it
        # last changed (a resort overnight reads the same for 17 hours and looked abandoned). Rewritten at most every 10 minutes.
        if now - float(old.get("checked") or old.get("fetched") or 0) >= 600:
            archive.kv_set(kv_key(rid), {**old, "checked": now})
        return "have", old, items
    archive.kv_set(kv_key(rid), {"v": 1, "fetched": now, "checked": now, "items": items})
    return "stored", old, items


def confirmed(doc: dict) -> float:
    """When the stored status was last confirmed by a good poll (`fetched` is when it last changed)."""
    return max(float(doc.get("checked") or 0), float(doc["fetched"]))


def _read(archive, key: str):
    """A visitor's read: through the web tier's short memo when the archive has one (see ArchiveBase.kv_get_read)."""
    return (getattr(archive, "kv_get_read", None) or archive.kv_get)(key)


def load(archive, rid: str) -> dict | None:
    return _read(archive, kv_key(rid))


# ---------- day-over-day history (kv too: small, kept on purpose, no schema change) ----------
# terrain/<id>/day/<YYYY-MM-DD>  every name with its BEST status of that (Denver) day: a night poll that finds the lifts stopped
#                                must not erase a day they ran. About 5 KB per resort and day.
# terrain/<id>/days              {day: {"trail": [open, total], "lift": [open, total], "polls": n}}: the chart's one small read
TZ = "America/Denver"                    # a resort's default; its settings file may name another with "tz"


def lifts_only(rid: str) -> bool:
    """The resort's feed has lifts and no runs (Aspen Snowmass): the runs on its map have no status to show."""
    return bool(load_config(rid).get("lifts_only")) if rid in RESORT_IDS else False


def snowline_m(rid: str) -> int | None:
    """Where the 3D view starts painting snow on the summer photo, for a resort whose settings name it. None = the page's own
    rule from latitude, which fits the Rockies; New England's summits are far below it and would show no snow at all."""
    v = load_config(rid).get("snowline_m") if rid in RESORT_IDS else None
    return int(v) if v is not None else None


def daily_runs(rid: str) -> bool:
    """The resort's RUN status is one snapshot a day (the community dataset behind the Vail Resorts' six); its lifts are fresher."""
    try:
        return load_config(rid).get("feed", {}).get("kind") == "skirun_dataset" if rid in RESORT_IDS else False
    except Exception:
        return False


def resort_tz(rid: str) -> str:
    try:
        return str(load_config(rid).get("tz") or TZ)
    except Exception:                    # an unknown id (tests, a removed resort) falls back rather than failing a poll
        return TZ


def day_of(ts: float, tz: str = TZ) -> str:
    from datetime import datetime
    from zoneinfo import ZoneInfo
    return datetime.fromtimestamp(ts, ZoneInfo(tz)).strftime("%Y-%m-%d")


# ---------- when lifts can be trusted: the resort's own clock ----------
# Lifts are staffed from about 9 and stop by 16:00 (some at 15:30): before and after that a feed reads every lift "closed", which
# is not news. Trails are not affected. So a poll outside this window updates trails only and keeps the lifts it last saw.
LIFT_OPEN_HOUR = 9
LIFT_CLOSE_HOUR = 16


def lifts_live(now: float, tz: str = TZ) -> bool:
    """Whether a lift reading taken at `now` on a clock in `tz` can be trusted (the lifts could be running)."""
    from datetime import datetime
    from zoneinfo import ZoneInfo
    return LIFT_OPEN_HOUR <= datetime.fromtimestamp(now, ZoneInfo(tz)).hour < LIFT_CLOSE_HOUR


def day_key(rid: str, day: str) -> str:
    return f"{KV_PREFIX}{rid}/day/{day}"


def days_key(rid: str) -> str:
    return f"{KV_PREFIX}{rid}/days"


def _counts(names: dict[str, str]) -> list[int]:
    return [sum(1 for s in names.values() if s == "open"), len(names)]


def record_day(archive, rid: str, items: list[dict], now: float | None = None, live: bool = True) -> str:
    """`_record_day`, returning only the day."""
    return _record_day(archive, rid, items, now, live)[0]


def _record_day(archive, rid: str, items: list[dict], now: float | None, live: bool) -> tuple[str, dict, dict]:
    """Fold one poll into the day's document and the per-day summary (one read, one write). Returns the day, its document and the summary (what
    `record_poll` needs, without a second read). With `live` False
    (see `lifts_live`) only the trails are folded in: a night poll's "closed" lifts say nothing about the day."""
    now = time.time() if now is None else now
    day = day_of(now, resort_tz(rid))
    k1, k2 = day_key(rid, day), days_key(rid)
    got = archive.kv_get_many([k1, k2])
    doc = got.get(k1) or {"v": 1, "day": day, "polls": 0, "first": now, "last": now, "trail": {}, "lift": {}}
    for it in items:
        if not live and it["kind"] == "lift":
            continue
        seen = doc[it["kind"]]
        old = seen.get(it["name"])
        if old is None or _rank(it["status"]) < _rank(old):
            seen[it["name"]] = it["status"]
    doc["polls"] += 1
    doc["last"] = now
    summary = got.get(k2) or {"v": 1, "days": {}}
    summary["days"][day] = {"trail": _counts(doc["trail"]), "lift": _counts(doc["lift"]), "polls": doc["polls"]}
    archive.kv_set_many({k1: doc, k2: summary})
    return day, doc, summary


# ---------- one day against another ----------
# What is new is a difference between DAYS, never between two polls: lifts read closed before they spin up and some feeds shut their
# runs overnight, so comparing polls "closes" and "opens" the whole mountain every day. A day document holds each name's best status
# of the day, which has none of that in it.
def day_base(days: dict, day: str, kind: str) -> str | None:
    """The day `day` is compared with, for runs or lifts (`kind`): the last earlier polled day with anything of that kind open, so
    a day the resort was shut (or no poll found a lift running) does not make the next one "all new". Before the first opening it
    is the last earlier day that listed the kind. Days that are copies (see `fill_gaps`) are not used, nor is a day with nothing
    open and no lift reading (where the feed lists lifts): it was only checked at night, when some feeds shut every run.
    None = nothing earlier."""
    has_lifts = any(e["lift"][1] for e in days.values())
    listed = [d for d, e in days.items()
              if d < day and e[kind][1] and not e.get("filled_from") and (e[kind][0] or e["lift"][1] or not has_lifts)]
    return max((d for d in listed if days[d][kind][0]), default=max(listed, default=None))


def day_delta(doc: dict, bases: dict[str, dict | None]) -> tuple[dict[str, list[str]], dict[str, list[str]]]:
    """(opened, closed) names by kind: day document `doc` against `bases[kind]`, the day document that kind is compared with.
    Only names both days list are compared (a feed that adds or drops rows is a change of feed, not of snow; a day with no lift
    reading must not make every lift new). A day with nothing of a kind open reports no closures of that kind: it is a shut day or
    a morning before the lifts run."""
    opened, closed = {}, {}
    for kind in ("lift", "trail"):
        now, was = doc.get(kind) or {}, (bases.get(kind) or {}).get(kind) or {}
        both = sorted(n for n in now if n in was)
        running = any(st == "open" for st in now.values())
        opened[kind] = [n for n in both if now[n] == "open" and was[n] != "open"]
        closed[kind] = [n for n in both if running and was[n] == "open" and now[n] != "open"]
    return opened, closed


# ---------- the digest (Outlook, Resorts, the resort page's strip) and the log of new terrain ----------
# terrain/summary   {resort id: {"trail": [open, total], "lift": [open, total], "checked": ts, "since": first day on record}}: one
#                   small read for every resort
# terrain/events    {"v": 3, "events": [...], "done": {resort id: last day whose closures are in}}. One entry per resort and day,
#                   newest day first: what is open that day and was not on the day it is compared with (`day_base`). Today's entry
#                   holds openings only, because a run or lift not open yet may still open; the day's closures are added by the first
#                   poll of a later day. Capped (EVENTS_MAX entries, EVENTS_DAYS days, EVENT_NAMES names per list).
SUMMARY_KEY = KV_PREFIX + "summary"
EVENTS_KEY = KV_PREFIX + "events"
EVENTS_V = 3
EVENTS_MAX, EVENTS_DAYS, EVENT_NAMES = 160, 7, 8


def _best(items: list[dict]) -> dict[str, dict[str, str]]:
    """{kind: {name: best status}}: a name a feed lists twice (a run in sections) counts once, as its most open section."""
    out: dict[str, dict[str, str]] = {"trail": {}, "lift": {}}
    for it in items:
        seen = out[it["kind"]]
        if it["name"] not in seen or _rank(it["status"]) < _rank(seen[it["name"]]):
            seen[it["name"]] = it["status"]
    return out


def _day_entry(rid: str, day: str, doc: dict, days: dict, docs: dict, final: bool) -> dict | None:
    """The log entry of one day (without its time `t`), or None when nothing is new. `final`: the day is over, list closures."""
    at = {k: day_base(days, day, k) for k in ("lift", "trail")}
    opened, closed = day_delta(doc, {k: docs.get(day_key(rid, d)) if d else None for k, d in at.items()})
    if not final:
        closed = {}
    if not any(opened.values()) and not any(closed.values()):
        return None
    cut = lambda d: {k: v[:EVENT_NAMES] for k, v in d.items() if v}         # noqa: E731
    cnt = lambda d: {k: len(v) for k, v in d.items() if v}                  # noqa: E731
    first = bool(opened["trail"]) and not any(e["trail"][0] for d, e in days.items() if d < day)     # the first open run on record
    return {"id": rid, "day": day, "base": max(d for d in at.values() if d), "o": cut(opened), "c": cut(closed),
            "on": cnt(opened), "cn": cnt(closed), "first": first}


def record_poll(archive, rid: str, items: list[dict], today: str, doc: dict, summary: dict, now: float) -> None:
    """After a good poll: refresh the resort's line in the digest and its entries in the log of new terrain. `today`, `doc` and
    `summary` come from `_record_day`. Rewrites today's entry and finishes the days that ended since the last time (adding their
    closures); a resort not in the log yet gets its last EVENTS_DAYS from the stored day documents. A first recorded day has nothing
    to compare with, so a new resort never announces its whole map. Reads the comparison day (about 5 KB) and the log."""
    best = _best(items)
    got = archive.kv_get(SUMMARY_KEY) or {"v": 1, "resorts": {}}
    days = summary["days"]
    got["resorts"][rid] = {"trail": _counts(best["trail"]), "lift": _counts(best["lift"]), "checked": now,
                           "since": min(days)}        # the first day on record: a page must not call a short record "nothing new"
    archive.kv_set(SUMMARY_KEY, got)

    log = archive.kv_get(EVENTS_KEY)
    if not log or log.get("v") != EVENTS_V:           # entries worked out by an earlier rule are wrong: start again
        log = {"v": EVENTS_V, "events": [], "done": {}}
    log["events"] = [e for e in log["events"] if "day" in e]      # a job still running the old code adds entries without one
    done = log["done"].get(rid, "")
    horizon = _day_plus(today, -EVENTS_DAYS)
    todo = [d for d in sorted(days) if max(done, horizon) < d <= today and not days[d].get("filled_from")]
    want = {day_key(rid, d) for d in todo if d != today}
    want |= {day_key(rid, b) for d in todo for b in (day_base(days, d, "lift"), day_base(days, d, "trail")) if b}
    docs = archive.kv_get_many(sorted(want)) if want else {}
    mine = {e["day"]: e for e in log["events"] if e["id"] == rid}
    for d in todo:
        ddoc = doc if d == today else docs.get(day_key(rid, d))
        if ddoc:
            entry = _day_entry(rid, d, ddoc, days, docs, final=d < today)
            had = mine.pop(d, None)
            if entry:
                same = had and had["o"] == entry["o"] and had["on"] == entry["on"]       # `t` = when the openings last changed
                entry["t"] = had["t"] if same else now if d == today else (ddoc.get("last") or now)
                mine[d] = entry
        if d < today:
            log["done"][rid] = d
    events = [e for e in log["events"] if e["id"] != rid] + list(mine.values())
    log["events"] = sorted((e for e in events if e["day"] > horizon), key=lambda e: (e["day"], e["t"]), reverse=True)[:EVENTS_MAX]
    archive.kv_set(EVENTS_KEY, log)


def digest(archive, days: int = EVENTS_DAYS, now: float | None = None) -> dict:
    """What /api/terrain/summary serves: every resort's open and total runs and lifts, and the recent log of new terrain (newest
    first). Two small stored documents; nothing is fetched. A resort with no stored poll yet is simply absent."""
    from .resorts import BY_ID
    sm = _read(archive, SUMMARY_KEY) or {"resorts": {}}
    ev = _read(archive, EVENTS_KEY) or {"events": []}
    cut = (time.time() if now is None else now) - max(days, 1) * 86400
    rows = [{"id": rid, "name": BY_ID[rid]["name"], "state": BY_ID[rid].get("state") or "CO", **v, "lifts_only": lifts_only(rid)}
            for rid, v in sm["resorts"].items() if rid in RESORT_IDS and rid in BY_ID]
    return {"resorts": rows, "events": [e for e in ev["events"] if "day" in e and e["t"] >= cut and e["id"] in RESORT_IDS],
            "updated": max((v["checked"] for v in sm["resorts"].values()), default=None)}


def history(archive, rid: str, days: int = 60, now: float | None = None) -> dict | None:
    """What /api/terrain/<id>/history serves: open counts by day, and what opened or closed on the newest day compared with the day
    before it (`day_base`, `day_delta`). `closed` is empty while that day is not over (`complete` False): something not open yet may
    still open. Reads the summary, then two or three day documents (about 10 KB, memoised on the web tier). None = unknown resort."""
    if rid not in RESORT_IDS:
        return None
    summary = _read(archive, days_key(rid)) or {"days": {}}
    keys = sorted(summary["days"])
    series = [{"day": d, **summary["days"][d]} for d in keys[-max(days, 1):]]
    out = {"id": rid, "days": series, "latest": None, "previous": None, "complete": True, "opened": [], "closed": []}
    if not keys:
        return out
    newest = keys[-1]
    out["latest"] = newest
    out["complete"] = newest < day_of(time.time() if now is None else now, resort_tz(rid))
    at = {k: day_base(summary["days"], newest, k) for k in ("lift", "trail")}
    bases = {d for d in at.values() if d}
    if not bases:
        return out
    docs = (getattr(archive, "kv_get_many_read", None) or archive.kv_get_many)([day_key(rid, d) for d in sorted(bases | {newest})])
    a = docs.get(day_key(rid, newest))
    if a:
        out["previous"] = max(bases)
        opened, closed = day_delta(a, {k: docs.get(day_key(rid, d)) if d else None for k, d in at.items()})
        out["opened"] = [{"kind": k, "name": n} for k in ("lift", "trail") for n in opened[k]]
        if out["complete"]:
            out["closed"] = [{"kind": k, "name": n} for k in ("lift", "trail") for n in closed[k]]
    return out


# ---------- what opened since yesterday and since last Sunday (the share clips, scripts/make_share.py) ----------
def _day_label(base: str, target: str, word: str) -> str:
    """"since yesterday" when the base day is the day asked for, otherwise "since Dec 14" (the day we actually have)."""
    if base == target:
        return f"since {word}"
    from datetime import date
    d = date.fromisoformat(base)
    return f"since {d.strftime('%b')} {d.day}"


def window_days(keys: list[str]) -> dict | None:
    """Which stored days the two windows compare today with. `keys` = the days that have a document, any order. Today is the newest.
    Yesterday = the day before today, and last Sunday = the latest Sunday before today (7 days back when today is a Sunday); a day we
    do not have falls back to the nearest earlier one we do, and the label says which. None when there is no day, or none before today."""
    from datetime import date, timedelta
    days = sorted(set(keys))
    if len(days) < 2:
        return None
    today = days[-1]
    t = date.fromisoformat(today)
    asks = {"yesterday": ("yesterday", (t - timedelta(days=1)).isoformat()),
            "sunday": ("Sunday", (t - timedelta(days=(t.weekday() + 1) % 7 or 7)).isoformat())}
    out = []
    for key, (word, target) in asks.items():
        have = [d for d in days[:-1] if d <= target]
        if have:
            out.append({"key": key, "base": have[-1], "label": _day_label(have[-1], target, word), "target": target})
    if len(out) == 2 and out[0]["base"] == out[1]["base"]:      # a Monday: both ask for the same day, so there is one window
        out = [{**out[0], "merged": True}]
    return {"today": today, "windows": [{"merged": False, **w} for w in out]}


def _day_items(doc: dict | None) -> list[dict]:
    return [{"kind": k, "name": n, "status": s} for k in ("trail", "lift") for n, s in ((doc or {}).get(k) or {}).items()]


def _open_ids(rid: str, items: list[dict], geo: dict) -> set:
    v = build_view(rid, items, geo, load_aliases(rid), load_sections(rid)["ways"])
    return {f["id"] for f in v["features"] if f["status"] == "open"}


def window_changes(archive, rid: str) -> dict | None:
    """What /api/terrain/<id>/changes serves: for "since yesterday" and "since last Sunday" (see `window_days`), the runs and lifts
    that are open on the newest day and were not open on the earlier one (`opened`, by the feed's own names, with the resort's
    difficulty colour when the live document has it), those that were open and are not now (`closed`), and the ids of the map
    features that lit up (`ids`: the same name matching as the page, so a run the feed lists in sections lights only its pieces).
    A day document holds each name's BEST status of its day, so "opened since Sunday" means: not open at any poll on Sunday, open at
    some poll today. Names are compared by `day_delta`, and a base day with nothing of a kind open gives way to the last day that
    had (label and `base` stay the window's). Reads the summary and about three day documents (25 KB, memoised on the web tier).
    None = unknown resort."""
    if rid not in RESORT_IDS:
        return None
    summary = _read(archive, days_key(rid)) or {"days": {}}
    plan = window_days(list(summary["days"]))
    if plan is None:
        return {"id": rid, "today": max(summary["days"], default=None), "windows": []}
    def kind_base(base: str, kind: str) -> str:
        """The window's day, unless nothing of this kind was open on it: then the last day before it when something was."""
        if (summary["days"][base].get(kind) or [1])[0]:
            return base
        had = [d for d, e in summary["days"].items() if d < base and e[kind][0] and not e.get("filled_from")]
        return max(had, default=base)

    at = {w["base"]: {k: kind_base(w["base"], k) for k in ("lift", "trail")} for w in plan["windows"]}
    want = {plan["today"], *at, *(d for by_kind in at.values() for d in by_kind.values())}
    docs = (getattr(archive, "kv_get_many_read", None) or archive.kv_get_many)([day_key(rid, d) for d in sorted(want)])
    today = docs.get(day_key(rid, plan["today"]))
    if not today:
        return {"id": rid, "today": plan["today"], "windows": []}
    live = load(archive, rid) or {}
    hard = {(i["kind"], i["name"]): i.get("difficulty") for i in live.get("items", [])}
    geo = load_geo(rid)
    windows = []
    for w in plan["windows"]:
        before = docs.get(day_key(rid, w["base"]))
        if not before:
            continue
        bases = {k: docs.get(day_key(rid, d)) or before for k, d in at[w["base"]].items()}
        new, gone = day_delta(today, bases)
        opened = [{"kind": k, "name": n, "difficulty": hard.get((k, n))} for k in ("lift", "trail") for n in new[k]]
        closed = [{"kind": k, "name": n} for k in ("lift", "trail") for n in gone[k]]
        ids = []
        if geo:                                        # the map lights the same names: only those both days list
            then = [i for k in ("trail", "lift") for i in _day_items(bases[k]) if i["kind"] == k]
            now = [i for i in _day_items(today) if i["name"] in (bases[i["kind"]].get(i["kind"]) or {})]
            ids = sorted(_open_ids(rid, now, geo) - _open_ids(rid, then, geo))
        windows.append({"key": w["key"], "base": w["base"], "label": w["label"], "merged": w["merged"],
                        "filled_from": before.get("filled_from"),       # the base day is a copy of this real day (see `fill_gaps`)
                        "opened": opened, "closed": closed, "ids": ids})
    return {"id": rid, "today": plan["today"], "windows": windows}


# ---------- days the poll missed: a record copied from the nearest real day (manual ingest step `terrain_gaps`) ----------
# GitHub's scheduler drops runs, so a whole day can have no poll at all and the history has a hole (the chart, "since Sunday"). The
# owner's rule: a missing day takes the data of the nearest day that WAS polled, the later one on a tie (Saturday <- Friday, Sunday <-
# Monday). The copy is a real document and summary entry like any other, marked `filled_from` and `polls: 0` (no status check
# happened that day), so nothing downstream needs a special case.
FILL_MAX_GAP = 7                          # days in a row: a longer outage stays a visible gap


def _days_between(a: str, b: str) -> int:
    from datetime import date
    return (date.fromisoformat(b) - date.fromisoformat(a)).days


def _day_plus(day: str, n: int) -> str:
    from datetime import date, timedelta
    return (date.fromisoformat(day) + timedelta(days=n)).isoformat()


def fill_source(day: str, real: list[str]) -> str | None:
    """The polled day `day` takes its data from: the nearest in `real` (days that have a polled record), the later on a tie."""
    if not real:
        return None
    return min(real, key=lambda r: (abs(_days_between(day, r)), -_days_between(day, r)))


def fill_gaps(archive, rid: str) -> dict:
    """Write the records of days that have none, between the first and the newest polled day of resort `rid` (never past the newest,
    so a stopped job is not papered over; never a gap longer than FILL_MAX_GAP; never over an existing record). Idempotent. A day
    whose record exists but whose summary entry is missing (a poll that read the summary before this wrote it can overwrite it) gets
    just its entry back. Returns {"filled": [(day, source)], "restored": [day], "skipped": [(day, why)]}."""
    out: dict = {"filled": [], "restored": [], "skipped": []}
    if rid not in RESORT_IDS:
        return out
    summary = archive.kv_get(days_key(rid)) or {"v": 1, "days": {}}
    days = summary["days"]
    real = sorted(d for d, e in days.items() if not e.get("filled_from"))
    if len(real) < 2:
        return out
    first, last = real[0], real[-1]
    missing = [d for d in (_day_plus(first, i) for i in range(_days_between(first, last) + 1)) if d not in days]
    if not missing:
        return out
    docs = archive.kv_get_many([day_key(rid, d) for d in missing])
    changed = False
    todo = []
    for d in missing:                                          # a record without its entry: restore the entry
        doc = docs.get(day_key(rid, d))
        if doc and isinstance(doc.get("trail"), dict) and isinstance(doc.get("lift"), dict):
            days[d] = {"trail": _counts(doc["trail"]), "lift": _counts(doc["lift"]), "polls": int(doc.get("polls") or 0),
                       **({"filled_from": doc["filled_from"]} if doc.get("filled_from") else {})}
            if not doc.get("filled_from"):
                real.append(d)
            out["restored"].append(d)
            changed = True
        else:
            todo.append(d)
    real.sort()
    run: list[str] = []                                        # consecutive missing days: too long a run stays a hole
    groups: list[list[str]] = []
    for d in todo:
        if run and _days_between(run[-1], d) == 1:
            run.append(d)
        else:
            run = [d]
            groups.append(run)
    writes: dict = {}
    for g in groups:
        if len(g) > FILL_MAX_GAP:
            out["skipped"].extend((d, f"gap of {len(g)} days") for d in g)
            continue
        for d in g:
            src = fill_source(d, real)
            sdoc = (archive.kv_get(day_key(rid, src)) if src else None)
            if not sdoc or not isinstance(sdoc.get("trail"), dict) or not isinstance(sdoc.get("lift"), dict):
                out["skipped"].append((d, f"no record of {src}"))
                continue
            doc = {"v": 1, "day": d, "polls": 0, "first": None, "last": None, "trail": dict(sdoc["trail"]), "lift": dict(sdoc["lift"]),
                   "filled_from": src}
            writes[day_key(rid, d)] = doc
            days[d] = {"trail": _counts(doc["trail"]), "lift": _counts(doc["lift"]), "polls": 0, "filled_from": src}
            out["filled"].append((d, src))
            changed = True
    if changed:
        writes[days_key(rid)] = summary
        archive.kv_set_many(writes)
    return out


def fill_all(archive) -> tuple[str, str]:
    """The ingest step `terrain_gaps`: `fill_gaps` for every resort with a Terrain map. One resort failing never stops the others."""
    parts, bad, wrote = [], [], 0
    for rid in RESORT_IDS:
        try:
            r = fill_gaps(archive, rid)
        except Exception as e:                                  # noqa: BLE001  (a database blip on one resort)
            bad.append(f"{rid}: {type(e).__name__}")
            continue
        wrote += len(r["filled"]) + len(r["restored"])
        bits = [f"{d} <- {s}" for d, s in r["filled"]] + [f"{d} entry restored" for d in r["restored"]] + [f"{d} left ({why})" for d, why in r["skipped"]]
        if bits:
            parts.append(f"{rid}: " + ", ".join(bits))
    if bad:
        return "error", "; ".join(bad + parts)
    return ("stored" if wrote else "have"), "; ".join(parts) or "no missing days"


def view(archive, rid: str) -> dict | None:
    """What /api/terrain/<id> serves: the join of the stored status and the geometry. None = unknown resort."""
    from .resorts import BY_ID                      # local: keeps this module importable without the resort registry
    geo = load_geo(rid) if rid in RESORT_IDS else None
    if geo is None or rid not in BY_ID:
        return None
    try:
        doc = load(archive, rid)
    except Exception:                                # a database blip must not take the map down: draw it without status
        doc = None
    r = BY_ID[rid]
    head = {"resort": {"id": rid, "name": r["name"], "lat": r["lat"], "lon": r["lon"]}, "lifts_only": lifts_only(rid),
            "daily_runs": daily_runs(rid)}
    if not doc:                                      # no status stored yet: the map still draws, every line "unknown"
        j = build_view(rid, [], geo)
        return {**head, "available": False, "fetched": None, "changed": None, **j}
    j = build_view(rid, doc["items"], geo, load_aliases(rid), load_sections(rid)["ways"])
    return {**head, "available": True, "fetched": confirmed(doc), "changed": doc["fetched"], **j}


# ---------- the resort's own published trail map: names printed on the image, found by scripts/build_trail_map.py ----------
@lru_cache(maxsize=8)
def load_labels(rid: str) -> dict | None:
    """{"map": {file, w, h, credit, page, ...}, "labels": [{id, text, kind, cx, cy, w, h, angle}]} in IMAGE pixels, or None."""
    p = ALIAS_DIR / f"{rid}_labels.json"
    return json.loads(p.read_text(encoding="utf-8")) if p.exists() else None


def map_bearing(rid: str) -> int:
    """The compass direction at the top of the resort's published trail map (from `build_trail_map.py bearing`), so the topo
    view can open turned the same way as the map people know. 0 (north up) when there is none."""
    doc = load_labels(rid)
    return int(doc["map"].get("bearing", 0)) % 360 if doc else 0


def label_view(archive, rid: str) -> dict | None:
    """The published map's names joined to the stored status, by name only (the same `build_view` as the topo map; the labels play
    the part of the geometry's features). Returns None for a resort without a labelled map."""
    doc = load_labels(rid) if rid in RESORT_IDS else None
    if doc is None:
        return None
    geo = {"features": [{"properties": {"id": l["id"], "name": l["text"], "kind": l["kind"]}} for l in doc["labels"]]}
    try:
        stored = load(archive, rid)
    except Exception:                                # a database blip must not take the map down: draw it without status
        stored = None
    j = build_view(rid, stored["items"] if stored else [], geo, load_aliases(rid), load_sections(rid)["labels"])
    return {"map": doc["map"], "labels": doc["labels"], "available": bool(stored), "fetched": confirmed(stored) if stored else None, **j}


def map_image(settings, rid: str) -> bytes | None:
    """The map image's bytes. A copy in the local folder (maps_cache/, where scripts/build_trail_map.py renders it) wins; otherwise
    the configured store (the private bucket in the hosted setup, through the volume cache on the web tier)."""
    from .blobstore import LOCAL_DIRS, LocalStore, open_store
    doc = load_labels(rid) if rid in RESORT_IDS else None
    if doc is None:
        return None
    name = doc["map"]["file"]
    data = LocalStore(LOCAL_DIRS["maps"]).get(name)
    if data is None and settings.storage != "local":
        data = open_store(settings, "maps").get(name)
    return data


# ---------- providers: one adapter per feed, each returns normalised items ----------
# Both feeds below are the ones the resorts' own web pages call from every visitor's browser (found by reading the pages' public
# scripts). They are undocumented, so every adapter is defensive: a changed shape raises, `update` keeps the last good document.
Adapter = Callable[[object], list[dict]]         # (client) -> items

_STATUS = {
    "open": "open", "lower_open": "open", "upper_open": "open", "partially_open": "open",
    "hold": "hold", "on_hold": "hold", "delayed": "hold",
    "open_ski_school_only": "hold", "open_ski_ride_school_only": "hold", "open_school_only": "hold",   # open, but not to the public
    "scheduled": "scheduled", "expected": "scheduled", "expected_to_open": "scheduled",
    "closed": "closed",
}
# Other wording for "will open later": "Scheduled to Open", "Opening Soon", "Expected 10:00 AM", "Planned"... unless the same words say
# it is closed or not happening ("Closed for Season", "Not Scheduled", "Unscheduled").
_SOON = re.compile(r"sched|expect|will_open|opening|planned|pending|later|anticipat")
_NOT_SOON = re.compile(r"(?:^|_)(?:not|closed|un[a-z]*)(?:_|$)")


def classify(raw) -> tuple[str, bool]:
    """Resort wording -> (one of STATUSES, whether we know that wording). Unknown wording counts as closed (never shows terrain open
    by mistake) and is reported by the data job so a new phrase gets mapped on purpose."""
    key = re.sub(r"[^a-z]+", "_", str(raw or "").strip().lower()).strip("_")
    if key in _STATUS:
        return _STATUS[key], True
    if _SOON.search(key) and not _NOT_SOON.search(key):
        return "scheduled", True
    return "closed", key == "" or key.startswith("closed") or bool(_SOON.search(key))      # "Not Scheduled" is known; "Temporarily Unavailable" is not


def status_of(raw) -> str:
    """Resort wording -> one of STATUSES (see `classify`)."""
    return classify(raw)[0]


_DIFF = {"easy": "green", "easiest": "green", "beginner": "green", "novice": "green",
         "intermediate": "blue", "advanced intermediate": "blue", "more difficult": "blue", "more_difficult": "blue",
         "advanced": "black", "expert": "black", "difficult": "black", "most difficult": "black", "most_difficult": "black",
         "extreme": "dbl", "extreme terrain": "dbl", "extreme_terrain": "dbl", "double black": "dbl", "very difficult": "dbl"}


def diff_of(raw) -> str | None:
    return _DIFF.get(str(raw or "").strip().lower().replace("-", " "))


# ---------- notes: what the resort says beside a run's status ("lower only", "closed for race training in the afternoon") ----------
# The page puts a "!" by the name and shows the note on hover. Feeds mix operating notes with permanent descriptions ("Tech Trail", a
# terrain-park blurb), so only text that reads as operating information is kept (`operational`). Third-party text: tags are stripped
# here and the page escapes it again.
NOTE_MAX = 200
_TAGS = re.compile(r"<[^>]*>")
_NOTE_WORDS = re.compile(r"clos|open|only|access|detour|hike|skin|race|racing|training|until|afternoon|morning|reopen|hold|delay|limited|"
                         r"midday|noon|today|tonight|weekend", re.I)
_CLOCK = re.compile(r"\b\d{1,2}(?::\d\d)?\s?[ap]\.?m\b|\b\d{1,2}(?::\d\d)?\s?[ap]\b", re.I)
_STATUS_ONLY = re.compile(r"(?:currently |is )?(?:open|closed|scheduled|on hold)", re.I)
_BLURB_LEN = 160                         # longer than this with no time of day in it: a description, not a notice


def clean_note(raw) -> str:
    """A feed's note as plain text: no tags, no entities, one line, at most NOTE_MAX characters. "" when there is nothing."""
    s = html.unescape(_TAGS.sub(" ", str(raw or "")))
    s = s.replace(" ", " ").replace("�", "'")          # mojibake apostrophes ("Red�s Backyard") from the feed
    s = re.sub(r"\s+", " ", s).strip()
    return s if len(s) <= NOTE_MAX else s[:NOTE_MAX - 1].rstrip() + "…"


def operational(note: str) -> str:
    """`note` if it reads as operating information (hours, partial opening, access, a closure), else "". A note that only repeats the
    status word ("CLOSED") is dropped: the colour already says it."""
    if not note or _STATUS_ONLY.fullmatch(note.strip(" .!")):
        return ""
    clock = bool(_CLOCK.search(note))
    if len(note) > _BLURB_LEN and not clock:
        return ""
    return note if clock or _NOTE_WORDS.search(note) or _UPPER_TO.match(note) else ""      # "Upper American Flyer to High Point Bypass": open down to there


# the feed's own status wording that carries a note the plain status lacks (Mtn Powder: "Lower Open", "Open Ski & Ride School Only")
_RAW_NOTES = {"lower_open": "Lower section only", "upper_open": "Upper section only",
              "open_ski_school_only": "Open to ski school only", "open_ski_ride_school_only": "Open to ski and ride school only",
              "open_school_only": "Open to ski school only"}


def raw_note(raw) -> str:
    return _RAW_NOTES.get(re.sub(r"[^a-z]+", "_", str(raw or "").strip().lower()).strip("_"), "")


MTNFEED_CONFIG = "https://v4.mtnfeed.com/resorts/{path}.json"
MTNPOWDER_FEED = "https://mtnpowder.com/feed/v3.json"


def mtnpowder(path: str) -> Adapter:
    """Alterra resorts (Winter Park): the Mtn Powder feed behind the resort's lift-and-trail widget. The widget's public config
    (`v4.mtnfeed.com/resorts/<path>.json`) names the feed's resort ids and its read token; the token is fetched on every poll and
    never stored or logged."""
    def fetch(client) -> list[dict]:
        cfg = client.get_json(MTNFEED_CONFIG.format(path=path), None, "meta", f"terrain config {path}")
        feed = client.get_json(MTNPOWDER_FEED, {"bearer_token": cfg["bearerToken"], "resortId[]": list(cfg["resortIds"])},
                               "meta", f"terrain feed {path}")
        items = []
        for resort in feed["Resorts"]:
            for area in resort.get("MountainAreas", []):
                if _NOT_RUNS.search(str(area.get("Name", ""))):
                    continue                     # Steamboat lists "Boundary Access Gates", "Snowshoe Trails", "Activities"
                for t in area.get("Trails", []):
                    if str(t.get("TrailIcon", "")).lower() == "snowshoe":
                        continue
                    park = str(t.get("TrailIcon", "")).lower() == "park"
                    raw = t.get("StatusEnglish") or t.get("Status")
                    items.append({"kind": "trail", "name": t["Name"], "status": status_of(raw), "raw": raw,
                                  "difficulty": "park" if park else diff_of(t.get("Difficulty")),
                                  "groomed": str(t.get("Grooming", "")).lower() == "yes",
                                  "note": raw_note(raw) or operational(clean_note(_dashes(t.get("TrailSummary"))))})
                for lift in area.get("Lifts", []):
                    raw = lift.get("StatusEnglish") or lift.get("Status")
                    items.append({"kind": "lift", "name": lift["Name"], "status": status_of(raw), "raw": raw,
                                  "difficulty": None, "groomed": None, "note": raw_note(raw)})
        for resort in feed["Resorts"]:                # the resort's own snow report rides the same answer (no extra request)
            report = snowreport.parse(resort.get("SnowReport"))
            if report:
                items.append({"kind": "snow_report", "report": report})
                break
        return items
    return fetch


_NOT_RUNS = re.compile(r"\b(gates?|snowshoe\w*|uphill|nordic|activit\w*)\b", re.I)    # mtnpowder areas that are not lift-served runs
_POWDR_TRAIL_TYPES = {"alpine_trail", "terrain_park_trail"}       # not uphill routes, cross-country, hiking or bike trails


def _powdr_note(row: dict) -> str:
    return operational(clean_note(row.get("notes")))


def _dashes(v):
    """Mtn Powder writes "--" for "nothing"."""
    return "" if str(v or "").strip() in ("", "--") else v


def powdr(api: str) -> Adapter:
    """POWDR resorts (Copper): the Drupal API the resort's own trail report page reads (`<api>/dor/drupal/{trails,lifts}`)."""
    def fetch(client) -> list[dict]:
        items = []
        for t in client.get_json(api + "/dor/drupal/trails", None, "meta", f"terrain trails {api}"):
            if t.get("season") not in ("winter", "all") or not t.get("include", True) or t.get("type") not in _POWDR_TRAIL_TYPES:
                continue
            items.append({"kind": "trail", "name": t["name"], "status": status_of(t.get("status")), "raw": t.get("status"),
                          "difficulty": "park" if t.get("type") == "terrain_park_trail" else diff_of(t.get("difficulty")),
                          "groomed": t.get("groom_status") == "groomed", "note": _powdr_note(t)})
        for lift in client.get_json(api + "/dor/drupal/lifts", None, "meta", f"terrain lifts {api}"):
            if lift.get("season") in ("winter", "all"):
                items.append({"kind": "lift", "name": lift["name"], "status": status_of(lift.get("status")), "raw": lift.get("status"),
                              "difficulty": None, "groomed": None, "note": _powdr_note(lift)})
        return items
    return fetch


# feed kind -> adapter factory, given the resort's "feed" settings. Other kinds live in app/terrain_feeds/<kind>.py.
FEEDS: dict[str, Callable[[dict], Adapter]] = {
    "mtnpowder": lambda f: mtnpowder(f["path"]),
    "powdr": lambda f: powdr(f["api"]),
}


def make_adapter(feed: dict) -> Adapter:
    kind = str(feed.get("kind", ""))
    if kind in FEEDS:
        return FEEDS[kind](feed)
    if not re.fullmatch(r"[a-z][a-z0-9_]*", kind):
        raise ValueError(f"bad feed kind {kind!r}")
    return importlib.import_module(f"app.terrain_feeds.{kind}").adapter(feed)


def _broken(err: Exception) -> Adapter:
    def fetch(client):
        raise RuntimeError(f"feed not usable: {err}")
    return fetch


def _providers() -> dict[str, Adapter]:
    out = {}
    for rid in RESORT_IDS:
        try:
            out[rid] = make_adapter(load_config(rid)["feed"])
        except Exception as e:                       # one bad settings file must not stop the app or the other resorts
            out[rid] = _broken(e)
    return out


PROVIDERS: dict[str, Adapter] = _providers()


def clean_items(items: Iterable[dict]) -> list[dict]:
    """Validate/normalise whatever an adapter produced, dropping rows without a name or a known kind."""
    out = []
    for it in items:
        name = str(it.get("name", "")).strip()
        kind = it.get("kind")
        status = str(it.get("status", "")).lower()
        if not name or kind not in ("trail", "lift"):
            continue
        row = {"kind": kind, "name": name, "status": status if status in STATUSES else "closed",
               "difficulty": it.get("difficulty"), "groomed": it.get("groomed")}
        note = clean_note(it.get("note"))
        if note:
            row["note"] = note                         # only when there is one: resorts without notes store the same bytes as before
        out.append(row)
    return out


def poll(archive, client, rid: str, now: float | None = None) -> tuple[str, list[str]]:
    """One poll for one resort: fetch -> normalise -> store. Returns (outcome, feed wording we do not know). Keeps the last
    document if the fetch fails."""
    adapter = PROVIDERS.get(rid)
    if adapter is None:
        return "skipped", []
    raw_items = list(adapter(client))
    reports = [it["report"] for it in raw_items if it.get("kind") == "snow_report"]      # an adapter may add the resort's snow report
    raw_items = [it for it in raw_items if it.get("kind") != "snow_report"]
    unmapped = sorted({str(it["raw"]) for it in raw_items if it.get("raw") is not None and not classify(it["raw"])[1]})
    items = clean_items(raw_items)
    if not items:
        return "empty", unmapped      # a feed that returns nothing is treated as a failure: never replace good data with it
    now = time.time() if now is None else now
    live = lifts_live(now, resort_tz(rid))
    out, _, kept = _store(archive, rid, items, now, live)
    today, doc, summary = _record_day(archive, rid, items, now, live)    # every good poll, changed or not: each day gets its document
    try:                                          # the digest and the log are extras: their trouble never costs the status
        record_poll(archive, rid, kept, today, doc, summary, now)
    except Exception:
        pass
    if reports:                                   # after the terrain is safely stored: a snow-report problem never costs the status
        snowreport.store(archive, rid, reports[0], day_of(now, resort_tz(rid)), now)
    return out, unmapped


def update(archive, client, rid: str) -> str:
    return poll(archive, client, rid)[0]


def _poll_each(archive, client, rids, now: float | None = None) -> tuple[str, str]:
    """Poll these resorts; one failure never stops the others. Returns (status, detail) like the other steps."""
    got, errors, unmapped = {}, [], set()
    for rid in rids:
        try:
            got[rid], words = poll(archive, client, rid, now)
            unmapped.update(f"{rid}: {w!r}" for w in words)
        except Exception as e:                       # undocumented feeds change: report it, keep the last good document
            errors.append(f"{rid}: {type(e).__name__}: {str(e)[:100]}")
    detail = "; ".join([f"{k} {v}" for k, v in got.items()] + errors)
    if unmapped:                                     # wording the status table does not know: shown as closed until someone maps it
        detail += "; unmapped status wording (shown closed): " + ", ".join(sorted(unmapped))
    if errors or "empty" in got.values():
        return "error", detail
    return ("stored" if "stored" in got.values() else "have"), detail


def update_all(archive, client) -> tuple[str, str]:
    """Poll every resort now (a manual run, a full pass, the all-in-one app)."""
    return _poll_each(archive, client, RESORT_IDS)
