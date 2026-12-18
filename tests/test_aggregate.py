"""The data job stores the default-view answers; the website uses one only when it was built from the runs it has loaded."""
from datetime import date

import numpy as np
import pytest

from app import aggregate, answers, derive
from app.archive import Archive
from app.history import History
from app.ingest import MODELS
from app.resorts import LOCS, RESORTS
from app.service import Service
from tests.test_archive import payload

CORE = ("ecmwf_ifs025", "gfs_seamless")
STORM = date(2026, 11, 20)


def put_state(a, n, inches):
    """One stored state: both core models, every dataset point, a day apart, so each is its own history state and the day-over-day comparison has a run 24 h earlier."""
    for mid in CORE:
        a.put_points(mid, f"{mid}-k{n}", 1_000_000 + n * 86400, {loc["id"]: payload(date(2026, 11, 16), {STORM: inches + 0.05 * i}, members=3)
                                                          for i, loc in enumerate(LOCS)})
    with a._lock:
        a._db.execute("UPDATE snapshots SET fetched_at=? WHERE run_key LIKE ?", (1_000_000 + n * 86400, f"%-k{n}"))
        a._db.commit()


@pytest.fixture
def arch(tmp_path):
    a = Archive(tmp_path / "a.db")
    for n in range(3):
        put_state(a, n, 0.5 + n)
    derive.fill_missing(a, [m["id"] for m in MODELS])
    return a


def test_the_job_stores_every_default_answer_once(arch):
    out = aggregate.run(arch, History(arch))
    assert out["built"] > 0 and not out["have"]
    for name in ("meta", "outlook", "changes", "audit", f"resort/{RESORTS[0]['id']}"):
        assert arch.kv_get("agg/" + name)["runs"] == out["runs"], name
    assert arch.kv_get("agg/frames/rockies") is None                      # the map is computed, not stored (it would cost megabytes of reads)
    again = aggregate.run(arch, History(arch))
    assert again["have"] and again["built"] == 0                          # nothing new: nothing is built or written
    put_state(arch, 3, 4.0)
    derive.fill_missing(arch, [m["id"] for m in MODELS])
    assert not aggregate.run(arch, History(arch))["have"]                 # a new run: built again


def test_a_stored_answer_is_the_answer_the_website_would_compute(arch):
    hist = History(arch)
    aggregate.run(arch, hist)
    svc = Service(arch, offline=True, poll=False)
    svc.reload()
    d = svc.dataset
    p = answers.defaults(d)
    got = aggregate.lookup(arch, "outlook", d.runs, p)
    want = answers.outlook(d, hist, **p, ms=None)
    assert got is not None and got["headline"] == want["headline"] and got["resorts"] == want["resorts"] and got["change"] == want["change"]
    rid = RESORTS[3]["id"]
    got_r = aggregate.lookup(arch, f"resort/{rid}", d.runs, p)
    want_r = answers.resort(d, hist, rid, **{k: v for k, v in p.items() if k != "models"}, ms=None)
    assert got_r["summary"]["total"] == want_r["summary"]["total"] and got_r["change"] == want_r["change"]
    ch = aggregate.lookup(arch, "changes", d.runs, p)
    assert ch["stored"] == 3 and ch["dod"]["available"]


def test_a_stored_answer_is_ignored_when_it_is_stale_or_the_settings_differ(arch):
    hist = History(arch)
    aggregate.run(arch, hist)
    svc = Service(arch, offline=True, poll=False)
    svc.reload()
    d = svc.dataset
    p = answers.defaults(d)
    assert aggregate.lookup(arch, "outlook", d.runs, {**p, "threshold": 6.0}) is None          # another setting: computed instead
    assert aggregate.lookup(arch, "outlook", d.runs, {**p, "end": 3}) is None
    assert aggregate.lookup(arch, "no-such-answer", d.runs, p) is None
    put_state(arch, 3, 4.0)
    svc.reload()
    assert aggregate.lookup(arch, "outlook", svc.dataset.runs, answers.defaults(svc.dataset)) is None   # built from the older runs


def test_the_map_frames_from_the_half_day_arrays_match_the_hourly_sums(arch):
    """The stitched dataset has half-day totals; a dataset built straight from payloads has hours. Both give the same map."""
    from app.service import assemble
    svc = Service(arch, offline=True, poll=False)
    svc.reload()
    ref = assemble({m: arch.get_run(m, f"{m}-k2") for m in CORE}, {}, full=True)
    a = answers.frames(svc.dataset, "median", 1, ref.horizon, 12.0, 1.3, "run", "top", None, "rockies")
    b = answers.frames(ref, "median", 1, ref.horizon, 12.0, 1.3, "run", "top", None, "rockies")
    # Half-day sums and hourly sums add the same numbers in another order (float32 vs float64), so a value that lands on a rounding
    # boundary can differ by one step: 0.0001 inch in `values`, 1/255 in a frame byte. Anything bigger is a real difference.
    import base64
    assert a["steps"] == b["steps"] and a["values"].keys() == b["values"].keys()
    for k in a["values"]:
        assert np.allclose(a["values"][k], b["values"][k], rtol=0, atol=1.5e-4), k
    fa, fb = (np.frombuffer(base64.b64decode(x["frames"]), dtype=np.uint8).astype(int) for x in (a, b))
    assert fa.shape == fb.shape and np.abs(fa - fb).max() <= 1 and (fa != fb).mean() < 1e-3


def test_the_audit_is_stored_with_its_runs_and_served_from_the_store(arch):
    aggregate.run(arch, History(arch))
    svc = Service(arch, offline=True, poll=False)
    svc.reload()
    doc = arch.kv_get("agg/audit")
    assert doc["runs"] == aggregate.run_keys(svc.dataset.runs)
    arch.kv_set("agg/audit", {**doc, "audit": {"marker": True}})
    assert svc.get_audit() == {"marker": True}                            # a copy for these runs is used as stored
    svc.dataset.audit = None
    arch.kv_set("agg/audit", {"runs": {"other": "run"}, "audit": {"marker": False}})
    got = svc.get_audit()                                                  # a copy for other runs is not: worked out from the payloads
    assert "marker" not in got and got["per_resort"]


def test_the_resort_and_outlook_answers_carry_rain_or_mix(arch):
    hist = History(arch)
    aggregate.run(arch, hist)
    svc = Service(arch, None)
    svc.reload()
    d = svc.dataset
    p = answers.defaults(d)
    rid = answers.RESORT_IDS[0]
    one = aggregate.lookup(arch, f"resort/{rid}", d.runs, p)["summary"]["rain"]
    assert one["total"]["p50"] >= 0 and len(one["daily"]["p_ge"]) == len(d.dates)
    row = aggregate.lookup(arch, "outlook", d.runs, p)["resorts"][rid]["rain"]
    assert row == {"p50": one["total"]["p50"], "p": one["p_any"], "min_in": one["min_in"]}
    low = answers.resort(d, hist, rid, **{k: v for k, v in p.items() if k not in ("models", "level")}, level="base", ms=None)
    assert low["summary"]["rain"]["total"]["mean"] >= one["total"]["mean"]        # it rains at least as much at the base


def test_a_stored_answer_of_an_older_shape_is_rebuilt_and_never_served(arch):
    hist = History(arch)
    out = aggregate.run(arch, hist)
    svc = Service(arch, None)
    svc.reload()
    p = answers.defaults(svc.dataset)
    for name in ("outlook", "meta"):
        doc = arch.kv_get("agg/" + name)
        arch.kv_set("agg/" + name, {k: v for k, v in doc.items() if k != "v"})
    assert aggregate.lookup(arch, "outlook", svc.dataset.runs, p) is None
    again = aggregate.run(arch, History(arch))
    assert not again["have"] and again["runs"] == out["runs"]
