"""Counts the bytes this process reads from Supabase (database rows and Storage downloads) and, when a budget is set, pauses
the big reads once the month (or the day) has used it up, so a free plan's egress allowance cannot be overrun by traffic.

    SNOW_EGRESS_BUDGET_MB   megabytes the web tier may read from Supabase per calendar month (default 2500; 0 = no limit)
    SNOW_EGRESS_DAY_FRACTION  the share of that budget one day may use (default 0.05, so a bad day cannot spend the month)
    SNOW_EGRESS_PASS_CAP_MB   megabytes one process may read (0 = no cap): the data job sets it per run (60 by default, or what a
                              manual run asks for), so a single pass can never spend more than that whatever goes wrong

Only reads that move real data are checked (`check()`: run payloads, Storage files). Small metadata queries are counted but never
refused, so the site keeps answering from what it already holds while reads are paused. The counter is saved to a small JSON file
(next to the payload cache on the Fly volume) so a restart does not reset it. A paused tier tells the pages so: `/api/status`
carries `reads_paused`.
"""
from __future__ import annotations

import json
import os
import threading
import time
from datetime import datetime, timezone
from pathlib import Path

MB = 1_000_000
SAVE_EVERY_S = 5.0


class EgressPaused(RuntimeError):
    """Reads from Supabase are paused for this month or day; the loaded data is still served."""


class EgressMeter:
    def __init__(self, clock=time.time):
        self._clock = clock
        self._lock = threading.Lock()
        self.path: Path | None = None
        self.budget_mb = 0.0
        self.day_fraction = 0.05
        self.pass_cap_mb = 0.0
        self.boot = {"db": 0, "storage": 0}
        self._boot_billed = 0
        self._month = ""
        self._month_bytes = 0
        self._day = ""
        self._day_bytes = 0
        self._saved = 0.0

    # ---- setup ----
    def configure(self, path=None, budget_mb: float = 0.0, day_fraction: float = 0.05, pass_cap_mb: float = 0.0) -> None:
        with self._lock:
            self.path = Path(path) if path else None
            self.budget_mb, self.day_fraction = max(float(budget_mb), 0.0), day_fraction
            self.pass_cap_mb = max(float(pass_cap_mb), 0.0)
            if self.path is not None:
                try:
                    saved = json.loads(self.path.read_text(encoding="utf-8"))
                    self._month, self._month_bytes = str(saved.get("month", "")), int(saved.get("month_bytes", 0))
                    self._day, self._day_bytes = str(saved.get("day", "")), int(saved.get("day_bytes", 0))
                except (OSError, ValueError, TypeError):
                    pass                                   # first run, or an unreadable file: start counting from zero

    # ---- counting ----
    def _roll(self) -> None:
        now = datetime.fromtimestamp(self._clock(), timezone.utc)
        month, day = now.strftime("%Y-%m"), now.strftime("%Y-%m-%d")
        if month != self._month:
            self._month, self._month_bytes = month, 0
        if day != self._day:
            self._day, self._day_bytes = day, 0

    def add(self, kind: str, nbytes: int, billed: bool = True) -> None:
        """Count `nbytes` read as `kind`. `billed=False` (Cloudflare R2, which has no egress fee) shows in the since-boot numbers
        but never spends the Supabase budget."""
        if nbytes <= 0:
            return
        with self._lock:
            self._roll()
            self.boot[kind] = self.boot.get(kind, 0) + nbytes
            if not billed:
                return
            self._boot_billed += nbytes
            self._month_bytes += nbytes
            self._day_bytes += nbytes
            self._save_locked()

    def _save_locked(self, force: bool = False) -> None:
        if self.path is None or (not force and self._clock() - self._saved < SAVE_EVERY_S):
            return
        self._saved = self._clock()
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(json.dumps({"month": self._month, "month_bytes": self._month_bytes, "day": self._day,
                                       "day_bytes": self._day_bytes}), encoding="utf-8")
            os.replace(tmp, self.path)
        except OSError:
            pass                                           # a counter that cannot be saved still counts in memory

    def flush(self) -> None:
        with self._lock:
            self._save_locked(force=True)

    # ---- the budget ----
    def paused(self) -> str | None:
        """Why reads are paused, or None."""
        if self.pass_cap_mb > 0 and self._boot_billed >= self.pass_cap_mb * MB:
            return f"this run's read cap of {self.pass_cap_mb:.0f} MB used"
        if self.budget_mb <= 0:
            return None
        with self._lock:
            self._roll()
            if self._month_bytes >= self.budget_mb * MB:
                return f"monthly read budget of {self.budget_mb:.0f} MB used"
            if self._day_bytes >= self.budget_mb * self.day_fraction * MB:
                return f"daily read budget of {self.budget_mb * self.day_fraction:.0f} MB used"
        return None

    def check(self) -> None:
        reason = self.paused()
        if reason:
            raise EgressPaused(reason)

    def snapshot(self) -> dict:
        with self._lock:
            self._roll()
            return {"since_boot_mb": {k: round(v / MB, 2) for k, v in self.boot.items()},
                    "billed_since_boot_mb": round(self._boot_billed / MB, 2), "pass_cap_mb": self.pass_cap_mb,
                    "month_mb": round(self._month_bytes / MB, 2), "day_mb": round(self._day_bytes / MB, 2),
                    "budget_mb": self.budget_mb, "day_budget_mb": round(self.budget_mb * self.day_fraction, 1)}


METER = EgressMeter()


def rows_bytes(rows) -> int:
    """What a result set weighs on the wire, near enough: the size of every binary or text column plus a few bytes per value."""
    n = 0
    for r in rows:
        for v in r:
            n += len(v) if isinstance(v, (bytes, bytearray, memoryview, str)) else 8
    return n
