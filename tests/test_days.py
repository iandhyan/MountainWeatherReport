"""Day numbering: day 1 is the first day of the payload (today when it was fetched), then 15 more."""
from datetime import date, timedelta

import pytest

from app.ingest import N_DAYS
from app.resorts import RESORTS
from app.service import assemble, audit
from tests.test_archive import payload


def one_model(start, storm, **kw):
    p = payload(start, storm, members=3, **kw)
    return {"ecmwf_ifs025": {r["id"]: p for r in RESORTS}}


def test_dates_start_with_the_first_day_of_the_payload():
    ds = assemble(one_model(date(2026, 11, 16), {}), {}, full=False)
    assert N_DAYS == 16 and len(ds.dates) == 16
    assert ds.dates[0] == date(2026, 11, 16) and ds.dates[-1] == date(2026, 11, 16) + timedelta(days=15)
    assert ds.horizon == 16                       # today's 24 precipitation stamps are all present, the last day has its 23 of 24


def test_today_carries_its_own_snow_and_every_other_date_keeps_its_value():
    storm = {date(2026, 11, 16): 1.0, date(2026, 11, 20): 2.0}
    a = assemble(one_model(date(2026, 11, 16), storm), {}, full=False)
    b = assemble(one_model(date(2026, 11, 17), storm), {}, full=False)       # a run fetched a day later numbers its days from the 17th
    ra, rb = a.locs["vail"], b.locs["vail"]
    assert ra.snow1[:, 0].min() > 0 and a.dates[0] == date(2026, 11, 16)       # today's storm is day 1 now
    for d in (date(2026, 11, 17), date(2026, 11, 20), date(2026, 11, 25)):
        assert ra.snow1[:, a.dates.index(d)] == pytest.approx(rb.snow1[:, b.dates.index(d)])


def test_the_basefile_replica_still_starts_tomorrow():
    ds = assemble(one_model(date(2026, 11, 16), {date(2026, 11, 16): 1.0}), {}, full=True)
    per = audit(ds, None)["per_resort"]["vail"]
    assert per["new_total_mean"] > 0              # the app's window now includes today's storm
    assert per["legacy_total"]["p50"] == 0        # basefile.py's day 1 was tomorrow, so the replica leaves it out
