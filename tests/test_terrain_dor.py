"""New England's status feeds: the Killington / Pico page adapter (app/terrain_feeds/dor_html.py) and the snow report that
comes with the Boyne resorts' ReportPal answer (app/terrain_feeds/reportpal.py). Network-free; the markup is the real page's, trimmed."""
import pytest

from app import snowreport, terrain
from app.terrain_feeds import dor_html, reportpal

ICON = '<span class="lift-type"><svg viewBox="0 0 1 1"><title>Quad</title><path d="M0 0"/></svg></span>'


def lift(name, status):
    return (f'<div class="item lift-card lift-row" data-lift-status="{status}" data-lift-type="Quad"><div class="lift-card-main">'
            f'<div class="lift-name">{ICON}{name}</div><span class="lift-hours">8am - 4pm</span></div></div>')


def trail(name, status, diff="blue", type_="alpine_trail", features=""):
    return (f'<div class="item trail-card trail-row" data-type="{type_}" data-difficulty="{diff}" data-trail-status="{status}" '
            f'data-filter-values="trail-difficulty::{diff}|trail-status::{status}{features}"><div class="trail-card-main">'
            f'<div class="trail-name-wrap"><span class="trail-name">{name}</span></div></div></div>')


PAGE = ('<div class="item-notes dor-bar-notes">Season passes on sale</div><section id="dorDashboard">'
        + lift("North Ridge Quad", "expected") + lift("Needle&#039;s Eye Express Quad", "closed")
        + trail("East Fall - Upper", "open", features="|trail-feature::groomed") + trail("Superstar", "closed", "double_black")
        + trail("The Stash", "open", "black", "terrain_park_trail") + trail("Up Route", "open", "green", "uphill_trail")
        + lift("North Ridge Quad", "open")                                 # listed again under its area
        + "</section>")


def test_the_page_is_read_into_lifts_and_trails():
    items = {(i["kind"], i["name"]): i for i in dor_html.items_of(PAGE)}
    assert set(items) == {("lift", "North Ridge Quad"), ("lift", "Needle's Eye Express Quad"), ("trail", "East Fall - Upper"),
                          ("trail", "Superstar"), ("trail", "The Stash")}                  # no uphill route
    assert items[("lift", "North Ridge Quad")]["status"] == "open"                          # the more open of the two entries
    assert items[("lift", "Needle's Eye Express Quad")]["status"] == "closed"
    assert dor_html.items_of(PAGE.replace('data-lift-status="open"', 'data-lift-status="expected"'))[0]["status"] == "scheduled"
    east = items[("trail", "East Fall - Upper")]
    assert (east["status"], east["difficulty"], east["groomed"], east["note"]) == ("open", "blue", True, "")
    assert items[("trail", "Superstar")]["difficulty"] == "dbl" and items[("trail", "Superstar")]["groomed"] is False
    assert items[("trail", "The Stash")]["difficulty"] == "park"


@pytest.mark.parametrize("page", ["<html><body>Down for maintenance</body></html>", lift("Only Lifts", "open"), trail("Only Runs", "open")])
def test_a_changed_page_raises_so_the_last_document_is_kept(page):
    with pytest.raises(ValueError):
        dor_html.items_of(page)


def test_the_adapter_is_found_by_its_kind_and_reads_text():
    class Fake:
        def get_text(self, url, params, kind, label):
            assert url == "https://example.invalid/status" and kind == "meta"
            return PAGE

    fetch = terrain.make_adapter({"kind": "dor_html", "url": "https://example.invalid/status"})
    assert len(fetch(Fake())) == 5


# ---------- the Boyne snow report ----------
def conditions(base="0", season="14", day="0", two="14"):
    val = lambda v: {"inches": v, "centimeters": "0"}          # noqa: E731
    return {"updated": "2026-12-18T20:50:01Z", "commentsUpdated": "2026-12-18T20:35:21Z",
            "facilities": {"areas": {"area": [{"lifts": {"lift": [{"name": "Quad", "status": "Open"}]},
                                                "trails": {"trail": [{"name": "Run", "status": "Open", "difficulty": "blue"}]}}]}},
            "currentConditions": {"resortLocations": {"location": [{"primarySurface": "Powder", "snow24Hours": val(day), "snow48Hours": val(two),
                                                                     "snow7Days": val(two), "snowSeasonTotal": val(season), "base": val(base)}]}}}


def report(doc):
    rows = [i for i in reportpal.items_of(doc) if i["kind"] == "snow_report"]
    return rows[0]["report"] if rows else None


def test_the_reportpal_answer_carries_the_resorts_own_snow_report():
    r = report(conditions())
    assert r["all"] == {"new24_in": 0, "new48_in": 14, "new7d_in": 14} and r["season_in"] == 14       # a base of 0 means "not measured"
    assert r["conditions"] == "Powder" and r["areas"] == {} and r["headline"] is None
    assert r["reported"] == pytest.approx(1797626121, abs=1)                                            # when the resort wrote, not now
    assert report(conditions(base="18"))["all"]["base_in"] == 18
    assert snowreport._day_row(report(conditions(base="18")))["base_in"] == 18


def test_no_numbers_means_no_report():
    assert report(conditions(base=None, season=None, day=None, two=None)) is None
    doc = conditions()
    del doc["currentConditions"]
    assert report(doc) is None
    assert [i["kind"] for i in reportpal.items_of(doc)] == ["lift", "trail"]


def test_the_snow_report_row_is_stored_beside_the_terrain_not_in_it(tmp_path):
    from app.archive import Archive

    class Fake:
        def get_json(self, url, params, kind, label):
            return conditions()

    a = Archive(tmp_path / "a.db")
    terrain.poll(a, Fake(), "sunday-river", now=1797626200.0)
    assert [i["name"] for i in terrain.load(a, "sunday-river")["items"]] == ["Quad", "Run"]
    assert snowreport.view(a, "sunday-river")["report"]["season_in"] == 14
