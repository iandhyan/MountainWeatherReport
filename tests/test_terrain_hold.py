"""The terrain job's clock (app/terrain_hold.py) and the `--hold` loop in app/ingest_once.py. Time is a fake: nothing sleeps."""
import datetime as dt
from zoneinfo import ZoneInfo

import pytest

from app import ingest_once, terrain_hold

DEN = ZoneInfo("America/Denver")


def at(y, mo, d, h, mi=0, tz=DEN):
    return dt.datetime(y, mo, d, h, mi, tzinfo=tz).timestamp()


class Clock:
    def __init__(self, t):
        self.t, self.slept = t, []

    def now(self):
        return self.t

    def sleep(self, s):
        self.slept.append(s)
        self.t += s


def test_marks_are_five_past_each_hour_of_the_local_day_and_follow_daylight_saving():
    first = terrain_hold.next_mark(at(2026, 12, 15, 5, 40))
    assert dt.datetime.fromtimestamp(first, DEN).strftime("%H:%M") == "07:05"
    assert dt.datetime.fromtimestamp(terrain_hold.next_mark(at(2026, 12, 15, 9, 5)), DEN).strftime("%H:%M") == "10:05"   # not the mark it is at
    assert terrain_hold.next_mark(at(2026, 12, 15, 16, 5)) is None                      # last mark of the day done
    assert terrain_hold.next_mark(at(2026, 12, 15, 20, 0)) is None
    # in July the same local marks sit an hour earlier in UTC (no edit at the daylight-saving change)
    w, s = terrain_hold.next_mark(at(2026, 12, 15, 5)), terrain_hold.next_mark(at(2026, 7, 15, 5))
    assert dt.datetime.fromtimestamp(w, dt.timezone.utc).hour == 14 and dt.datetime.fromtimestamp(s, dt.timezone.utc).hour == 13


def test_a_run_landing_at_midday_polls_at_every_mark_then_stops_with_the_day_over():
    c = Clock(at(2026, 12, 15, 11, 40))
    passes, why = terrain_hold.hold(lambda n: c.now(), c.now, c.sleep)
    when = [dt.datetime.fromtimestamp(t, DEN).strftime("%H:%M") for t in passes]
    assert when == ["11:40", "12:05", "13:05", "14:05", "15:05", "16:05"] and why == "window"


def test_a_run_landing_at_8_40_hands_over_when_its_time_is_nearly_up_with_marks_left():
    c = Clock(at(2026, 12, 15, 8, 40))
    passes, why = terrain_hold.hold(lambda n: c.now(), c.now, c.sleep, max_s=330 * 60)
    when = [dt.datetime.fromtimestamp(t, DEN).strftime("%H:%M") for t in passes]
    assert when == ["08:40", "09:05", "10:05", "11:05", "12:05", "13:05", "14:05"] and why == "max-time"   # 14:10 is the limit; 15:05 remains


def test_a_run_that_lands_early_polls_at_once_and_waits_for_the_window():
    c = Clock(at(2026, 12, 15, 5, 40))                      # the run that came at 12:40 UTC on Dec 15
    passes, why = terrain_hold.hold(lambda n: c.now(), c.now, c.sleep, max_s=330 * 60)
    when = [dt.datetime.fromtimestamp(t, DEN).strftime("%H:%M") for t in passes]
    assert when == ["05:40", "07:05", "08:05", "09:05", "10:05", "11:05"] and why == "max-time"   # 5.5 h after the start: hand over


def test_a_run_after_the_window_polls_once_and_does_not_hand_over():
    c = Clock(at(2026, 12, 15, 21, 0))
    passes, why = terrain_hold.hold(lambda n: n, c.now, c.sleep)
    assert passes == [1] and why == "window" and c.slept == []


def test_hold_never_waits_longer_than_the_limit_allows():
    c = Clock(at(2026, 12, 15, 8, 5))
    terrain_hold.hold(lambda n: None, c.now, c.sleep, max_s=330 * 60)
    assert c.t - at(2026, 12, 15, 8, 5) <= 330 * 60 and terrain_hold.MAX_MIN * 60 < 360 * 60


class Args:
    force_radar, lenient, summary, hold_max_min, handover_file = False, False, None, 330, None


class FakeParts:
    made = 0

    def __init__(self):
        FakeParts.made += 1
        self.closed = False

    def close(self):
        self.closed = True


def run_hold(monkeypatch, start, outcomes, handover=None):
    """Drive hold_run with a fake clock; `outcomes[n]` is what pass n returns: a status, or an exception to raise."""
    c = Clock(start)
    FakeParts.made = 0
    seen = []

    def fake_run(steps, parts, handlers=None, force_radar=False):
        n = len(seen) + 1
        o = outcomes[min(n - 1, len(outcomes) - 1)]
        seen.append(parts)
        if isinstance(o, Exception):
            raise o
        return [{"step": "terrain", "status": o, "detail": "x", "secs": 0.1}]

    monkeypatch.setattr(ingest_once, "run", fake_run)
    monkeypatch.setattr(ingest_once, "read_line", lambda: "0 MB")
    a = Args()
    a.handover_file = handover
    code = ingest_once.hold_run(a, ("terrain",), None, make_parts=FakeParts, now=c.now, sleep=c.sleep)
    return code, seen


def test_every_pass_opens_its_own_archive_and_closes_it(monkeypatch):
    code, seen = run_hold(monkeypatch, at(2026, 12, 15, 14, 30), ["have"])
    assert code == 0 and len(seen) == 3 and FakeParts.made == 3 and len({id(p) for p in seen}) == 3 and all(p.closed for p in seen)


def test_a_failed_pass_does_not_end_the_loop_but_turns_the_run_red(monkeypatch):
    code, seen = run_hold(monkeypatch, at(2026, 12, 15, 14, 30), [RuntimeError("database down"), "stored", "error"])
    assert len(seen) == 3 and code == 1


def test_a_pass_that_cannot_even_open_its_archive_is_a_failed_pass(monkeypatch):
    monkeypatch.setattr(ingest_once, "read_line", lambda: "0 MB")
    c = Clock(at(2026, 12, 15, 14, 30))
    calls = []

    def broken():
        calls.append(1)
        raise ConnectionError("pooler refused")
    code = ingest_once.hold_run(Args(), ("terrain",), None, make_parts=broken, now=c.now, sleep=c.sleep)
    assert code == 1 and len(calls) == 3                       # 14:30, 15:05, 16:05: it kept trying


def test_the_handover_file_says_1_only_when_marks_remain(monkeypatch, tmp_path):
    f = tmp_path / "h"
    run_hold(monkeypatch, at(2026, 12, 15, 5, 40), ["have"], handover=str(f))
    assert f.read_text() == "1"
    run_hold(monkeypatch, at(2026, 12, 15, 21, 0), ["have"], handover=str(f))
    assert f.read_text() == "0"


def test_hold_is_for_the_terrain_job_only():
    with pytest.raises(SystemExit):
        ingest_once.main(["--only", "forecast", "--hold"], settings=type("S", (), {"role": "ingest", "offline": False})())
