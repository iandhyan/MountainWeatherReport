"""The daily "what's open" video for X and Facebook (scripts/make_daily_post.py): the counts behind it and when not to build it.
The cover is app/dailycover.py. Pure functions, no I/O, no model call: facts only, no verdicts (the owner's rule).

The input is what a site already serves: `/api/terrain/<id>/history` (open and total runs and lifts by day),
`/api/terrain/<id>/changes` (what opened and closed since yesterday and since last Sunday) and `/api/terrain/<id>` (the age of the
status, and which map feature has which status)."""
from __future__ import annotations

from .sharetext import ago_text, clean

# each pass's video: the name it calls the pass by, and its resorts
PASSES = {"ikon": ("Ikon", ("copper", "winter-park", "eldora", "arapahoe-basin", "steamboat")),
          "epic": ("Epic", ("vail", "breckenridge", "keystone", "beaver-creek", "telluride", "crested-butte"))}
MAX_STATUS_AGE_H = 3
KINDS = (("runs", "trail"), ("lifts", "lift"))          # (row key, feed kind)


def resort_row(rid: str, changes: dict, history: dict, view: dict) -> dict:
    """One resort's numbers. For runs and lifts: `open` of `total` today, split into three parts that never overlap and add up
    to `open`: `yesterday` (opened since yesterday), `sunday` (opened since last Sunday and not already counted), `already` (the rest).
    `closed` = closed since yesterday. A day or window the site does not have is left as None / 0 for `check` to catch."""
    wins = {w["key"]: w for w in changes.get("windows") or []}
    y, s = wins.get("yesterday"), wins.get("sunday")
    days = history.get("days") or []
    last = days[-1] if days else {}
    row = {"id": rid, "name": clean((view.get("resort") or {}).get("name") or rid), "day": last.get("day"), "changes_day": changes.get("today"),
           "fetched": view.get("fetched"), "labels": {k: w["label"] for k, w in wins.items()}}
    for key, kind in KINDS:
        opened_y = {o["name"] for o in (y or {}).get("opened", []) if o.get("kind") == kind}
        opened_s = {o["name"] for o in (s or {}).get("opened", []) if o.get("kind") == kind} - opened_y
        n_open, total = last.get(kind) or [0, 0]
        row[key] = {"open": n_open, "total": total, "yesterday": len(opened_y), "sunday": len(opened_s),
                    "already": n_open - len(opened_y) - len(opened_s),
                    "closed": sum(1 for c in (y or {}).get("closed", []) if c.get("kind") == kind)}
    return row


def art_inputs(changes: dict, view: dict) -> dict:
    """What the drawing of a resort's mountain needs: each map feature's status, and which features opened since yesterday and,
    before that, since Sunday."""
    wins = {w["key"]: w for w in changes.get("windows") or []}
    today = set((wins.get("yesterday") or {}).get("ids") or [])
    week = set((wins.get("sunday") or {}).get("ids") or []) - today
    return {"status": {f["id"]: f["status"] for f in view.get("features") or []}, "today_ids": today, "week_ids": week}


def check(rows: list[dict], today_local: str, now: float) -> list[tuple[str, bool]]:
    """Why the video should not be built: [(reason, whether --force may override it)]. Empty = build it."""
    out: list[tuple[str, bool]] = []
    for r in rows:
        name = r["name"]
        if not r["labels"]:
            out.append((f"{name}: no earlier day of terrain status is stored to compare with", False))
            continue
        if r["day"] != r["changes_day"]:
            out.append((f"{name}: the stored status changed while it was being read; run again", False))
        elif min(r["runs"]["already"], r["lifts"]["already"]) < 0:
            out.append((f"{name}: the openings are more than what is open, so the counts do not agree; run again", False))
        if r["day"] != today_local:
            out.append((f"{name}: the newest stored day is {r['day']}, not today ({today_local})", True))
        if not r["fetched"]:
            out.append((f"{name}: no status check is recorded", True))
        elif now - r["fetched"] > MAX_STATUS_AGE_H * 3600:
            out.append((f"{name}: the status was last checked {ago_text(now - r['fetched'])} (over {MAX_STATUS_AGE_H} h)", True))
        if not r["lifts"]["total"]:
            out.append((f"{name}: lifts have not been polled today (they are read from 9 in the morning on the resort's clock)", True))
    return out


def rank(rows: list[dict]) -> list[dict]:
    """Most open runs first, then most open lifts, then by name. The tickets hang and the mountains play in this order."""
    return sorted(rows, key=lambda r: (-r["runs"]["open"], -r["lifts"]["open"], r["name"]))
