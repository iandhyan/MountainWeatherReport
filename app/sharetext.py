"""Caption text for the share clips (scripts/make_share.py): what opened since yesterday and since last Sunday, as plain facts.

Pure functions, no I/O, no model call (the owner's rules: no AI-service key anywhere, and data, not recommendations: no verdicts,
no "best", no "go now"). The input is what `GET /api/terrain/<id>/changes` serves (see `terrain.window_changes`) and, for the age of
the status, `GET /api/terrain/<id>`. Names come from a resort's feed, which we do not control: they are cleaned before they go into
a caption and never into a path or a command line."""
from __future__ import annotations

import re

SITE_NAME = "Rockies snow outlook"
SHORT_MAX = 280                                    # X and Bluesky
TITLE_MAX = 300                                    # Reddit
NAMES_SHOWN = 8
NAME_MAX = 40

# the resort's own colour for a run, in the order a skier reads them
DIFFS = (("green", "green"), ("blue", "blue"), ("black", "black"), ("dbl", "double black"), ("park", "terrain park"))

CREDIT = ("Open/closed status is read from the resort's own public status feed. Map: OpenStreetMap contributors (ODbL), "
          "USGS aerial imagery (snow shown by elevation, not observed), USGS 3DEP elevation. Not affiliated with the resort.")


def clean(name: object) -> str:
    """A feed's name made safe to print: no control characters or line breaks, one space between words, at most NAME_MAX characters."""
    s = re.sub(r"[\x00-\x1f\x7f-\x9f  ]+", " ", str(name or ""))
    s = " ".join(s.split())
    return s if len(s) <= NAME_MAX else s[:NAME_MAX - 1].rstrip() + "…"


def md(text: str) -> str:
    """Markdown-escaped, so a run called "*Hot* [Rod]" cannot format or link the post."""
    return re.sub(r"([\\`*_\[\]#+\->|~<])", r"\\\1", text)


def count(n: int, one: str, many: str | None = None) -> str:
    return f"{n} {one if n == 1 else (many or one + 's')}"


def ago_text(seconds: float | None) -> str | None:
    """"38 min ago", "3 h ago", "2 days ago"; None when unknown."""
    if seconds is None or seconds < 0:
        return None
    if seconds < 90:
        return "just now"
    if seconds < 5400:
        return f"{round(seconds / 60)} min ago"
    if seconds < 172800:
        return f"{round(seconds / 3600)} h ago"
    return f"{round(seconds / 86400)} days ago"


def summarize(window: dict) -> dict:
    """{"runs": n, "lifts": n, "by": {difficulty colour: n}, "names": [cleaned names], "closed_runs": n, "closed_lifts": n} for one window."""
    runs = [o for o in window.get("opened", []) if o.get("kind") == "trail"]
    lifts = [o for o in window.get("opened", []) if o.get("kind") == "lift"]
    by = {key: sum(1 for r in runs if r.get("difficulty") == key) for key, _ in DIFFS}
    return {"runs": len(runs), "lifts": len(lifts), "by": {k: v for k, v in by.items() if v},
            "names": [clean(o["name"]) for o in lifts + runs],
            "closed_runs": sum(1 for c in window.get("closed", []) if c.get("kind") == "trail"),
            "closed_lifts": sum(1 for c in window.get("closed", []) if c.get("kind") == "lift")}


def _what(s: dict) -> str:
    """"12 runs and 2 lifts", "1 run", "2 lifts"; "nothing new" when none."""
    bits = ([count(s["runs"], "run")] if s["runs"] else []) + ([count(s["lifts"], "lift")] if s["lifts"] else [])
    return " and ".join(bits) or "nothing new"


def _colours(s: dict) -> str:
    label = dict(DIFFS)
    return ", ".join(f"{n} {label[k]}" for k, n in s["by"].items())


def _names(s: dict, esc=lambda t: t) -> str:
    shown = [esc(n) for n in s["names"][:NAMES_SHOWN]]
    more = len(s["names"]) - len(shown)
    return ", ".join(shown) + (f" and {more} more" if more > 0 else "")


def _fit(options: list[str], limit: int) -> str:
    """The first (richest) option that fits, else the last one cut at a word."""
    for o in options:
        if len(o) <= limit:
            return o
    last = options[-1]
    return last[:limit - 1].rsplit(" ", 1)[0].rstrip(",;:") + "…"


def build(resort: str, changes: dict, view: dict | None = None, site: str | None = None, status_age: str | None = None,
          site_name: str = SITE_NAME) -> dict:
    """{"title": str, "reddit": markdown body, "short": plain text under 280 characters, "facts": the numbers behind them}.
    `resort` is the resort's name; `site` the public address for the link (left out when not given: no address is invented)."""
    resort = clean(resort)
    wins = changes.get("windows") or []
    sums = [(w, summarize(w)) for w in wins]
    facts = {"resort": resort, "today": changes.get("today"),
             "windows": [{"key": w["key"], "label": w["label"], "base": w["base"], **s} for w, s in sums]}

    if not sums:
        line = f"{resort}: no earlier day of terrain status to compare with yet."
        return {"title": line, "reddit": f"{line}\n\n{CREDIT}", "short": _fit([line], SHORT_MAX), "facts": facts}

    parts = [f"{_what(s)} opened {w['label']}" if s["runs"] or s["lifts"] else f"nothing new {w['label']}" for w, s in sums]
    title = _fit([f"{resort}: " + "; ".join(parts), f"{resort}: {parts[0]}"], TITLE_MAX)

    body = []
    for w, s in sums:
        head = f"**{md(w['label'][0].upper() + w['label'][1:])}** ({_what(s)} opened)" if s["runs"] or s["lifts"] else f"**{md(w['label'][0].upper() + w['label'][1:])}**: nothing new opened"
        row = head
        if s["runs"] and s["by"]:
            row += f" - runs: {_colours(s)}"
        if s["names"]:
            row += f"\n\n{_names(s, md)}"
        if s["closed_runs"] or s["closed_lifts"]:
            row += f"\n\nAlso closed {w['label']}: " + " and ".join(
                ([count(s["closed_runs"], "run")] if s["closed_runs"] else []) + ([count(s["closed_lifts"], "lift")] if s["closed_lifts"] else []))
        body.append(row)
    notes = []
    if status_age:
        notes.append(f"Status last checked {status_age}.")
    if view and view.get("daily_runs"):
        notes.append("This resort's run status is one snapshot a day.")
    link = f"\n\nLive map: {site}" if site else ""
    reddit = "\n\n".join(body) + ("\n\n" + " ".join(notes) if notes else "") + f"\n\n{CREDIT} Made with {site_name}.{link}"

    first = parts[0]
    both = "; ".join(parts)
    tail = f" {site}" if site else ""
    short = _fit([f"{resort}: {both}.{tail}", f"{resort}: {both}.", f"{resort}: {first}.{tail}", f"{resort}: {first}."], SHORT_MAX)
    return {"title": title, "reddit": reddit, "short": short, "facts": facts}
