"""Settings live in localStorage, so the address bar and the links between pages stay short; a long link is built only on request."""
import re
from pathlib import Path

JS = Path(__file__).resolve().parent.parent / "static" / "js"
SHELL = (JS / "shell.js").read_text(encoding="utf-8")


def body(source: str, signature: str) -> str:
    """The text of one top-level function, from its signature to the closing brace in column 0."""
    start = source.index(signature)
    return source[start:source.index("\n}\n", start) + 3]


def test_no_page_links_carry_the_settings_query():
    for path in JS.glob("*.js"):
        text = path.read_text(encoding="utf-8")
        for line in text.splitlines():
            if "settingsQuery" in line:
                assert path.name == "shell.js", f"{path.name}: {line.strip()}"        # only the shell builds it (for the share link)


def test_saving_settings_does_not_write_them_into_the_address_bar():
    save = body(SHELL, "function saveState()")
    assert "store.set('snow.settings'" in save                                       # they persist in the browser...
    assert "settingsQuery" not in save                                               # ...not in the URL
    assert "Object.values(KEYS)" in save and "q.delete(key)" in save                  # a link that arrived with settings is tidied


def test_view_parameters_survive_the_tidy_up():
    save = body(SHELL, "function saveState()")
    assert "new URLSearchParams(location.search)" in save                            # starts from the current address, so tab/day/r stay


def test_a_copy_link_button_builds_the_full_link_on_request():
    share = body(SHELL, "function shareUrl()")
    assert "settingsQuery()" in share and "location.search" in share                  # settings plus the view's own parameters
    assert "id: 'copy-link'" in SHELL and "navigator.clipboard.writeText" in SHELL


def test_links_between_resort_pages_are_plain():
    for name, pattern in (("resorts.js", r"/resort/\$\{id\}`"), ("outlook.js", r"/resort/\$\{id\}`"), ("radar.js", r"/resort/\$\{r\.id\}`"),
                          ("changes.js", r"/resort/\$\{id\}\?tab=changes`")):
        assert re.search(pattern, (JS / name).read_text(encoding="utf-8")), name


def test_an_incoming_link_with_settings_is_still_read():
    load = body(SHELL, "function loadState()")
    assert "new URLSearchParams(location.search)" in load and "Object.entries(KEYS)" in load
