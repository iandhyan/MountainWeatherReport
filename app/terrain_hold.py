"""The terrain job's clock: poll through the ski day from ONE run instead of one run per poll.

GitHub's scheduler delays and drops `schedule` runs (the docs say so; this repo's `terrain` got 3 of 13 due runs in four days, none
near its cron times), so a run per poll time cannot be trusted. A run that starts at ANY hour instead stays up and polls at :05 past
each hour from 07:05 to 16:05 Mountain time (09:05 is the first of them in New England) (`TZ`, so daylight saving needs no edit), then hands the rest of the day to a
new run (`terrain.yml`, `gh workflow run`) when a hosted job's 6 h limit is near. One starter landing per day is enough.

`hold` is pure scheduling (the clock and the sleep are passed in, so tests run in no time); `python -m app.ingest_once --only terrain
--hold` uses it.
"""
from __future__ import annotations

import datetime as dt
import time
from zoneinfo import ZoneInfo

FIRST_HOUR, LAST_HOUR, MINUTE = 7, 16, 5      # polls at 07:05 ... 16:05 Mountain: lifts run 09:00-16:00 local (`terrain.lifts_live`), and New England's 09:00 is 07:00 here
MAX_MIN = 330                                  # a hosted job is killed at 360 minutes; stop and hand over well before
TZ = "America/Denver"


def next_mark(now: float, tz: str = TZ) -> float | None:
    """The next :05 poll time after `now` (epoch seconds) that is still inside today's window on the `tz` clock, or None."""
    zone = ZoneInfo(tz)
    day = dt.datetime.fromtimestamp(now, zone).date()
    for hour in range(FIRST_HOUR, LAST_HOUR + 1):
        t = dt.datetime(day.year, day.month, day.day, hour, MINUTE, tzinfo=zone).timestamp()
        if t > now + 30:                       # a pass that has just run at a mark must not pick the same mark again
            return t
    return None


def hold(do_pass, now=time.time, sleep=time.sleep, max_s: float = MAX_MIN * 60, tz: str = TZ) -> tuple[list, str]:
    """Run `do_pass(n)` now, then at every later mark of today's window until the window ends or `max_s` seconds after the start.
    Returns (each pass's result, why it stopped): "window" (nothing left today: no hand-over) or "max-time" (marks remain: hand over).
    A run that starts after the window does one pass, so a manual run at night still polls."""
    start = now()
    results = []
    while True:
        results.append(do_pass(len(results) + 1))
        nxt = next_mark(now(), tz)
        if nxt is None:
            return results, "window"
        if nxt > start + max_s:
            return results, "max-time"
        sleep(max(0.0, nxt - now()))
