"""The default-view answers, built once by the data job and stored for the website to hand out (kv `agg/<name>`).

When a new forecast run has landed, the job stitches the newest run of every model into a dataset (from the derived rows, see
app/derive.py), builds what a first visit asks for with the same functions the website uses (app/answers.py), and stores each answer
with the run keys and the settings it was built from:

    agg/meta, agg/outlook, agg/changes, agg/resort/<id>, agg/audit

The map frames are not stored: they are a few megabytes per run and cost about a third of a second to compute from the half-day
arrays that are, so every read of them would spend far more of the database's read allowance than the computation costs.

The website returns a stored answer only when its run keys match the dataset it has loaded and the request carries exactly the
default settings; anything else is computed from the arrays in memory. A stored answer that is out of date is therefore never used
(it is simply ignored), and a site whose job has not run yet works as it always did.
"""
from __future__ import annotations

from . import answers
from .derive import load_rows
from .ingest import MODELS, POLL_S
from .resorts import LOCS
from .service import compute_audit, stitch

PREFIX = "agg/"
ANSWERS_V = 2          # bump when an answer's shape changes: stored answers of another version are ignored and rebuilt


def run_keys(runs: dict) -> dict:
    """{model: run_key} of a dataset's runs (the identity an answer is valid for)."""
    return {m: i["key"] for m, i in runs.items()}


def build(d, hist, poll_s: float = POLL_S) -> dict[str, dict]:
    """{name: {"params": ..., "body": ...}} for every default answer the dataset `d` can give."""
    p = answers.defaults(d)
    full = {**p, "ms": None}
    docs = {"meta": {"params": {}, "body": answers.meta(d)},
            "outlook": {"params": p, "body": answers.outlook(d, hist, **full)},
            "changes": {"params": p, "body": answers.changes(d, hist, poll_s, **{k: v for k, v in full.items() if k != "models"})}}
    for rid in answers.RESORT_IDS:
        if rid in d.locs:
            docs[f"resort/{rid}"] = {"params": p, "body": answers.resort(d, hist, rid, **{k: v for k, v in full.items() if k != "models"})}
    return docs


def newest(archive) -> dict[str, dict]:
    """The newest stored run of every model: {model_id: {"key", "init_utc", "fetched_at", "name"}}."""
    out = {}
    for m in MODELS:
        rs = archive.runs(m["id"])
        if rs:
            r = max(rs, key=lambda r: (r["init_utc"], r["fetched_at"]))
            out[m["id"]] = {"key": r["run_key"], "init_utc": r["init_utc"], "fetched_at": r["fetched_at"], "name": m["name"]}
    return out


def stored(archive, name: str):
    """The stored answer document {"runs", "params", "body"} or None."""
    return archive.kv_get(PREFIX + name)


def lookup(archive, name: str, runs: dict, params: dict):
    """The stored answer body for `name` when it was built from exactly `runs` (a dataset's runs) with exactly `params`, else None."""
    doc = archive.kv_get(PREFIX + name)
    if not doc or doc.get("v") != ANSWERS_V or doc.get("runs") != run_keys(runs) or doc.get("params") != params:
        return None
    return doc["body"]


def run(archive, hist, force: bool = False) -> dict:
    """Build and store the answers for the newest runs unless they are already stored for exactly those runs.
    -> {"built": n, "have": bool, "runs": {...}}"""
    info = newest(archive)
    if not info:
        return {"built": 0, "have": False, "runs": {}}
    keys = run_keys(info)
    cur = stored(archive, "meta")
    if not force and cur and cur.get("v") == ANSWERS_V and cur.get("runs") == keys and stored(archive, "audit") is not None:
        return {"built": 0, "have": True, "runs": keys}
    point_ids = [loc["id"] for loc in LOCS]
    rows = {}
    for mid, i in info.items():
        rows.update(load_rows(archive, {mid: i["key"]}, point_ids, full=True))
    d = stitch(rows, info, full=True)
    if d is None:
        return {"built": 0, "have": False, "runs": keys}
    n = 0
    for name, doc in build(d, hist).items():
        if name == "meta":
            continue
        archive.kv_set(PREFIX + name, {"v": ANSWERS_V, "runs": keys, "params": doc["params"], "body": doc["body"]})
        n += 1
    audit = compute_audit(archive, info, archive.kv_get("deterministic_check"), point_ids)
    archive.kv_set(PREFIX + "audit", {"runs": keys, "audit": audit})
    # `meta` is written first by build(); write it last instead so a half-finished pass is retried (it is the "already done" marker)
    archive.kv_set(PREFIX + "meta", {"v": ANSWERS_V, "runs": keys, "params": {}, "body": answers.meta(d)})
    return {"built": n + 1, "have": False, "runs": keys}
