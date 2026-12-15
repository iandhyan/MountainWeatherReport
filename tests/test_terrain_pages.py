"""The page-reading and ReportPal adapters for Utah (Snowbasin, Brighton), with trimmed copies of what those sites return."""
import pytest

from app import terrain
from app.terrain_feeds import reportpal, snowbasin_status


def _cell(text, icons="", sr=""):
    spans = "".join(f'<span class="mc__icon mc__icon-{i}"></span>' for i in icons.split())
    hidden = f'<span class="sr-only">{sr}</span>' if sr else ""
    return f'<td class="mc__table-cell">{spans}<span>{text}</span>{hidden}</td>'


SNOWBASIN = (
    '<html><table class="mc__table mc-lifts__table"><thead><tr><th>Lift Name</th><th>Lift Type</th><th>Status</th><th>Hours</th></tr></thead><tbody>'
    f'<tr><td>Allen Peak Tram</td>{_cell("", "gondola")}{_cell("Lift Closed", "closed")}<td>9:00 AM - 3:30 PM</td></tr>'
    f'<tr><td>Needles Gondola</td>{_cell("", "gondola")}{_cell("Lift Open", "open")}<td>9:00 AM - 4:00 PM</td></tr></tbody></table>'
    '<table class="mc__table mc-trails__table js-mc-trails__table"><thead><tr><th>Trail Name</th><th>Status</th><th>Trail Name</th><th>Status</th></tr></thead><tbody>'
    f'<tr>{_cell("Easter Bowl Gate", "difficult")}{_cell("Trail Closed", "closed")}<td></td><td></td></tr>'
    f'<tr>{_cell("Deane&#39;s", "difficult")}{_cell("Trail Open", "open")}{_cell("Groomed", "groomed")}<td></td></tr>'
    f'<tr>{_cell("Middle Bowl Traverse", "moderate")}{_cell("Trail Open", "open")}{_cell("Porky Face", "easy")}{_cell("Trail Closed", "closed")}</tr>'
    f'<tr>{_cell("The Flank", "most-difficult")}{_cell("Trail Closed", "closed")}<td></td><td></td></tr>'
    f'<tr>{_cell("Orson&#39;s", "terrain-park")}{_cell("Trail Open", "open")}<td></td><td></td></tr>'
    '</tbody></table></html>'
)


class FakeClient:
    def __init__(self, payload):
        self.payload, self.calls = payload, []

    def get_text(self, url, params, kind, label):
        self.calls.append(url)
        return self.payload

    def get_json(self, url, params, kind, label):
        self.calls.append((url, params))
        return self.payload


def test_snowbasin_reads_the_report_tables():
    items = snowbasin_status.adapter({"url": "https://example.test/report"})(FakeClient(SNOWBASIN))
    by = {(i["kind"], i["name"]): i for i in items}
    assert by[("lift", "Needles Gondola")]["status"] == "open" and by[("lift", "Allen Peak Tram")]["status"] == "closed"
    assert by[("trail", "Deane's")]["status"] == "open" and by[("trail", "Deane's")]["difficulty"] == "black" and by[("trail", "Deane's")]["groomed"] is True
    assert by[("trail", "Porky Face")]["difficulty"] == "green" and by[("trail", "Porky Face")]["status"] == "closed"   # the second name/status pair of a row
    assert by[("trail", "The Flank")]["difficulty"] == "dbl" and by[("trail", "Orson's")]["difficulty"] == "park"
    assert ("trail", "Easter Bowl Gate") not in by                                                                      # a backcountry gate, not a run
    assert ("lift", "Lift Name") not in by and ("trail", "Trail Name") not in by                                         # header rows


def test_snowbasin_raises_on_a_changed_page():
    with pytest.raises(ValueError):
        snowbasin_status.items_of("<html><p>maintenance</p></html>")
    with pytest.raises(ValueError):                                       # lifts but no trails
        snowbasin_status.items_of(SNOWBASIN.split("</table>")[0] + "</table></html>")


REPORTPAL = {"facilities": {"areas": {"area": [
    {"name": "Majestic", "lifts": {"lift": [{"name": "Majestic", "status": "Open", "comment": "Closes at 3:30 PM for race training."}]},
     "trails": {"trail": [
         {"name": "Pacific Highway", "status": "Open", "difficulty": "Blue", "groomed": True, "uphill": None, "comment": None},
         {"name": "Wolverine", "status": "Closed", "difficulty": "Double Black", "groomed": False, "uphill": None, "comment": None},
         {"name": "Skin Track", "status": "Open", "difficulty": "Green", "groomed": False, "uphill": True, "comment": None}]},
     "freestyleTerrain": {"parks": None, "pipes": None}},
    {"name": "Terrain Park", "lifts": None, "trails": None,
     "freestyleTerrain": {"parks": {"park": [{"name": "My-O-My", "status": "Closed", "difficulty": "Large", "comment": None}]}, "pipes": None}},
    {"name": "Crest 6", "lifts": {"lift": [{"name": "Majestic", "status": "Closed", "comment": None}]}, "trails": {"trail": [
        {"name": "Pacific Highway", "status": "Closed", "difficulty": "Blue", "groomed": False, "uphill": None, "comment": None}]}}]}}}


def test_reportpal_items_and_null_areas():
    items = reportpal.adapter({"url": "https://example.test/api", "params": {"resortName": "br"}})(FakeClient(REPORTPAL))
    by = {(i["kind"], i["name"]): i for i in items}
    assert by[("lift", "Majestic")]["status"] == "open" and by[("lift", "Majestic")]["note"].startswith("Closes at 3:30 PM")
    assert by[("trail", "Pacific Highway")]["status"] == "open" and by[("trail", "Pacific Highway")]["difficulty"] == "blue"      # two areas list it: the open one wins
    assert by[("trail", "Wolverine")]["difficulty"] == "dbl" and by[("trail", "My-O-My")]["difficulty"] == "park"
    assert ("trail", "Skin Track") not in by                                                                                      # uphill route
    assert len([i for i in items if i["name"] == "Pacific Highway"]) == 1


def test_reportpal_passes_its_query_and_raises_on_a_changed_shape():
    client = FakeClient(REPORTPAL)
    reportpal.adapter({"url": "https://example.test/api", "params": {"resortName": "br", "useReportPal": "true"}})(client)
    assert client.calls == [("https://example.test/api", {"resortName": "br", "useReportPal": "true"})]
    with pytest.raises(ValueError):
        reportpal.items_of({"facilities": {}})
    with pytest.raises(ValueError):
        reportpal.items_of({})


@pytest.mark.parametrize("rid", ["snowbasin", "brighton"])
def test_the_utah_resorts_use_these_adapters(rid):
    assert terrain.load_config(rid)["feed"]["kind"] in ("snowbasin_status", "reportpal")
    assert callable(terrain.PROVIDERS[rid])


# ---- Telluride ----
TELLURIDE = (
    '<html><table id="tsr-report-app-lift-table"><thead><tr><th>Status</th><th>Name</th><th>Area</th><th>Hours</th></tr></thead><tbody>'
    '<tr><td><span class="tsr-report-app-icon-open"></span></td><td>Chondola</td><td>Meadows</td><td>9:00am - 4:00pm</td></tr>'
    '<tr><td><span class="tsr-report-app-icon-closed"></span></td><td>Oak Street Lift</td><td>Front Side</td><td>9:00am - 1:30pm</td></tr></tbody></table>'
    '<div class="tsr-report-app-trail-list"><div class="tsr-report-app-trail-list-lift"><h4>Chondola</h4><div class="tsr-report-app-trail-list-trails">'
    '<p class="tsr-report-app-trail-list-trail" data-level="novice" data-groomed="1" data-hold="0" data-closed="0">'
    '<span class="tsr-report-app-level" data-level="novice"></span><span>Meadows &#8211; South</span>'
    '<span><span class="tsr-report-app-icon-open"></span><span class="tsr-report-app-icon-groomed"></span></span></p>'
    '<p class="tsr-report-app-trail-list-trail" data-level="extreme" data-groomed="0" data-hold="0" data-closed="1">'
    '<span class="tsr-report-app-level" data-level="extreme"></span><span>Misty Maiden \ufffd Upper</span>'
    '<span><span class="tsr-report-app-icon-closed"></span></span></p>'
    '</div></div><div class="tsr-report-app-trail-list-lift"><h4>Oak Street Lift <span><span class="tsr-report-app-icon-closed"></span></span></h4>'
    '<div class="tsr-report-app-trail-list-trails">'
    '<p class="tsr-report-app-trail-list-trail" data-level="advanced_intermediate" data-groomed="0" data-hold="0" data-closed="0">'
    '<span class="tsr-report-app-level" data-level="advanced_intermediate"></span><span>Misty Maiden \ufffd Lower</span>'
    '<span><span class="tsr-report-app-icon-open"></span><span class="tsr-report-app-icon-hike"></span></span></p>'
    '</div></div></div></html>'
)


def test_telluride_reads_the_lift_table_and_the_run_list():
    from app.terrain_feeds import telluride_status
    items = telluride_status.adapter({"url": "https://example.test/snow-report/"})(FakeClient(TELLURIDE))
    by = {(i["kind"], i["name"]): i for i in items}
    assert by[("lift", "Chondola")]["status"] == "open" and by[("lift", "Oak Street Lift")]["status"] == "closed"
    assert by[("trail", "Meadows \u2013 South")]["difficulty"] == "green" and by[("trail", "Meadows \u2013 South")]["groomed"] is True
    # sections collapse to one run that takes the most open section ("Upper" is closed, "Lower" is open, hike-to terrain)
    assert by[("trail", "Misty Maiden")]["status"] == "open" and by[("trail", "Misty Maiden")]["difficulty"] == "blue"
    assert by[("trail", "Misty Maiden")]["note"] == "Hike-to terrain"
    assert len([i for i in items if i["name"].startswith("Misty")]) == 1


def test_telluride_raises_on_a_changed_page():
    from app.terrain_feeds import telluride_status
    with pytest.raises(ValueError):
        telluride_status.items_of("<html>maintenance</html>")
