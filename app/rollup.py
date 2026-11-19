"""Daily rollups: a few numbers per resort per day that outlive the pruned forecast runs.

The hosted demo keeps only ~2 weeks of full ensemble runs (they are large), but the evolution of each resort's headline
forecast over a few months is small. For every local day we keep the LAST forecast state of that day (the newest run of
every model as of then, see History.states) and store, per resort and window, the same default-view numbers the outlook
shows: window snow total p10 / p50 / p90 / mean (inches) and the chance of a big window total.

    span "d5"    days 1-5 of that state
    span "full"  days 1 to the common horizon of that state

Rollups are idempotent: a day already summarised from the same state is skipped, a day whose newest state has changed
(later runs landed) is re-summarised. Run `compute` before `archive.prune` so runs are summarised before they go.
"""
from __future__ import annotations

from datetime import datetime
from zoneinfo import ZoneInfo

from .history import History
from .ingest import N_DAYS, TZ
from .resorts import RESORTS

# the defaults of the live outlook (app/main.py: threshold, tt, orog, weight, level)
THRESHOLD, TOTAL_THRESHOLD, OROG, WEIGHT, LEVEL = 3.0, 12.0, 1.0, "run", "mid"
SPANS = {"d5": 5, "full": N_DAYS}


def _local_day(ts: float) -> str:
    return datetime.fromtimestamp(ts, ZoneInfo(TZ)).date().isoformat()


def compute(history: History, archive=None, max_days: int | None = None) -> int:
    """Summarise every stored local day that is missing or out of date. Returns the number of rows written.
    `max_days` limits the work to the newest N days (None = all stored days)."""
    archive = archive or history.archive
    last_of_day: dict[str, dict] = {}
    for st in history.states():                   # oldest first, so the newest state of a day wins
        last_of_day[_local_day(st["t"])] = st
    have = archive.rollup_state_times()
    todo = [(d, st) for d, st in sorted(last_of_day.items()) if have.get(d) != st["t"]]
    if max_days:
        todo = todo[-max_days:]
    written = 0
    for day, st in todo:
        ds = history.dataset_for(st["models"], memoize=False)
        if ds is None or ds.horizon < 1:
            continue
        d1 = ds.dates[0]
        rows = []
        for rid in (r["id"] for r in RESORTS):
            for span, n in SPANS.items():
                if span != "full" and ds.horizon < n:
                    continue
                d2 = ds.dates[min(n, ds.horizon) - 1]
                s = history.window(ds, rid, d1, d2, THRESHOLD, TOTAL_THRESHOLD, OROG, WEIGHT, LEVEL, None)
                if s is None:
                    continue
                t = s["total"]
                rows.append({"day": day, "point_id": rid, "span": span, "state_t": st["t"], "init_utc": st["init"],
                             "horizon": ds.horizon, "n_members": s["n_members"], "p10": t["p10"], "p50": t["p50"],
                             "p90": t["p90"], "mean": t["mean"], "p_total_ge": s["p_total_ge"]})
        if rows:
            written += archive.rollup_put(rows)
    return written


def post_ingest(archive, history: History, retention_days: float = 0, rollup_days: float = 0) -> dict:
    """What every ingest pass ends with: summarise new days, then prune. -> {"rolled": n, "pruned": {...}}"""
    rolled = compute(history, archive)
    return {"rolled": rolled, "pruned": archive.prune(retention_days, rollup_days)}
