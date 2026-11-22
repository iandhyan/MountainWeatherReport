"""The Refresh button waits for the server instead of failing: 'Waiting…' while the forecast loads, gone where refresh is not allowed."""
from pathlib import Path

SHELL = (Path(__file__).resolve().parent.parent / "static" / "js" / "shell.js").read_text(encoding="utf-8")


def fn(signature: str) -> str:
    start = SHELL.index(signature)
    return SHELL[start:SHELL.index("\n}\n", start) + 3]


def test_the_button_starts_disabled_and_says_it_is_waiting():
    chrome = fn("function buildChrome()")
    line = next(l for l in chrome.splitlines() if "id: 'check-now'" in l)
    assert "disabled: true" in line and "'Waiting…'" in line


def test_a_site_that_never_allows_refresh_loses_the_button_while_the_forecast_is_still_loading():
    wait = fn("async function waitReady()")
    assert wait.index("refreshButton()") < wait.index("if (st.ready) return")           # not only after it has loaded
    btn = fn("function refreshButton()")
    assert "STATUS.can_refresh === false" in btn and "display = 'none'" in btn


def test_the_button_is_enabled_once_the_server_is_ready_and_pages_that_do_not_wait_are_not_held_up():
    btn = fn("function refreshButton()")
    assert "rb.disabled = waiting" in btn and "'Waiting…' : 'Refresh'" in btn
    assert "PAGE.needsData === false" in btn                                              # radar and pattern never wait for the forecast
    assert "if (!rb || checking) return" in btn                                           # does not overwrite 'Refreshing…'


def test_a_403_is_not_reported_as_an_error():
    check = fn("async function checkNow()")
    assert "r.status === 403" in check and "can_refresh: false" in check
    assert check.index("r.status === 403") < check.index("throw new Error")             # handled before the generic HTTP error
    assert "finally { checking = false; refreshButton(); }" in check                      # the button is put right again either way


def test_updating_the_status_chip_also_settles_the_button():
    assert "refreshButton();" in fn("function updateChip()")
