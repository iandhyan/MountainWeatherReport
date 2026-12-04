"""Background ingest: store each new ensemble run once.

Every poll reads two or three tiny meta files (run times only). A forecast request is made only
for a (model, run) pair whose points are not yet in the archive. Meta is read again after the
fetch; if the run changed while fetching, the data is discarded and fetched again under the
new run, so a snapshot is never filed under the wrong run.
"""
from __future__ import annotations

import threading
import time
from dataclasses import dataclass
from typing import Callable

from .archive import Archive
from .fetch import ENSEMBLE_URL, META_URL, Client, FetchError

DAYS_AHEAD = 15
N_DAYS = DAYS_AHEAD + 1        # the forecast days: today (day 1) plus DAYS_AHEAD more
TZ = "America/Denver"
CHUNK = 10                     # locations per forecast request
POLL_S = 1800

# id: what the ensemble API calls the model. meta: the model directories that define the run (their
# run-time files are how a run is identified). core: the original two models; a history state needs both.
# Tried and left out: ICON (its run-time file has not updated since October, so its run cannot be identified,
# and it only reaches 7.8 days), UKMO (3 to 6 times drier than every other model), BOM (no precipitation).
MODELS = [
    {"id": "ecmwf_ifs025", "name": "ECMWF IFS", "short": "IFS", "meta": ["ecmwf_ifs025"], "core": True},
    {"id": "gfs_seamless", "name": "GFS", "short": "GFS", "meta": ["ncep_gefs025", "ncep_gefs05"], "core": True},
    {"id": "ecmwf_aifs025", "name": "ECMWF AIFS", "short": "AIFS", "meta": ["ecmwf_aifs025_ensemble"], "core": False},
    {"id": "gem_global", "name": "GEM", "short": "GEM", "meta": ["cmc_gem_geps"], "core": False},
    # AI ensembles. Run times confirmed from the Open-Meteo meta files (2026-11-16). Both are 6-hourly natively;
    # the API spreads each 6 h precipitation total evenly over its hours.
    {"id": "ncep_aigefs025", "name": "NOAA AIGEFS", "short": "AIGEFS", "meta": ["ncep_aigefs025"], "core": False, "ai": True},
    # Google WeatherNext 2. The run Open-Meteo served on 2026-11-16 only had values out to about 8 days although
    # the model is documented to 15, so it may end early: it never limits the horizon of the other models
    # (windows that reach past its data simply leave it out, see stats.summarize).
    {"id": "google_weathernext2_ensemble", "name": "Google WeatherNext 2", "short": "WN2",
     "meta": ["google_weathernext2_ensemble"], "core": False, "ai": True, "may_end_early": True},
]
AI_MODELS = {m["id"] for m in MODELS if m.get("ai")} | {"ecmwf_aifs025"}
MODEL_NAME = {m["id"]: m["name"] for m in MODELS}


@dataclass
class RunId:
    key: str
    init_utc: int


def run_id_from_meta(model: dict, metas: list[dict]) -> RunId:
    inits = [int(m["last_run_initialisation_time"]) for m in metas]
    return RunId("-".join(str(i) for i in inits), inits[0])


def ensemble_params(locs: list[dict], model: str) -> dict:
    return {"latitude": ",".join(str(r["lat"]) for r in locs), "longitude": ",".join(str(r["lon"]) for r in locs),
            "elevation": ",".join(str(r["elev_m"]) for r in locs), "hourly": "temperature_2m,precipitation",
            "models": model, "forecast_days": DAYS_AHEAD + 1, "timezone": TZ, "temperature_unit": "fahrenheit",
            "precipitation_unit": "inch"}


class Ingestor:
    def __init__(self, archive: Archive, client: Client, locs: list[dict], poll_s: float = POLL_S,
                 on_new: Callable[[], None] | None = None):
        self.archive, self.client, self.locs, self.poll_s, self.on_new = archive, client, locs, poll_s, on_new
        self.state = "idle"            # idle | checking | waiting
        self.last_check: float | None = None
        self.next_check: float | None = None
        self.last_error: str | None = None
        self.derive_error: str | None = None
        self.progress = {"done": 0, "total": 0, "label": ""}
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._busy = threading.Lock()

    # ---- meta ----
    def read_run(self, model: dict) -> RunId:
        metas = [self.client.get_json(META_URL.format(model=m), None, "meta", m) for m in model["meta"]]
        for m in metas:
            if not m.get("last_run_initialisation_time"):
                raise FetchError("meta has no run time")
        return run_id_from_meta(model, metas)

    # ---- one pass ----
    def check_once(self) -> dict:
        """-> {model_id: {"run_key", "added", "status"}}. Safe to call from any thread, one at a time."""
        if not self._busy.acquire(blocking=False):
            return {}
        report: dict = {}
        try:
            self.state = "checking"
            self.progress = {"done": 0, "total": len(MODELS), "label": "reading run times"}
            for model in MODELS:
                report[model["id"]] = self._one_model(model)
                self.progress["done"] += 1
            self.last_check = time.time()
            errs = [r["status"] for r in report.values() if r["status"].startswith("error")]
            self.last_error = "; ".join(errs) or None
            if self.on_new and any(r["added"] for r in report.values()):
                self.on_new()
        finally:
            self.state = "waiting"
            self._busy.release()
        return report

    def _one_model(self, model: dict) -> dict:
        out = {"run_key": None, "added": 0, "status": "ok"}
        try:
            for _ in range(2):
                rid = self.read_run(model)
                out["run_key"] = rid.key
                if len(set(rid.key.split("-"))) > 1:         # e.g. GFS: its 0.25 and 0.5 degree grids publish at different times
                    out["status"] = "waiting"                 # fetch the cycle once, when every grid has reached the same run
                    return out
                have = self.archive.stored_points(model["id"], rid.key)
                need = [r for r in self.locs if r["id"] not in have]
                if not need:
                    out["status"] = "have"
                    return out
                self.progress["label"] = f'{model["name"]}: fetching {len(need)} locations'
                got: dict[str, dict] = {}
                err = None
                for i in range(0, len(need), CHUNK):
                    chunk = need[i:i + CHUNK]
                    try:
                        got.update(self._fetch_chunk(chunk, model))
                    except FetchError as e:
                        err = str(e)
                        break
                again = self.read_run(model)
                if again.key != rid.key:          # a newer run appeared mid-fetch: discard and redo
                    continue
                if got:
                    out["added"] = self.archive.put_points(model["id"], rid.key, rid.init_utc, got)
                    self._derive(model["id"], rid, got)
                out["status"] = f"error: {model['name']}: {err}" if err else "stored"
                return out
            out["status"] = f"error: {model['name']}: run kept changing"
        except FetchError as e:
            out["status"] = f"error: {model['name']}: {e}"
        return out

    def _derive(self, model_id: str, rid: RunId, got: dict) -> None:
        """Work out the derived arrays of the points just stored (app/derive.py), while their payloads are still in memory. A failure
        is not fatal: the `derive` step of the data job, and the website itself, can still derive the run from the stored payloads."""
        try:
            from .derive import store_run
            store_run(self.archive, model_id, rid.key, rid.init_utc, got)
        except Exception as e:
            self.derive_error = f"{type(e).__name__}: {e}"
        try:                                       # the storm-scenario documents of the Models tab (app/scenarios.py); same promise
            from .scenarios import store_run as store_scenarios
            store_scenarios(self.archive, model_id, rid.key, rid.init_utc, got)
        except Exception as e:
            self.derive_error = f"scenarios: {type(e).__name__}: {e}"

    def _fetch_chunk(self, chunk: list[dict], model: dict) -> dict[str, dict]:
        label = f'{model["name"]} x{len(chunk)}'
        try:
            data = self.client.get_json(ENSEMBLE_URL, ensemble_params(chunk, model["id"]), "forecast", label)
        except FetchError as e:
            if len(chunk) > 1 and str(e).startswith("HTTP 4") and "429" not in str(e):
                out: dict[str, dict] = {}
                for r in chunk:                    # batching refused: fall back to one location per request
                    out.update(self._fetch_chunk([r], model))
                return out
            raise
        items = data if isinstance(data, list) else [data]
        if len(items) != len(chunk):
            raise FetchError(f"asked for {len(chunk)} locations, got {len(items)}")
        return {r["id"]: it for r, it in zip(chunk, items)}

    # ---- background loop ----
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
            try:
                self.check_once()
            except Exception as e:  # never let the poller die
                self.last_error = f"{type(e).__name__}: {e}"
            self.next_check = time.time() + self.poll_s
            self._stop.wait(self.poll_s)
