"""Caption text for the share clips (app/sharetext.py): facts only, safe names, within each platform's length."""
from __future__ import annotations

import re

from app import sharetext as st


def win(key, label, opened=(), closed=(), base="2026-12-16", merged=False):
    return {"key": key, "label": label, "base": base, "merged": merged, "ids": [],
            "opened": [{"kind": k, "name": n, "difficulty": d} for k, n, d in opened], "closed": [{"kind": k, "name": n} for k, n in closed]}


TWO = {"id": "winter-park", "today": "2026-12-17", "windows": [
    win("yesterday", "since yesterday", [("lift", "Zephyr Express", None), ("trail", "Sleepers", "blue"), ("trail", "Hot Rod", "black")]),
    win("sunday", "since Sunday", [("lift", "Zephyr Express", None), ("trail", "Sleepers", "blue"), ("trail", "Hot Rod", "black"), ("trail", "Mary Jane", "green")],
        closed=[("trail", "Cranmer")]),
]}


def test_the_title_counts_runs_and_lifts_for_both_windows():
    out = st.build("Winter Park", TWO)
    assert out["title"] == "Winter Park: 2 runs and 1 lift opened since yesterday; 3 runs and 1 lift opened since Sunday"
    assert out["facts"]["windows"][1]["by"] == {"green": 1, "blue": 1, "black": 1}


def test_singular_and_plural_and_nothing_new():
    one = {"today": "d", "windows": [win("yesterday", "since yesterday", [("trail", "Sleepers", None)])]}
    assert "1 run opened" in st.build("X", one)["title"]
    none = {"today": "d", "windows": [win("yesterday", "since yesterday")]}
    assert st.build("X", none)["title"] == "X: nothing new since yesterday"


def test_the_body_lists_names_colours_closures_and_credits():
    body = st.build("Winter Park", TWO, status_age="38 min ago")["reddit"]
    assert "Since yesterday" in body and "Zephyr Express" in body and "1 green, 1 blue, 1 black" in body
    assert "Also closed since Sunday: 1 run" in body
    assert "Status last checked 38 min ago." in body and "OpenStreetMap" in body and "Not affiliated with the resort" in body


def test_the_link_is_only_there_when_given():
    assert "Live map" not in st.build("Winter Park", TWO)["reddit"]
    out = st.build("Winter Park", TWO, site="https://example.org/terrain?resort=winter-park")
    assert "Live map: https://example.org/terrain?resort=winter-park" in out["reddit"]
    assert out["short"].endswith("https://example.org/terrain?resort=winter-park")


def test_the_short_text_fits_even_with_a_long_link_and_many_openings():
    many = {"today": "d", "windows": [win("yesterday", "since yesterday", [("trail", f"Run {i}", "blue") for i in range(40)]),
                                      win("sunday", "since Sunday", [("trail", f"Run {i}", "blue") for i in range(60)])]}
    out = st.build("A Very Long Resort Name Indeed", many, site="https://example.org/" + "x" * 150)
    assert len(out["short"]) <= st.SHORT_MAX and len(out["title"]) <= st.TITLE_MAX
    assert out["short"].startswith("A Very Long Resort Name Indeed: ")


def test_no_earlier_day_says_so_instead_of_inventing_numbers():
    out = st.build("Winter Park", {"today": "2026-12-17", "windows": []})
    assert "no earlier day" in out["title"] and out["facts"]["windows"] == []


def test_a_feed_name_cannot_break_a_line_format_a_post_or_run_long():
    evil = "*Hot*\n\n[Rod](http://x.example) \x07" + "z" * 100
    out = st.build("Winter Park", {"today": "d", "windows": [win("yesterday", "since yesterday", [("trail", evil, "blue")])]})
    assert "\x07" not in out["reddit"] and "\x07" not in out["short"]
    assert "[Rod](" not in out["reddit"] and r"\*Hot\*" in out["reddit"]
    assert max(len(n) for n in out["facts"]["windows"][0]["names"]) <= st.NAME_MAX
    assert "\n" not in out["title"] and "\n" not in out["short"]


def test_no_verdicts_or_advice_anywhere_in_a_caption():
    out = st.build("Winter Park", TWO, status_age="3 h ago", site="https://example.org")
    text = " ".join([out["title"], out["reddit"], out["short"]]).lower()
    for word in ("best", "epic", "go now", "must", "perfect", "amazing", "powder day", "worth", "recommend", "don't miss", "hurry"):
        assert word not in text, word


def test_the_daily_snapshot_resorts_say_so():
    body = st.build("Vail", TWO, view={"daily_runs": True})["reddit"]
    assert "one snapshot a day" in body


def test_ago_text():
    assert st.ago_text(30) == "just now" and st.ago_text(38 * 60) == "38 min ago" and st.ago_text(3 * 3600) == "3 h ago"
    assert st.ago_text(3 * 86400) == "3 days ago" and st.ago_text(None) is None and st.ago_text(-5) is None


def test_the_module_does_no_io_and_calls_no_model():
    src = open(st.__file__, encoding="utf-8").read()
    assert not re.search(r"^\s*(import|from)\s+(requests|httpx|urllib|socket|anthropic|subprocess|os)\b", src, re.M)
