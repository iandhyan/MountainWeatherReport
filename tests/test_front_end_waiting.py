"""The waiting UI keeps its promises: motion is optional, nothing is fetched from outside, and every page that waits uses it."""
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CSS = (ROOT / "static" / "css" / "app.css").read_text(encoding="utf-8")
SHELL = (ROOT / "static" / "js" / "shell.js").read_text(encoding="utf-8")


def test_spinner_and_skeleton_animation_stop_under_reduced_motion():
    block = CSS[CSS.rindex("@media (prefers-reduced-motion: reduce) {"):]
    for part in (".spin .ring", ".busy-bar", ".sk "):
        assert part in block


def test_waiting_ui_is_built_in_without_outside_requests():
    assert "http" not in CSS[CSS.index("10. waiting"):]
    assert "function spinner(" in SHELL and "function skeleton(" in SHELL


def test_stale_requests_are_cancelled_and_the_status_poll_is_exempt():
    assert "AbortController" in SHELL and "'/api/status' ? undefined" in SHELL


def test_pages_that_wait_on_their_own_use_the_shared_note():
    for name in ("pattern.js", "radar.js"):
        assert "waitNote(" in (ROOT / "static" / "js" / name).read_text(encoding="utf-8")


def test_a_loading_answer_is_a_wait_never_a_failure_banner():
    start = SHELL[SHELL.index("async function start("):]
    assert "e.loading" in start[:start.index("syncToolbar")]                      # /api/meta answering "loading" goes back to waiting
    assert "e.reason.loading" in SHELL                                            # and a stray one is never painted as "Request failed"
    assert "$('#banner')" in SHELL[SHELL.index("async function render()"):SHELL.index("function showBanner")]   # a good render clears an old banner
