"""SNOTEL observations (NRCS AWDB REST API), stored once per station and day.

Nothing here is hard-coded to a station: the active Colorado SNOTEL list is fetched once, the nearest station to
each resort is chosen by distance and kept, and each completed day is downloaded once. The API shape below follows the
NRCS AWDB REST documentation; parsing is defensive and any mismatch shows up as a visible error, not a wrong number.

Elements: WTEQ snow water equivalent (in), SNWD snow depth (in), PREC precipitation accumulation since Oct 1 (in),
TMAX / TMIN air temperature (F).
"""
from __future__ import annotations

import math
import threading
import time
from datetime import date, datetime, timedelta, timezone

from .archive import Archive
from .fetch import Client, FetchError
from .resorts import RESORTS

BASES = ["https://wcc.sc.egov.usda.gov/awdbRestApi/services/v1"]
ELEMENTS = "WTEQ,SNWD,PREC,TMAX,TMIN"
MAX_KM = 40.0                       # a station farther than this is not used for a resort
POLL_S = 6 * 3600
TZ = "America/Denver"
SNOTEL_STATES = {"AK", "AZ", "CA", "CO", "ID", "MT", "NM", "NV", "OR", "SD", "UT", "WA", "WY"}     # the states NRCS runs SNOTEL in


def local_today(now: datetime | None = None) -> date:
    now = now or datetime.now(timezone.utc)
    try:
        from zoneinfo import ZoneInfo
        return now.astimezone(ZoneInfo(TZ)).date()
    except Exception:
        return (now - timedelta(hours=7)).date()


def local_midnight_ts(day: date) -> float:
    """Unix time of 00:00 local (Mountain) on `day`."""
    try:
        from zoneinfo import ZoneInfo
        return datetime(day.year, day.month, day.day, tzinfo=ZoneInfo(TZ)).timestamp()
    except Exception:
        return datetime(day.year, day.month, day.day, tzinfo=timezone(timedelta(hours=-7))).timestamp()


def water_year_start(today: date) -> date:
    return date(today.year if today.month >= 10 else today.year - 1, 10, 1)


def km_between(lat1, lon1, lat2, lon2) -> float:
    return math.hypot((lat1 - lat2) * 111.2, (lon1 - lon2) * 111.32 * math.cos(math.radians((lat1 + lat2) / 2)))


def parse_stations(payload) -> list[dict]:
    out = []
    for s in payload or []:
        try:
            out.append({"triplet": s["stationTriplet"], "name": str(s.get("name", s["stationTriplet"])).title(),
                        "lat": float(s["latitude"]), "lon": float(s["longitude"]), "elev_ft": float(s.get("elevation", 0))})
        except (KeyError, TypeError, ValueError):
            continue
    return out


def parse_data(payload) -> dict[str, dict[str, dict[str, float]]]:
    """-> {triplet: {date: {element: value}}}"""
    out: dict = {}
    for st in payload or []:
        trip = st.get("stationTriplet")
        for block in st.get("data") or []:
            el = (block.get("stationElement") or {}).get("elementCode")
            for v in block.get("values") or []:
                d, val = v.get("date"), v.get("value")
                if trip and el and d and val is not None:
                    try:
                        out.setdefault(trip, {}).setdefault(str(d)[:10], {})[el] = float(val)
                    except (TypeError, ValueError):
                        pass
    return out


def assign_stations(stations: list[dict], resorts: list[dict] | None = None) -> dict[str, dict]:
    """Nearest station to each resort within MAX_KM."""
    out = {}
    for r in (resorts if resorts is not None else RESORTS):
        best = min(stations, key=lambda s: km_between(r["lat"], r["lon"], s["lat"], s["lon"]), default=None)
        if best is None:
            continue
        km = km_between(r["lat"], r["lon"], best["lat"], best["lon"])
        if km <= MAX_KM:
            out[r["id"]] = {**best, "km": round(km, 1)}
    return out


class Snotel:
    def __init__(self, archive: Archive, client: Client, poll_s: float = POLL_S, extra: list[str] | None = None):
        """`extra`: station triplets to download as well as each resort's nearest (the verification stations, app/stations.py)."""
        self.archive, self.client, self.poll_s = archive, client, poll_s
        self.extra = sorted(set(extra or ()))
        self.last_ok: float | None = None
        self.last_error: str | None = None
        self.next_try: float | None = None
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    # ---- stations ----
    def assignment(self) -> dict[str, dict]:
        return self.archive.kv_get("snotel_assign") or {}

    def ensure_stations(self) -> dict[str, dict]:
        got = self.assignment()
        tried = set(self.archive.kv_get("snotel_tried") or [])
        gauged = [r for r in RESORTS if r.get("state", "CO") in SNOTEL_STATES]      # there are no SNOTEL gauges in New England
        todo = [r for r in gauged if r["id"] not in got and r["id"] not in tried]      # resorts added since the last assignment
        if got and not todo:
            return got
        todo = todo or gauged
        last = None
        for base in BASES:
            try:
                st = []
                for state in sorted({r.get("state", "CO") for r in todo}):
                    data = self.client.get_json(base + "/stations", {"networkCodes": "SNTL", "stateCodes": state, "activeOnly": "true"},
                                                "snotel", f"station list {state}")
                    st += [s for s in parse_stations(data) if s["triplet"].split(":")[1] == state]
                if not st:
                    raise FetchError("station list had no usable rows")
                new = assign_stations(st, todo)
                self.archive.kv_set("snotel_tried", sorted(tried | {r["id"] for r in todo}))      # a resort with no station nearby is not asked about again
                if new or got:
                    got = {**got, **new}
                    self.archive.kv_set("snotel_assign", got)
                    return got
                raise FetchError("no station within reach of any resort")
            except FetchError as e:
                last = e
        raise last or FetchError("no SNOTEL host")

    # ---- observations ----
    def update(self, today: date | None = None) -> int:
        """Download every completed day not yet requested. Each station records how far it has been fetched, so a day is
        requested once even if the station never reported it. Returns rows added."""
        today = today or local_today()
        assign = self.ensure_stations()
        first, last = water_year_start(today), today - timedelta(days=1)
        added = 0
        for trip in sorted({a["triplet"] for a in assign.values()} | set(self.extra)):
            through = self.archive.kv_get(f"snotel_through:{trip}")
            begin = date.fromisoformat(through) + timedelta(days=1) if through else first
            begin = max(begin, first)
            if begin > last:
                continue
            payload = self.client.get_json(BASES[0] + "/data", {
                "stationTriplets": trip, "elements": ELEMENTS, "duration": "DAILY", "periodRef": "END",
                "beginDate": begin.isoformat(), "endDate": last.isoformat(), "centralTendencyType": "NONE",
                "returnFlags": "false", "returnOriginalValues": "false", "returnSuspectData": "false"}, "snotel", trip)
            if not isinstance(payload, list):
                raise FetchError(f"{trip}: unexpected response shape ({type(payload).__name__})")
            parsed = parse_data(payload)
            rows = [(trip, d, el, v) for d, els in parsed.get(trip, {}).items() if d <= last.isoformat() for el, v in els.items()]
            if payload and not rows:
                raise FetchError(f"{trip}: response had no readable values")
            added += self.archive.obs_put(rows)
            self.archive.kv_set(f"snotel_through:{trip}", last.isoformat())
        return added

    def check_once(self) -> None:
        try:
            self.update()
            self.last_ok, self.last_error = time.time(), None
        except Exception as e:
            self.last_error = f"{type(e).__name__}: {e}"[:200]

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._loop, daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()

    def _loop(self) -> None:
        while not self._stop.is_set():
            self.check_once()
            retry = self.poll_s if self.last_error is None else 1800     # retry sooner while the host is failing
            self.next_try = time.time() + retry
            self._stop.wait(retry)

    # ---- readouts ----
    def observed(self, rid: str, days: int = 30, today: date | None = None) -> dict:
        a = self.assignment().get(rid)
        if not a:
            return {"station": None, "days": [], "season": None}
        today = today or local_today()
        series = self.archive.obs_series(a["triplet"], (today - timedelta(days=days + 1)).isoformat())
        ds = sorted(series)
        rows, prev = [], None
        for d in ds:
            v = series[d]
            row = {"date": d, "snwd": v.get("SNWD"), "wteq": v.get("WTEQ"), "tmax": v.get("TMAX"), "tmin": v.get("TMIN"),
                   "prec_day": None, "swe_day": None, "depth_day": None}
            if prev and (date.fromisoformat(d) - date.fromisoformat(prev[0])).days == 1:
                pv = prev[1]
                if v.get("PREC") is not None and pv.get("PREC") is not None:
                    row["prec_day"] = round(max(0.0, v["PREC"] - pv["PREC"]), 2)
                if v.get("WTEQ") is not None and pv.get("WTEQ") is not None:
                    row["swe_day"] = round(v["WTEQ"] - pv["WTEQ"], 2)
                if v.get("SNWD") is not None and pv.get("SNWD") is not None:
                    row["depth_day"] = round(v["SNWD"] - pv["SNWD"], 1)
            prev = (d, v)
            rows.append(row)
        rows = rows[-days:]
        last = series[ds[-1]] if ds else {}
        return {"station": a, "days": rows, "latest": {"date": ds[-1] if ds else None, "snwd": last.get("SNWD"),
                                                       "wteq": last.get("WTEQ"), "prec_wy": last.get("PREC")}}
