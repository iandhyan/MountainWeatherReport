"""The site is honest with a visitor: it says when reads are paused instead of retrying forever, how old the newest run is, what the
data is and is not, and each page names itself. Source-level checks for the browser code (the behaviour needs a browser), real
requests for the server side."""
import asyncio
import importlib
import json
import re
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
SHELL = (ROOT / "static" / "js" / "shell.js").read_text(encoding="utf-8")
CSS = (ROOT / "static" / "css" / "app.css").read_text(encoding="utf-8")
PAGES = sorted((ROOT / "static" / "pages").glob("*.html"))


def body(signature: str, source: str = SHELL) -> str:
    start = source.index(signature)
    return source[start:source.index("\n}\n", start) + 3]


# ---------- a paused read is a message, not a retry loop ----------
def test_a_paused_503_is_told_apart_from_a_loading_503():
    api = body("async function api(")
    assert "detail.paused" in api and "paused: true" in api and "Retry-After" in api
    assert api.index("paused: true") < api.index("loading: true")            # the paused answer is checked first


def test_a_paused_answer_never_goes_back_to_waiting():
    render = SHELL[SHELL.index("async function render()"):SHELL.index("function showBanner")]
    assert "e.paused" in render and render.index("e.paused") < render.index("showBanner(e.message")
    assert "showPaused(e)" in SHELL[SHELL.index("async function start("):]       # also when /api/meta is the one that is paused
    assert "e.reason.paused" in SHELL                                            # and a stray one is never painted as "Request failed"
    assert "free-tier limit" in body("function showPaused(")


def test_the_server_marks_a_paused_read_the_way_the_page_reads_it():
    from app.egress import EgressPaused
    import app.main as main
    resp = asyncio.run(main._reads_paused(None, EgressPaused("budget spent")))
    assert resp.status_code == 503 and resp.headers["Retry-After"] == "3600"
    assert json.loads(resp.body)["detail"]["paused"] is True


def test_an_error_banner_has_a_sentence_and_a_way_to_try_again():
    banner = body("function showBanner(")
    assert "Something went wrong" in banner and "Try again" in banner and "render()" in banner
    assert "Request failed" not in SHELL


# ---------- the age of the data ----------
def test_the_newest_run_shows_its_age_and_goes_amber_then_red():
    assert re.search(r"STALE_WARN_H = 12, STALE_BAD_H = 24", SHELL)
    chip = body("function updateChip(")
    assert "runAge(latest)" in chip and "data-level" in chip and "foot-run" in chip   # the bar's chip is hidden on a phone: the footer repeats it
    for level in ("late", "old"):
        assert f'.chip[data-level="{level}"]' in CSS and f'.site-foot .foot-run[data-level="{level}"]' in CSS
    assert "--storm" in CSS and "background: #" not in CSS[CSS.index('.chip[data-level="late"]'):CSS.index(".banner .muted")]   # tokens, not typed colours


def test_the_web_tier_does_not_promise_a_retry_it_cannot_make():
    wait = body("async function waitReady(")
    assert "st.role !== 'web'" in wait and "Retrying every 30 minutes" in wait


# ---------- credits and limits ----------
def test_every_page_carries_the_credits_and_the_disclaimer():
    footer = body("function siteFooter(")
    for needle in ("Open-Meteo.com", "NRCS SNOTEL", "OpenStreetMap", "not an official forecast", "avalanche", "weather.gov"):
        assert needle in footer, needle
    assert "siteFooter()" in body("function buildChrome(")                       # every page builds its chrome through here
    for page in ("radar", "terrain", "pattern"):                                 # the full-screen maps keep their own credits and the whole screen
        assert f'body[data-page="{page}"] .site-foot' in CSS
    assert "body.embed .site-foot" in CSS


def test_outside_links_in_the_footer_cannot_reach_the_opener():
    assert "rel: 'noopener'" in body("function siteFooter(")


# ---------- each page names itself ----------
def test_the_tab_title_follows_the_page_heading():
    assert "document.title =" in body("function setTitle(")


@pytest.mark.parametrize("page", PAGES, ids=lambda p: p.stem)
def test_every_page_has_a_description_and_share_tags(page):
    html = page.read_text(encoding="utf-8")
    assert re.search(r'<meta name="description" content="[^"]{40,200}">', html)
    for tag in ("og:title", "og:description", "og:type", "og:site_name"):
        assert f'property="{tag}"' in html, tag
    assert "http" not in re.search(r"<head>.*?</head>", html, re.S).group(0).replace("http://www.w3.org/2000/svg", "").replace("https://schema.org", "")   # nothing is loaded from outside


# ---------- crawlers ----------
@pytest.fixture
def web(tmp_path, monkeypatch):
    import app.config
    for k, v in {"SNOW_ARCHIVE": str(tmp_path / "a.db"), "SNOW_DB_URL": " ", "SNOW_OFFLINE": "1", "SNOW_ROLE": "all", "SNOW_POLL": "0",
                 "SNOW_CACHE_DIR": "", "SNOW_STORAGE": "local", "SNOW_RADAR": "0"}.items():
        monkeypatch.setenv(k, v)
    importlib.reload(app.config)
    sys.modules.pop("app.main", None)
    main = importlib.import_module("app.main")
    from fastapi.testclient import TestClient
    yield TestClient(main.app)
    sys.modules.pop("app.main", None)
    monkeypatch.undo()
    importlib.reload(app.config)


def test_robots_lets_the_pages_in_and_keeps_the_api_out(web):
    r = web.get("/robots.txt")
    assert r.status_code == 200 and r.headers["content-type"].startswith("text/plain")
    assert "Disallow: /api/" in r.text and "Disallow: /\n" not in r.text
