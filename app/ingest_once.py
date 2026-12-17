"""One ingest pass, then exit: the job a scheduler (GitHub Actions cron, cron, systemd timer) runs instead of the web app's threads.

    python -m app.ingest_once                      every step
    python -m app.ingest_once --fast               every step except pattern and terrain (the weather job, ingest.yml)
    python -m app.ingest_once --only pattern       just the named steps (comma separated)
    python -m app.ingest_once --only terrain      just terrain (terrain.yml: every run polls; lifts only inside lift hours, see app/terrain.py)
    python -m app.ingest_once --lenient            only forecast / housekeeping failures make the exit code non-zero
    python -m app.ingest_once --summary FILE       also append a markdown table of the results (GitHub: $GITHUB_STEP_SUMMARY)

Steps (each is the same single pass the background thread would do; each stores a run only if it is not stored yet,
so running this twice in a row does almost nothing the second time):
    forecast       new ensemble runs from Open-Meteo                       -> archive
    hrrr           HRRR 48 h snowfall at every point                       -> archive
    snotel         completed SNOTEL days                                    -> archive
    derive         per-point forecast arrays of any stored run that lacks them (new runs get them when fetched) -> archive
    aggregate      the default-view answers (outlook, resorts, changes, map) for the newest runs, stored for the site to serve -> archive
    verify         per-model station forecast snapshots + performance scores -> archive
    terrain        open/closed trails and lifts at the Terrain page's resorts  -> archive (own workflow: not in --fast)
    terrain_gaps   BY HAND ONLY (--only): a day the terrain poll missed gets a record copied from the nearest polled day -> archive
    radar         model radar frames when a newer HRRR/GFS run exists     -> storage
    pattern        a GEFS pressure-pattern cycle                            -> storage
    housekeeping   daily rollups, then prune old runs (SNOW_RETENTION_DAYS) -> archive

Uses SNOW_DB_URL / SNOW_STORAGE / SNOW_R2_* / SNOW_SUPABASE_* like the app. One step failing never skips the rest. Exit code: 0 all fine,
1 a step failed, 2 not allowed to run here. A forecast service rate limit is not a failure ("limited"), and its cooldown is saved in
the archive so the next run (a fresh process) does not hammer the service again.
"""
from __future__ import annotations

import argparse
import sys
import time

from .config import settings as default_settings

NL = "\n"

STEPS = ("forecast", "hrrr", "snotel", "derive", "aggregate", "verify", "terrain", "radar", "pattern", "housekeeping")
# Run by hand only (`--only`): never part of a default or --fast pass.
MANUAL = ("terrain_gaps",)
# The weather job. Terrain is left out on purpose: it has its own schedule (terrain.yml) tied to each resort's local clock.
FAST = ("forecast", "hrrr", "snotel", "derive", "aggregate", "verify", "radar", "housekeeping")
CRITICAL = ("forecast", "derive", "aggregate", "housekeeping")              # --lenient: other steps may fail without failing the job
COOLDOWN_KEY = "rate_limit_until"


class Parts:
    """The pollers, built on first use (the pattern-only job never opens the radar store, and so on)."""

    def __init__(self, settings):
        self.s = settings
        self._made: dict = {}

    def _get(self, name, make):
        if name not in self._made:
            self._made[name] = make()
        return self._made[name]

    @property
    def archive(self):
        from .archive import open_archive
        return self._get("archive", lambda: open_archive(self.s))

    @property
    def client(self):
        from .fetch import Client
        return self._get("client", lambda: Client(self.archive))

    @property
    def terrain_client(self):
        """Its own client: a resort's 429 must not put the Open-Meteo forecast fetches into cooldown (they share `blocked_until`)."""
        from .fetch import Client
        return self._get("terrain_client", lambda: Client(self.archive))

    @property
    def stations(self) -> list[dict]:
        """The SNOTEL verification stations (each is also a forecast point); empty when SNOW_VERIFY_STATIONS_PER_RESORT=0."""
        from .stations import station_points
        return self._get("stations", lambda: station_points(self.s.verify_stations))

    @property
    def ingestor(self):
        from .ingest import Ingestor
        from .resorts import LOCS
        return self._get("ingestor", lambda: Ingestor(self.archive, self.client, list(LOCS) + self.stations))

    @property
    def hrrr(self):
        from .hrrr import Hrrr
        from .resorts import LOCS
        return self._get("hrrr", lambda: Hrrr(self.archive, LOCS))

    @property
    def snotel(self):
        from .snotel import Snotel
        return self._get("snotel", lambda: Snotel(self.archive, self.client, extra=[s["triplet"] for s in self.stations]))

    @property
    def radar(self):
        from .blobstore import open_store
        from .radar import RadarService
        return self._get("radar", lambda: RadarService(store=open_store(self.s, "radar")))

    @property
    def pattern(self):
        from .blobstore import open_store
        from .pattern import Pattern
        return self._get("pattern", lambda: Pattern(store=open_store(self.s, "pattern"), keep=self.s.pattern_keep))

    @property
    def history(self):
        from .history import History
        return self._get("history", lambda: History(self.archive))

    def close(self) -> None:
        a = self._made.get("archive")
        if a is not None and hasattr(a, "close"):
            a.close()


# ---------------------------------------------------------------- steps: each returns (status, detail); `force` only affects radar
def step_forecast(p: Parts, force: bool = False):
    from .ingest import MODELS
    rep = p.ingestor.check_once()
    if not rep:
        return "ok", "a check was already running"
    short = {m["id"]: m["short"] for m in MODELS}
    stored = [short[m] for m, r in rep.items() if r["added"]]
    limited = [short[m] for m, r in rep.items() if "rate-limit" in r["status"]]
    errors = [r["status"][7:] for r in rep.values() if r["status"].startswith("error") and "rate-limit" not in r["status"]]
    waiting = [short[m] for m, r in rep.items() if r["status"] == "waiting"]
    detail = "; ".join(x for x in (f"stored {', '.join(stored)}" if stored else "", f"waiting for second feed: {', '.join(waiting)}" if waiting else "",
                                   f"rate limited: {', '.join(limited)}" if limited else "", *errors) if x) or "no new runs"
    return ("error" if errors else "limited" if limited else "stored" if stored else "have"), detail


def step_hrrr(p: Parts, force: bool = False):
    r = p.hrrr.check_once()
    return {"stored": "stored", "have": "have", "busy": "ok"}.get(r, "error"), p.hrrr.last_error or r


def step_snotel(p: Parts, force: bool = False):
    p.snotel.check_once()
    return ("error", p.snotel.last_error) if p.snotel.last_error else ("ok", "up to date")


def step_derive(p: Parts, force: bool = False):
    """Work out the per-point arrays (app/derive.py) of every stored run that has none. A run fetched by this pass already has them,
    so this only does something for runs stored before the table existed or by a pass that failed half way."""
    from . import derive
    from .ingest import MODELS
    from . import scenarios
    out = derive.fill_missing(p.archive, MODELS)
    err = getattr(p._made.get("ingestor"), "derive_error", None)
    if err:
        return "error", f"while storing a new run: {err}"
    scen = scenarios.repair(p.archive)            # the Models tab's storm-scenario documents of the newest runs, when missing or out of date
    if not out["rows"] and not scen["docs"]:
        return "have", "up to date"
    return "stored", f"{out['rows']} rows for {out['runs']} runs; {scen['docs']} scenario documents"


def step_aggregate(p: Parts, force: bool = False):
    """Build the default-view answers for the newest run of every model and store them, unless they are already stored for these runs."""
    from . import aggregate
    out = aggregate.run(p.archive, p.history, force=force)
    return ("have", "up to date") if out["have"] else ("stored", f"{out['built']} answers") if out["built"] else ("ok", "no runs yet")


def step_verify(p: Parts, force: bool = False):
    """Keep what each new run said about each station's coming days, and refresh the model-performance summary."""
    from . import verify
    from .ingest import MODELS
    out = verify.update(p.archive, p.s, MODELS)
    if out.get("off"):
        return "ok", "off (SNOW_VERIFY_STATIONS_PER_RESORT=0)"
    return ("stored" if out["written"] else "have"), f"{out['written']} snapshot rows" + (", summary rebuilt" if out["summary"] else "")


def step_terrain(p: Parts, force: bool = False):
    """Which trails and lifts are open at the resorts that have a Terrain map (app/terrain.py)."""
    from . import terrain
    return terrain.update_all(p.archive, p.terrain_client)


def step_terrain_gaps(p: Parts, force: bool = False):
    """Days the terrain poll missed get a record copied from the nearest polled day (app/terrain.py `fill_gaps`). Manual: `--only terrain_gaps`."""
    from . import terrain
    return terrain.fill_all(p.archive)


def step_radar(p: Parts, force: bool = False):
    r = p.radar.run_once(force)
    return {"built": "stored", "have": "have"}.get(r, "error"), p.radar.error if r == "error" else (
        f"{len(p.radar.snapshot()['frames'])} frames" if r == "built" else "current")


def step_pattern(p: Parts, force: bool = False):
    r = p.pattern.check_once()
    if r == "error":
        return "error", p.pattern.error
    return {"stored": "stored", "have": "have"}.get(r, "ok"), r


def step_housekeeping(p: Parts, force: bool = False):
    from . import rollup
    out = rollup.post_ingest(p.archive, p.history, p.s.retention_days, p.s.rollup_days)
    pruned = {k: v for k, v in out["pruned"].items() if v}
    return "ok", f"{out['rolled']} rollup rows" + (f", pruned {pruned}" if pruned else "")


HANDLERS = {"forecast": step_forecast, "hrrr": step_hrrr, "snotel": step_snotel, "derive": step_derive, "aggregate": step_aggregate,
            "verify": step_verify, "terrain": step_terrain, "terrain_gaps": step_terrain_gaps, "radar": step_radar,
            "pattern": step_pattern, "housekeeping": step_housekeeping}


# ---------------------------------------------------------------- the pass
def _restore_cooldown(p: Parts) -> None:
    until = p.archive.kv_get(COOLDOWN_KEY)
    if isinstance(until, (int, float)) and until > time.time():
        p.client.blocked_until = float(until)


def _save_cooldown(p: Parts) -> None:
    until = getattr(p._made.get("client"), "blocked_until", 0.0)
    if until > time.time():
        p.archive.kv_set(COOLDOWN_KEY, until)


def run(steps, parts: Parts, handlers=None, force_radar: bool = False) -> list[dict]:
    handlers = handlers or HANDLERS
    network = [s for s in steps if s in ("forecast", "snotel")]
    results = []
    if network:
        try:
            _restore_cooldown(parts)
        except Exception:
            pass                                          # the cooldown is a courtesy; never block the pass on it
    for step in steps:
        t0 = time.time()
        try:
            status, detail = handlers[step](parts, force_radar)
        except Exception as e:
            status, detail = "error", f"{type(e).__name__}: {e}"
        results.append({"step": step, "status": status, "detail": str(detail or ""), "secs": round(time.time() - t0, 1)})
    if network:
        try:
            _save_cooldown(parts)
        except Exception:
            pass
    return results


def exit_code(results: list[dict], lenient: bool = False) -> int:
    bad = [r for r in results if r["status"] == "error" and (not lenient or r["step"] in CRITICAL)]
    return 1 if bad else 0


def read_line() -> str:
    """What this pass read: from Supabase (billed), from R2 (not billed), and against the run cap and the month's budget."""
    from .egress import METER
    full = METER.snapshot()
    snap = full["since_boot_mb"]
    line = (f"{snap.get('db', 0):.1f} MB database, {snap.get('storage', 0):.1f} MB storage"
            f" (from R2, not billed: {snap.get('r2', 0):.1f} MB)")
    caps = []
    if full["pass_cap_mb"]:
        caps.append(f"this run {full['billed_since_boot_mb']:.1f} of {full['pass_cap_mb']:.0f} MB")
    if full["budget_mb"]:
        caps.append(f"this month {full['month_mb']:.0f} of {full['budget_mb']:.0f} MB")
    return line + (f"; {', '.join(caps)}" if caps else "")


def markdown_summary(results: list[dict], code: int, secs: float, label: str = "") -> str:
    icon = {"error": "[x]", "limited": "[wait]", "stored": "[ok]"}
    rows = NL.join(f"| {r['step']} | {icon.get(r['status'], '')} {r['status']} | {r['secs']}s | "
                     f"{r['detail'].replace('|', '/')[:200]} |" for r in results)
    return (f"### Ingest{label}: {'failed' if code else 'ok'} in {secs:.0f}s" + NL + NL +
            "| step | status | time | detail |" + NL + "|---|---|---|---|" + NL + rows + NL +
            f"{NL}Read from Supabase: {read_line()}{NL}")


def parse_steps(args) -> tuple[str, ...]:
    if args.only:
        wanted = tuple(s.strip() for s in args.only.split(",") if s.strip())
        unknown = [s for s in wanted if s not in STEPS + MANUAL]
        if unknown:
            raise SystemExit(f"unknown step(s): {', '.join(unknown)} (choose from {', '.join(STEPS + MANUAL)})")
        return tuple(s for s in STEPS + MANUAL if s in wanted)
    return FAST if args.fast else STEPS


def hold_run(args, steps, settings, make_parts=None, now=time.time, sleep=time.sleep) -> int:
    """`--hold`: poll the terrain feeds at every :05 of the ski day from this one run (app/terrain_hold.py). Every pass gets its own
    archive: a database connection that sat idle for most of an hour may have been closed by the pooler. A pass that fails (the
    database down, a broken feed) never ends the loop; any failed pass turns the job red at the end."""
    from . import terrain_hold
    make_parts = make_parts or (lambda: Parts(settings))

    def one_pass(n: int) -> int:
        t0, parts = now(), None
        try:
            parts = make_parts()
            results = run(steps, parts, force_radar=args.force_radar)
        except Exception as e:                            # e.g. no database connection: this pass is lost, the next may work
            results = [{"step": s, "status": "error", "detail": f"{type(e).__name__}: {str(e)[:150]}", "secs": 0.0} for s in steps]
        finally:
            if parts is not None:
                try:
                    parts.close()
                except Exception:
                    pass
        code = exit_code(results, args.lenient)
        for r in results:
            print(f"pass {n}  {r['step']}  {r['status']}  {r['secs']:.1f}s  {r['detail']}")
        print(f"pass {n}: read from Supabase so far: {read_line()}")
        if args.summary:
            try:
                with open(args.summary, "a", encoding="utf-8") as f:
                    f.write(markdown_summary(results, code, now() - t0, label=f" (pass {n}, {time.strftime('%H:%M', time.gmtime(now()))} UTC)"))
            except OSError as e:
                print(f"could not write the summary: {e}", file=sys.stderr)
        return code

    codes, why = terrain_hold.hold(one_pass, now, sleep, max_s=args.hold_max_min * 60)
    print(f"hold: {len(codes)} pass(es), stopped: {why}")
    if args.handover_file:                                # the workflow's last step starts the next run only when marks remain today
        with open(args.handover_file, "w", encoding="utf-8") as f:
            f.write("1" if why == "max-time" else "0")
    return 1 if any(codes) else 0


def main(argv=None, settings=None, parts: Parts | None = None) -> int:
    settings = settings or default_settings
    ap = argparse.ArgumentParser(prog="python -m app.ingest_once", description="One ingest pass, then exit.")
    ap.add_argument("--fast", action="store_true", help="the weather job: everything except the pressure-pattern cycle and terrain (its own schedule)")
    ap.add_argument("--only", help="comma separated steps: " + ", ".join(STEPS) + " (and, by hand only: " + ", ".join(MANUAL) + ")")
    ap.add_argument("--lenient", action="store_true", help="only forecast / housekeeping failures fail the job")
    ap.add_argument("--summary", metavar="FILE", help="append a markdown results table to this file")
    ap.add_argument("--force-radar", action="store_true", help="rebuild the radar frame list even if the runs are unchanged")
    ap.add_argument("--hold", action="store_true", help="terrain only: stay up and poll at :05 past every hour of the ski day (app/terrain_hold.py)")
    ap.add_argument("--hold-max-min", type=float, default=330, help="--hold: stop after this many minutes (a hosted job is killed at 360)")
    ap.add_argument("--handover-file", metavar="FILE", help="--hold: write 1 here when the day is not over (the workflow then starts the next run), else 0")
    args = ap.parse_args(argv)
    if settings.role == "web" or settings.offline:
        print("ingest_once: refusing to run with SNOW_ROLE=web or SNOW_OFFLINE=1 (it exists to fetch data)", file=sys.stderr)
        return 2
    steps = parse_steps(args)
    if args.hold:
        if steps != ("terrain",):
            raise SystemExit("--hold is for the terrain job only: use --only terrain")
        return hold_run(args, steps, settings)
    parts = parts or Parts(settings)
    t0 = time.time()
    try:
        results = run(steps, parts, force_radar=args.force_radar)
    finally:
        parts.close()
    width = max(len(r["step"]) for r in results)
    for r in results:
        print(f"{r['step']:<{width}}  {r['status']:<8} {r['secs']:>6.1f}s  {r['detail']}")
    code = exit_code(results, args.lenient)
    print(f"read from Supabase this pass: {read_line()}")
    print(f"done in {time.time() - t0:.1f}s -> exit {code}")
    if args.summary:
        try:
            with open(args.summary, "a", encoding="utf-8") as f:
                f.write(markdown_summary(results, code, time.time() - t0))
        except OSError as e:
            print(f"could not write the summary: {e}", file=sys.stderr)
    return code


if __name__ == "__main__":
    sys.exit(main())
