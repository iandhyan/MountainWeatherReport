"""scripts/make_share.py: the parts that decide things (laps, guards, encoder arguments, paths). The browser and ffmpeg are not run here."""
from __future__ import annotations

import importlib.util
import json
import re
import urllib.error
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent


def load():
    spec = importlib.util.spec_from_file_location("make_share", ROOT / "scripts" / "make_share.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


ms = load()


def test_a_lap_starts_where_asked_and_never_repeats_the_first_picture():
    b = ms.bearings(40, 120)
    assert len(b) == 120 and b[0] == 40 and len(set(b)) == 120
    assert b[1] - b[0] == pytest.approx(3.0) and b[-1] == pytest.approx((40 + 357) % 360)       # one step short of coming round again
    assert ms.bearings(350, 4) == [350, 80, 170, 260]                                           # wraps past north
    with pytest.raises(ValueError):
        ms.bearings(0, 1)


def changes(today="2026-12-17", opened=1, windows=True):
    w = [{"key": "yesterday", "label": "since yesterday", "base": "2026-12-16", "merged": False, "ids": [1],
          "opened": [{"kind": "trail", "name": f"R{i}", "difficulty": None} for i in range(opened)], "closed": []}]
    return {"id": "winter-park", "today": today, "windows": w if windows else []}


def test_the_guards_have_their_own_exit_codes():
    ok, why = ms.decide(changes(), "2026-12-17")
    assert ok == ms.EXIT_OK and why == "ok"
    assert ms.decide(changes(windows=False), "2026-12-17")[0] == ms.EXIT_NO_HISTORY
    assert ms.decide(changes(windows=False), "2026-12-17", force=True)[0] == ms.EXIT_NO_HISTORY      # force cannot invent a comparison
    quiet, msg = ms.decide(changes(opened=0), "2026-12-17")
    assert quiet == ms.EXIT_QUIET and "--force" in msg
    assert ms.decide(changes(opened=0), "2026-12-17", force=True)[0] == ms.EXIT_OK
    old, msg = ms.decide(changes(today="2026-12-16"), "2026-12-17")
    assert old == ms.EXIT_OLD and "2026-12-16" in msg and "2026-12-17" in msg
    assert ms.decide(changes(today="2026-12-16"), "2026-12-17", force=True)[0] == ms.EXIT_OK
    assert len({ms.EXIT_OK, ms.EXIT_START, ms.EXIT_QUIET, ms.EXIT_NO_HISTORY, ms.EXIT_OLD, ms.EXIT_NO_3D}) == 6


def test_mp4_arguments_make_a_phone_safe_file_from_numbered_frames():
    c = ms.mp4_cmd("ff", "/t/f%04d.png", 24, "/o/orbit.mp4")
    assert c[0] == "ff" and c[-1] == "/o/orbit.mp4"
    for need in ("libx264", "yuv420p", "+faststart"):
        assert need in c
    assert c[c.index("-framerate") + 1] == "24" and c[c.index("-i") + 1] == "/t/f%04d.png"
    assert isinstance(c, list) and all(isinstance(x, str) for x in c)                    # a list, never a shell line


def test_gif_arguments_drop_to_a_gif_rate_loop_forever_and_can_shrink():
    c = ms.gif_cmd("ff", "/t/f%04d.png", 24, "/o/orbit.gif")
    vf = c[c.index("-vf") + 1]
    assert vf.startswith("fps=15,split") and "palettegen" in vf and "paletteuse" in vf and ",scale=" not in vf
    assert c[c.index("-loop") + 1] == "0"
    small = ms.gif_cmd("ff", "/t/f%04d.png", 24, "/o/orbit.gif", width=720)[c.index("-vf") + 1]
    assert "scale=720:-1" in small
    assert None not in ms.GIF_WIDTHS and list(ms.GIF_WIDTHS) == sorted(ms.GIF_WIDTHS, reverse=True)    # no full-size attempt (it never fits and would encode the clip twice), then smaller


def test_the_window_is_square_unless_a_height_is_given():
    assert ms.viewport(1080) == {"width": 540, "height": 540}
    assert ms.viewport(1080, 1350) == {"width": 540, "height": 675}             # 4:5, for the daily post
    assert ms.main(["--resort", "winter-park", "--height", "1351"]) == ms.EXIT_START


def test_output_paths_take_only_plain_names():
    assert ms.out_dir("share_out", "winter-park", "2026-12-17") == Path("share_out/winter-park/2026-12-17")
    for bad_resort in ("../x", "a/b", "", "WINTER", "a b", "x;rm"):
        with pytest.raises(ValueError):
            ms.out_dir("share_out", bad_resort, "2026-12-17")
    for bad_day in ("2026-12-17/..", "today", "2026-1-1"):
        with pytest.raises(ValueError):
            ms.out_dir("share_out", "winter-park", bad_day)


def test_only_http_addresses_are_fetched_and_a_404_is_not_retried(monkeypatch):
    with pytest.raises(ValueError):
        ms.fetch_json("file:///c:/secret.json")
    calls = []

    def boom(req, timeout=0):
        calls.append(req.full_url)
        raise urllib.error.HTTPError(req.full_url, 404, "nope", {}, None)

    monkeypatch.setattr(ms.urllib.request, "urlopen", boom)
    with pytest.raises(urllib.error.HTTPError):
        ms.fetch_json("http://127.0.0.1:1/x", tries=3, wait=0)
    assert len(calls) == 1


def test_a_start_up_delay_is_retried_then_reported(monkeypatch):
    seen = []

    def flaky(req, timeout=0):
        seen.append(1)
        raise urllib.error.URLError("starting")

    monkeypatch.setattr(ms.urllib.request, "urlopen", flaky)
    monkeypatch.setattr(ms.time, "sleep", lambda s: None)
    with pytest.raises(RuntimeError, match="could not read"):
        ms.fetch_json("http://127.0.0.1:1/x", tries=3)
    assert len(seen) == 3


def test_main_refuses_bad_arguments_before_touching_the_network(monkeypatch):
    monkeypatch.setattr(ms, "fetch_json", lambda *a, **k: pytest.fail("no request for a bad argument"))
    assert ms.main(["--resort", "../etc", "--base", "http://x"]) == ms.EXIT_START
    assert ms.main(["--resort", "winter-park", "--base", "file:///x"]) == ms.EXIT_START
    assert ms.main(["--resort", "winter-park", "--size", "1081"]) == ms.EXIT_START
    assert ms.main(["--resort", "winter-park", "--site", "javascript:alert(1)"]) == ms.EXIT_START


def test_a_quiet_day_stops_before_any_browser_or_encoder(monkeypatch, capsys):
    served = {"/api/terrain/winter-park/changes": changes(opened=0), "/api/terrain/winter-park": {"resort": {"name": "Winter Park"}, "fetched": 1.0}}
    monkeypatch.setattr(ms, "fetch_json", lambda url, **k: served[url.split("127.0.0.1:1")[1]])
    monkeypatch.setattr(ms, "capture", lambda *a, **k: pytest.fail("no browser on a quiet day"))
    monkeypatch.setattr(ms, "ffmpeg_exe", lambda: pytest.fail("no encoder on a quiet day"))
    monkeypatch.setattr(ms, "datetime", type("D", (), {"now": staticmethod(lambda tz=None: __import__("datetime").datetime(2026, 12, 17, 9, tzinfo=tz))}))
    assert ms.main(["--resort", "winter-park", "--base", "http://127.0.0.1:1"]) == ms.EXIT_QUIET
    assert "nothing opened" in capsys.readouterr().out


def test_the_script_never_uses_the_published_map_images_or_a_model_service():
    src = (ROOT / "scripts" / "make_share.py").read_text(encoding="utf-8").lower()
    assert "maps_cache" not in src and "/api/terrain/{a.resort}/map" not in src and "view=published" not in src
    assert not re.search(r"anthropic|openai|api_key", src)
    page = (ROOT / "static" / "js" / "terrain.js").read_text(encoding="utf-8")
    share = page[page.index("// ---------- share clips"):page.index("// ---------- loading ----------")]
    assert "published" not in share and "/map" not in share           # a share frame is the relief map only
    json.dumps({"ok": True})


def test_a_clip_is_drawn_on_the_gpu_unless_software_is_asked_for():
    import importlib.util
    from pathlib import Path
    src = (Path(__file__).resolve().parent.parent / "scripts" / "make_share.py").read_text(encoding="utf-8")
    assert "--use-angle=swiftshader" in src.split("if a.software:")[1][:120]              # only behind --software
    assert 'args = ["--ignore-gpu-blocklist", "--enable-webgl", "--hide-scrollbars"]' in src
    spec = importlib.util.spec_from_file_location("make_share_x", Path(__file__).resolve().parent.parent / "scripts" / "make_share.py")
    mod = importlib.util.module_from_spec(spec); spec.loader.exec_module(mod)
    assert mod.is_software("ANGLE (Google, Vulkan 1.3.0 (SwiftShader Device (Subzero)), SwiftShader driver)")
    assert mod.is_software("llvmpipe (LLVM 15.0.7, 256 bits)")
    assert not mod.is_software("ANGLE (NVIDIA, NVIDIA GeForce RTX 3060 Direct3D11 vs_5_0 ps_5_0, D3D11)")
    assert not mod.is_software("ANGLE (Intel, Intel(R) UHD Graphics 630 Direct3D11 vs_5_0 ps_5_0, D3D11)")
