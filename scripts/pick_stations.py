"""Pick the SNOTEL stations that get their own forecast point for model verification (app/stations.py).

    python scripts/pick_stations.py > app/stations_data.json     (needs the network; run rarely)

For every resort: the nearest active SNTL stations within MAX_KM that reported daily precipitation (PREC) on most of the last
RECENT_DAYS days, nearest first. The result is committed, so tests and the ingest job never depend on the station list API.
"""
from __future__ import annotations

import json
import sys
import urllib.parse
import urllib.request
from datetime import date, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.resorts import RESORTS                              # noqa: E402
from app.snotel import BASES, km_between, parse_stations    # noqa: E402

MAX_KM = 60.0
KEEP = 3
CANDIDATES = 8
RECENT_DAYS = 21
MIN_REPORTING = 0.8


def get(path: str, params: dict):
    url = f"{BASES[0]}{path}?{urllib.parse.urlencode(params)}"
    req = urllib.request.Request(url, headers={"User-Agent": "snow-outlook-station-picker"})
    with urllib.request.urlopen(req, timeout=60) as r:
        return json.load(r)


def main() -> None:
    states = sorted({r.get("state", "CO") for r in RESORTS})
    stations = []
    for st in states:
        got = parse_stations(get("/stations", {"networkCodes": "SNTL", "stateCodes": st, "activeOnly": "true"}))
        stations += [s for s in got if s["triplet"].split(":")[1] == st]
    near: dict[str, list[dict]] = {}
    for r in RESORTS:
        ranked = sorted(({**s, "km": km_between(r["lat"], r["lon"], s["lat"], s["lon"])} for s in stations), key=lambda s: s["km"])
        near[r["id"]] = [s for s in ranked[:CANDIDATES] if s["km"] <= MAX_KM]
    wanted = sorted({s["triplet"] for lst in near.values() for s in lst})
    end = date.today() - timedelta(days=1)
    begin = end - timedelta(days=RECENT_DAYS - 1)
    have: dict[str, int] = {}
    for i in range(0, len(wanted), 25):
        data = get("/data", {"stationTriplets": ",".join(wanted[i:i + 25]), "elements": "PREC", "duration": "DAILY", "periodRef": "END",
                             "beginDate": begin.isoformat(), "endDate": end.isoformat(), "centralTendencyType": "NONE"})
        for s in data:
            n = sum(len([v for v in b.get("values") or [] if v.get("value") is not None]) for b in s.get("data") or [])
            have[s["stationTriplet"]] = n
    out = []
    for r in RESORTS:
        ok = [s for s in near[r["id"]] if have.get(s["triplet"], 0) >= MIN_REPORTING * RECENT_DAYS][:KEEP]
        for rank, s in enumerate(ok, 1):
            out.append({"triplet": s["triplet"], "name": s["name"], "lat": round(s["lat"], 4), "lon": round(s["lon"], 4),
                        "elev_m": round(s["elev_ft"] * 0.3048), "resort": r["id"], "rank": rank, "km": round(s["km"], 1)})
    json.dump(out, sys.stdout, indent=1)
    print()
    short = [r["id"] for r in RESORTS if sum(1 for o in out if o["resort"] == r["id"]) < KEEP]
    if short:
        print("fewer than %d stations for: %s" % (KEEP, ", ".join(short)), file=sys.stderr)


if __name__ == "__main__":
    main()
