"""The site's name is Rope Drop Report, and every page says it is about skiing and snow: "rope drop" alone is mostly a theme-park term."""
import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
PAGES = sorted((ROOT / "static" / "pages").glob("*.html"))
SKI_WORDS = ("ski", "snow")


@pytest.mark.parametrize("page", PAGES, ids=lambda p: p.stem)
def test_each_page_head_names_the_site_and_says_ski_or_snow(page):
    head = re.search(r"<head>.*?</head>", page.read_text(encoding="utf-8"), re.S).group(0)
    assert "Rockies snow" not in head
    title = re.search(r"<title>(.*?)</title>", head).group(1)
    desc = re.search(r'<meta name="description" content="([^"]*)"', head).group(1)
    assert "Rope Drop Report" in title or page.stem == "outlook" and "Rope Drop Report" in title
    assert any(w in (title + " " + desc).lower() for w in SKI_WORDS)
    assert 'property="og:site_name" content="Rope Drop Report"' in head
    kw = re.search(r'<meta name="keywords" content="([^"]*)"', head).group(1).lower()
    assert "ski" in kw and "snow" in kw


def test_the_home_page_says_what_the_site_is_without_javascript():
    html = (ROOT / "static" / "pages" / "outlook.html").read_text(encoding="utf-8")
    assert "<noscript>" in html and "ski" in re.search(r"<noscript>.*?</noscript>", html, re.S).group(0).lower()
    assert '"@type":"WebSite"' in html and '"name":"Rope Drop Report"' in html


def test_the_old_name_is_gone_from_the_front_end_and_app():
    for path in [*(ROOT / "static" / "js").glob("*.js"), *(ROOT / "app").glob("*.py"), *PAGES]:
        assert "Rockies snow" not in path.read_text(encoding="utf-8"), path.name


def test_the_tab_title_and_brand_use_the_new_name():
    shell = (ROOT / "static" / "js" / "shell.js").read_text(encoding="utf-8")
    assert "'Rope Drop Report')" in shell and "· Rope Drop Report`" in shell
    assert "setTitle('Overview', null, 'Rope Drop Report: ski" in (ROOT / "static" / "js" / "outlook.js").read_text(encoding="utf-8")
    assert "snow forecast and open terrain · Rope Drop Report" in (ROOT / "static" / "js" / "resort.js").read_text(encoding="utf-8")
