"""Run-over-run forecast change, computed from the archive.

Runs are compared on ABSOLUTE calendar dates. A run archived yesterday numbers its days from
yesterday, so "days 1..7" of two runs are different dates; here a window is always a pair of
dates, and a run only counts if it fully covers every date in it (same common-horizon rule as the
live view, so each comparison uses a constant set of members and days).

A "state" is the newest stored run of every model as of the moment a run landed. Day-over-day compares
the newest run of each model with the run of the same model 24 h earlier, so both sides use the same models.
"""
from __future__ import annotations

import threading
from collections import OrderedDict
from datetime import date

from . import stats
from .archive import Archive
from .ingest import MODEL_NAME, MODELS
from .resorts import RESORTS
from .derive import load_rows
from .service import Dataset, pick, stitch


_RESORT_IDS = frozenset(r["id"] for r in RESORTS)      # the history views only ever ask about resorts, never the extra map points


def _lite(s: dict) -> dict:
    return {"p10": s["total"]["p10"], "p50": s["total"]["p50"], "p90": s["total"]["p90"], "mean": s["total"]["mean"],
            "p_total_ge": s["p_total_ge"], "p_any_ge": s["p_any_ge"], "n": s["n_members"]}


class History:
    # What the memo may hold, counted in resorts-per-dataset (a dataset of all 16 resorts costs 16, one resort costs 1). This is the
    # most the old all-resorts memo reached (40 states x 16 resorts), so asking for single resorts can never use more memory than before.
    MEMO_MAX_LOCS = 40 * len(_RESORT_IDS)

    def __init__(self, archive: Archive):
        self.archive = archive
        self._memo: OrderedDict[tuple, Dataset | None] = OrderedDict()      # least recently used first
        self._lock = threading.Lock()

    @staticmethod
    def _scope(only) -> frozenset | None:
        """None means every resort. Asking for all of them by name is the same thing, so both share one memo entry."""
        if only is None:
            return None
        ids = frozenset(only) & _RESORT_IDS
        return None if ids >= _RESORT_IDS else ids

    # ---- what is stored ----
    def states(self) -> list[dict]:
        """Forecast states over time, oldest first. A state is the newest stored run of every model as of the moment
        a run landed, kept only when both core models are present.
        {"t": fetched_at, "init": newest init, "models": {model_id: run_key}}"""
        events = []
        for m in MODELS:
            for r in self.archive.runs(m["id"]):
                events.append((r["fetched_at"], m["id"], r["run_key"], r["init_utc"]))
        events.sort()
        core = {m["id"] for m in MODELS if m["core"]}
        latest: dict[str, tuple] = {}
        out, last_models = [], None
        i = 0
        while i < len(events):
            j = i
            while j < len(events) and events[j][0] - events[i][0] < 600:   # runs fetched in one burst are one event
                j += 1
            for _, mid, rk, init in events[i:j]:
                latest[mid] = (rk, init)
            if core <= set(latest):
                ms = {mid: v[0] for mid, v in latest.items()}
                if ms != last_models:
                    out.append({"t": events[j - 1][0], "init": max(v[1] for v in latest.values()), "models": ms})
                    last_models = ms
            i = j
        return out

    def dataset_for(self, models: dict[str, str], memoize: bool = True, only=None) -> Dataset | None:
        """Compact dataset (no hourly arrays, resorts only) for one run per model. Archive rows never change, so an entry stays valid;
        the memo is bounded (MEMO_MAX_LOCS) and drops the least recently used. (Pass memoize=False for a one-off pass over many old
        states, e.g. the rollup backfill.)
        `only` is the resort ids the caller will read (None = all). A view of one resort reads and decodes just that resort's
        payloads instead of every resort's, and is served from a full dataset when one is already in memory."""
        runs_key = tuple(sorted(models.items()))
        scope = self._scope(only)
        key = (runs_key, scope)
        with self._lock:
            for k in ((key, (runs_key, None)) if scope is not None else (key,)):     # a full dataset answers any resort
                if k in self._memo:
                    self._memo.move_to_end(k)
                    return self._memo[k]
        wanted = _RESORT_IDS if scope is None else scope
        # Always ask the archive for every resort of a run, not just the wanted ones: the archive keeps what it reads in a shared memo
        # (and on disk), so the next state, the next resort and the next caller read it from there. Only the snow arrays of the derived
        # rows are read (the history views need nothing else, which is about a fifth of a row); a point with no row is derived from its
        # payload, so a run the data job has not processed yet still shows.
        rows = load_rows(self.archive, dict(models), _RESORT_IDS, full=False)
        ds = stitch(rows, {mid: {"key": rk} for mid, rk in models.items()}, full=False, only=wanted)
        if memoize:
            with self._lock:
                self._memo[key] = ds
                self._memo.move_to_end(key)
                while len(self._memo) > 1 and sum(len(k[1] or _RESORT_IDS) for k in self._memo) > self.MEMO_MAX_LOCS:
                    self._memo.popitem(last=False)
        return ds

    # ---- windows by absolute date ----
    @staticmethod
    def _idx(ds: Dataset, d1: date, d2: date):
        """1-based (start, end) of the dates d1..d2 inside ds, or None if the run does not fully cover them."""
        if d1 not in ds.dates or d2 not in ds.dates:
            return None
        a, b = ds.dates.index(d1) + 1, ds.dates.index(d2) + 1
        return (a, b) if b <= ds.horizon and a <= b else None

    def window(self, ds: Dataset, lid: str, d1: date, d2: date, threshold: float, tt: float, orog: float, weight: str,
               level: str = "mid", models=None):
        ix = self._idx(ds, d1, d2)
        rd = ds.locs.get(lid)
        if ix is None or rd is None:
            return None
        snow, idx = pick(rd, level, models)
        if not len(idx):
            return None
        return stats.summarize(snow, idx, ds.horizon, ix[0], ix[1], threshold, orog, weight, tt)

    # ---- day over day ----
    def previous_models(self, cur: dict[str, dict], hours: int = 24):
        """(current run keys, run keys `hours` earlier) for the models that have both, else None."""
        by_model = {m["id"]: self.archive.runs(m["id"]) for m in MODELS}
        now_keys, prev_keys = {}, {}
        for mid, info in cur.items():
            want = info["init_utc"] - hours * 3600
            prev = [r for r in by_model.get(mid, []) if r["init_utc"] == want]      # GFS can hold two keys for one cycle
            if prev:
                now_keys[mid], prev_keys[mid] = info["key"], max(prev, key=lambda r: r["fetched_at"])["run_key"]
        return (now_keys, prev_keys) if now_keys else None

    def day_over_day(self, live: Dataset, loc_ids: list[str], start: int, end: int, threshold: float, tt: float,
                     orog: float, weight: str, hours: int = 24, level: str = "mid", models=None) -> dict:
        """-> {"available": bool, "window": [d1, d2], "models": [...], "prev_init": unix, "by_loc": {id: {...}}}"""
        pm = self.previous_models(live.runs, hours)
        if not pm:
            return {"available": False, "reason": "no run stored from 24 hours earlier", "by_loc": {}}
        now_keys, prev_keys = pm
        cur, prev = self.dataset_for(now_keys, only=loc_ids), self.dataset_for(prev_keys, only=loc_ids)
        if cur is None or prev is None:
            return {"available": False, "reason": "run not usable", "by_loc": {}}
        d1 = live.dates[max(1, start) - 1]
        d2 = live.dates[min(end, live.horizon, len(live.dates)) - 1]
        d2 = min(d2, prev.dates[prev.horizon - 1] if prev.horizon else d1, cur.dates[cur.horizon - 1] if cur.horizon else d1)
        if d2 < d1:
            return {"available": False, "reason": "windows do not overlap", "by_loc": {}}
        out = {}
        for lid in loc_ids:
            a = self.window(cur, lid, d1, d2, threshold, tt, orog, weight, level, models)
            b = self.window(prev, lid, d1, d2, threshold, tt, orog, weight, level, models)
            if a is None or b is None:
                continue
            la, lb = _lite(a), _lite(b)
            d = {k: (None if la[k] is None or lb[k] is None else round(la[k] - lb[k], 4)) for k in ("p50", "mean", "p_total_ge", "p_any_ge")}
            out[lid] = {"now": la, "before": lb, "delta": d}
        init = live.runs[next(iter(now_keys))]["init_utc"]
        return {"available": True, "window": [d1.isoformat(), d2.isoformat()], "models": [MODEL_NAME[m] for m in now_keys],
                "hours": hours, "now_init": init, "prev_init": init - hours * 3600, "by_loc": out}

    # ---- evolution over stored states ----
    def series(self, live: Dataset, lid: str, start: int, end: int, threshold: float, tt: float, orog: float,
               weight: str, limit: int = 40, level: str = "mid", models=None, only=None) -> dict:
        """Window total and per-date mean for every stored state, on the live view's dates. The model set is the one in the
        newest state; older states that lack any of those models are skipped, so every point has the same models.
        Only this resort's payloads are read per state. A caller that asks about every resort in turn (the Changes page) passes
        `only=` all of them, so each state is built once and shared instead of once per resort."""
        d1 = live.dates[max(1, start) - 1]
        d2 = live.dates[min(end, live.horizon, len(live.dates)) - 1]
        dates = [d for d in live.dates if d1 <= d <= d2]
        states = self.states()
        newest = set(states[-1]["models"]) if states else set()
        use = [{**st, "models": {m: k for m, k in st["models"].items() if m in newest}} for st in states if newest <= set(st["models"])]
        seen, uniq = set(), []
        for st in use:                                       # states that differ only in an unused model collapse
            key = tuple(sorted(st["models"].items()))
            if key not in seen:
                seen.add(key)
                uniq.append(st)
        rows = []
        for st in uniq[-limit:]:
            ds = self.dataset_for(st["models"], only=(lid,) if only is None else only)
            if ds is None:
                continue
            s = self.window(ds, lid, d1, d2, threshold, tt, orog, weight, level, models)
            entry = {"t": st["t"], "init": st["init"], "models": [MODEL_NAME[m] for m in st["models"]], "total": None,
                     "daily": [None] * len(dates)}
            if s is not None:
                entry["total"] = _lite(s)
            rd = ds.locs.get(lid)
            if rd is not None:
                snow, idx = pick(rd, level, models)
                if len(idx):
                    w = stats.weights(idx, weight)
                    for j, d in enumerate(dates):
                        if d in ds.dates and ds.dates.index(d) < ds.horizon:
                            entry["daily"][j] = stats._clean(stats.wmean(snow[:, ds.dates.index(d)] * orog, w))
            rows.append(entry)
        return {"window": [d1.isoformat(), d2.isoformat()], "dates": [d.isoformat() for d in dates], "cycles": rows,
                "stored": len(states)}
