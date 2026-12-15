"""Audit: runs a resort's feed lists in sections that the map draws as ONE name (Winter Park's "Village Way - Bowl" ...).

Read-only. Fetches each resort's live status feed through its adapter (into a throw-away database), resolves every row the way
`terrain.build_view` does and prints, per resort:

  * every map name that two or more feed rows land on, with each row's status and how many pieces the map has for that name,
    marked DIFFER when the rows disagree right now (the map then shows the wrong status on part of the run) and "set up" when
    app/terrain_data/<id>_sections.json already covers every row,
  * for such a run that OSM draws as ONE line, the junctions along it (where another trail or a lift joins or crosses, as a
    fraction of its length and the nearest vertex index), the candidates for a `cuts` entry, and the elevation of its two ends
    (so the Upper section is known),
  * the rows that matched by spelling only ("fuzzy"): a different run lit by mistake shows up here.

    python scripts/section_audit.py                 # every resort
    python scripts/section_audit.py copper vail     # some
    python scripts/section_audit.py --differ        # only the runs whose rows disagree now

Run it when a resort is added or a feed changes; the fix is described in .claude/skills/terrain-resort/SKILL.md (step 3).
"""
from __future__ import annotations

import collections
import difflib
import io
import math
import sys
import tempfile
from functools import lru_cache
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from app import terrain  # noqa: E402


def metres(coords, lat0: float):
    c = np.asarray(coords, float)
    return np.c_[c[:, 0] * math.cos(math.radians(lat0)), c[:, 1]] * 111000.0


def resolve(items, names, aliases):
    """feed row -> (map name or None, how); the same order as build_view: exact, alias, fuzzy (a null alias blocks fuzzy)."""
    out = {}
    for it in items:
        key, kind = terrain.norm(it["name"]), it["kind"]
        target, how = None, None
        if key in names[kind]:
            target, how = key, "exact"
        elif aliases.get(key) in names[kind]:
            target, how = aliases[key], "alias"
        else:
            via = aliases.get(key)
            close = via and difflib.get_close_matches(via, names[kind], n=1, cutoff=terrain.FUZZY_CUTOFF)
            if close:
                target, how = close[0], "alias"
            elif not (key in aliases and aliases[key] is None):
                close = difflib.get_close_matches(key, names[kind], n=1, cutoff=terrain.FUZZY_CUTOFF)
                if close:
                    target, how = close[0], "fuzzy"
        out[(kind, it["name"])] = (target, how)
    return out


@lru_cache(maxsize=None)
def _tile(rid: str, z: int, x: int, y: int):
    from PIL import Image
    p = ROOT / "static" / "data" / "terrain" / "dem" / rid / str(z) / str(x) / f"{y}.png"
    if not p.exists():
        return None
    a = np.asarray(Image.open(p).convert("RGB"), float)
    return a[..., 0] * 256.0 + a[..., 1] + a[..., 2] / 256.0 - 32768.0


def elevation(rid: str, lon: float, lat: float):
    """Metres above sea level from the resort's own elevation tiles (z14 first), or None where there are none."""
    for z in (14, 13, 12, 11, 10, 9):
        n = 2 ** z
        fx = (lon + 180.0) / 360.0 * n
        fy = (1 - math.asinh(math.tan(math.radians(lat))) / math.pi) / 2 * n
        t = _tile(rid, z, int(fx), int(fy))
        if t is not None:
            return float(t[min(255, int((fy % 1) * 256)), min(255, int((fx % 1) * 256))])
    return None


def junctions(rid: str, way, others):
    """[(fraction along the line, nearest vertex index, what meets it)] for lines that share a vertex with `way`, end on it or
    cross it, away from its two ends. Sorted along the line."""
    coords = way["geometry"]["coordinates"]
    lat0 = coords[0][1]
    P = metres(coords, lat0)
    seg = np.r_[0, np.cumsum(np.linalg.norm(np.diff(P, axis=0), axis=1))]
    total = seg[-1] or 1.0
    found = {}

    def add(j, name, how):
        if 0.04 * total < seg[j] < 0.96 * total:
            found.setdefault((round(seg[j] / total, 2), j), set()).add(f"{name}{how}")

    for f in others:
        if f["geometry"]["type"] != "LineString":
            continue
        name = (f["properties"].get("name") or ("lift" if f["properties"]["kind"] == "lift" else "unnamed trail"))             + (" [LIFT]" if f["properties"]["kind"] == "lift" else "")
        Q = metres(f["geometry"]["coordinates"], lat0)
        for qi in range(len(Q)):
            d = np.linalg.norm(P - Q[qi], axis=1)
            j = int(d.argmin())
            if d[j] < (6 if qi in (0, len(Q) - 1) else 2):
                add(j, name, "" if qi in (0, len(Q) - 1) else " (shares)")
        # crossings with no shared vertex
        for i in range(len(P) - 1):
            a, b = P[i], P[i + 1]
            for k in range(len(Q) - 1):
                c, d_ = Q[k], Q[k + 1]
                r, s = b - a, d_ - c
                den = r[0] * s[1] - r[1] * s[0]
                if abs(den) < 1e-9:
                    continue
                t = ((c[0] - a[0]) * s[1] - (c[1] - a[1]) * s[0]) / den
                u = ((c[0] - a[0]) * r[1] - (c[1] - a[1]) * r[0]) / den
                if 0 <= t <= 1 and 0 <= u <= 1:
                    add(i if t < 0.5 else i + 1, name, " (crosses)")
    return [(fr, j, sorted(v)) for (fr, j), v in sorted(found.items())]


def audit(rid: str, items, only_differ: bool) -> None:
    geo, labels = terrain.load_geo(rid), terrain.load_labels(rid)
    sec = terrain.load_sections(rid)
    aliases = terrain.load_aliases(rid)
    for part in ("ways", "labels"):
        if part == "ways":
            if not geo:
                continue
            feats = [(f["properties"]["id"], f["properties"].get("name", ""), f["properties"]["kind"]) for f in geo["features"]]
        else:
            if not labels:
                continue
            feats = [(l["id"], l["text"], l["kind"]) for l in labels["labels"]]
        names = {"trail": set(), "lift": set()}
        pieces = collections.Counter()
        for _i, n, k in feats:
            if terrain.norm(n):
                names[k].add(terrain.norm(n))
                pieces[(k, terrain.norm(n))] += 1
        todo = [it for it in items if terrain.skey(it["name"]) not in sec[part]]
        res = resolve(todo, names, aliases)
        by = collections.defaultdict(list)
        for it in todo:
            target, how = res[(it["kind"], it["name"])]
            if target:
                by[(it["kind"], target)].append((it["name"], it["status"], how))
        for (kind, target), rows in sorted(by.items(), key=lambda kv: kv[0][1]):
            if len(rows) < 2:
                continue
            differ = len({s for _, s, _ in rows}) > 1
            if only_differ and not differ:
                continue
            n = pieces[(kind, target)]
            print(f"{rid} [{part}] {kind} '{target}': {len(rows)} rows on {n} map piece{'s' if n != 1 else ''}"
                  f"{'   ** DIFFER **' if differ else ''}")
            for name, status, how in rows:
                print(f"      {status:9s} {how:6s} {name}")
            if part == "ways" and n > 1 and kind == "trail":
                ps = [f for f in geo["features"] if f["properties"]["kind"] == kind
                      and terrain.norm(f["properties"].get("name", "")) == target and f["geometry"]["type"] == "LineString"]
                info = []
                for f in ps:
                    c = f["geometry"]["coordinates"]
                    ln = float(np.linalg.norm(np.diff(metres(c, c[0][1]), axis=0), axis=1).sum())
                    info.append((elevation(rid, *c[0]) or 0, elevation(rid, *c[-1]) or 0, ln, f["properties"]["id"], c))
                info.sort(key=lambda t: -t[0])                 # high end first: the Upper section
                tot = sum(t[2] for t in info) or 1.0
                run = 0.0
                for hi, lo, ln, fid, c in info:
                    print(f"      piece {fid}: {ln:5.0f} m, {hi:6.1f} -> {lo:6.1f} m, from {run / tot:.2f} to {(run + ln) / tot:.2f} of the run "
                          f"(starts {c[0][1]:.4f},{c[0][0]:.4f})")
                    run += ln
            if part == "ways" and n == 1 and kind == "trail":
                way = next(f for f in geo["features"] if f["properties"]["kind"] == kind
                           and terrain.norm(f["properties"].get("name", "")) == target)
                c = way["geometry"]["coordinates"]
                e0, e1 = elevation(rid, *c[0]), elevation(rid, *c[-1])
                print(f"      one OSM line, id {way['properties']['id']}, {len(c)} vertices, ends at {e0} m (start) and {e1} m (end)")
                for fr, j, what in junctions(rid, way, [f for f in geo["features"] if f is not way])[:14]:
                    print(f"         cut candidate: {fr:.2f} of the way, vertex {j}: {', '.join(what)[:90]}")
    if geo:
        fz = [(it["name"], res_[0]) for it in items for res_ in [resolve([it], _names(geo), aliases)[(it["kind"], it["name"])]]
              if res_[1] == "fuzzy" and terrain.skey(it["name"]) not in sec["ways"]]
        if fz and not only_differ:
            print(f"{rid} fuzzy matches (check each is the same run): " + "; ".join(f"{a} ~ {b}" for a, b in fz))


def _names(geo):
    names = {"trail": set(), "lift": set()}
    for f in geo["features"]:
        n = terrain.norm(f["properties"].get("name", ""))
        if n:
            names[f["properties"]["kind"]].add(n)
    return names


def main(argv: list[str]) -> int:
    only_differ = "--differ" in argv
    ids = [a for a in argv if not a.startswith("--")] or list(terrain.RESORT_IDS)
    from app.archive import Archive
    from app.fetch import Client
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        archive = Archive(Path(tmp) / "audit.db")
        client = Client(archive)
        for rid in ids:
            if rid not in terrain.RESORT_IDS:
                print(f"unknown resort {rid!r}")
                return 2
            try:
                items = terrain.clean_items(terrain.make_adapter(terrain.load_config(rid)["feed"])(client))
            except Exception as e:                       # noqa: BLE001: one resort's feed being down must not stop the audit
                print(f"{rid}: feed failed: {type(e).__name__}: {str(e)[:100]}")
                continue
            audit(rid, items, only_differ)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
