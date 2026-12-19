"""The files that ship the app (Docker, Fly, compose, fonts) say what the deployment plan says, and keep secrets and data out."""
import ast
import re
import tomllib
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parent.parent
read = lambda *p: (ROOT.joinpath(*p)).read_text(encoding="utf-8")


# ---------- Python floor ----------
def test_all_code_is_valid_python_3_11():
    """init.py promises to tell an old Python it is too old, so it (and everything it starts) must parse on the minimum version."""
    files = [*ROOT.glob("app/*.py"), *ROOT.glob("scripts/*.py"), *ROOT.glob("tests/*.py")]
    assert len(files) > 30
    for f in files:
        try:
            ast.parse(f.read_text(encoding="utf-8"), filename=str(f), feature_version=(3, 11))
        except SyntaxError as e:
            pytest.fail(f"{f.relative_to(ROOT)} is not valid Python 3.11: {e}")


# ---------- fly.toml ----------
def fly():
    return tomllib.loads(read("fly.toml"))


def test_fly_config_matches_the_plan():
    d = fly()
    assert d["build"] == {"dockerfile": "Dockerfile", "build-target": "web"}
    env = d["env"]
    assert env["SNOW_ROLE"] == "web" and env["SNOW_STORAGE"] == "r2" and env["SNOW_DB_SCHEMA"] == "snow"
    assert env["SNOW_CACHE_DIR"] == d["mounts"]["destination"] == "/data"           # files and payloads are read once per volume
    assert env["SNOW_TERRAIN_MAPS"] == "0"            # owner's decision: the hosted site never publishes the resorts' trail-map images
    svc = d["http_service"]
    assert svc["internal_port"] == int(env["PORT"]) and svc["force_https"] is True
    assert svc["auto_stop_machines"] in ("stop", True) and svc["auto_start_machines"] is True and svc["min_machines_running"] == 0
    chk = svc["checks"][0]
    assert chk["path"] == "/healthz" and chk["method"] == "GET"
    assert d["vm"][0]["memory"] == "512mb" and d["vm"][0]["size"] == "shared-cpu-1x"


def test_fly_config_holds_no_secrets_or_project_specifics():
    text = read("fly.toml")
    assert not re.search(r"postgres(ql)?://|SNOW_SUPABASE_KEY|SNOW_DB_URL|SNOW_R2_|r2\.cloudflarestorage\.com|supabase\.co|"
                         r"eyJ[A-Za-z0-9_-]{20,}", text)
    assert fly()["app"] == "CHANGE-ME"                                       # `fly launch` fills in the owner's own app name


def test_the_health_check_route_exists_and_touches_no_backend():
    main = read("app", "main.py")
    m = re.search(r'@app\.get\("/healthz".*?\ndef healthz\(\):(.*?)\n\n\n', main, re.S)
    assert m, "/healthz route missing"
    body = m.group(1)
    assert "archive" not in body and "svc." not in body and "store" not in body and "return {\"ok\": True}" in body


# ---------- Dockerfile ----------
def stages():
    out, cur = {}, None
    for line in read("Dockerfile").splitlines():
        m = re.match(r"FROM .* AS (\w+)", line)
        if m:
            cur = m.group(1)
            out[cur] = []
        elif cur:
            out[cur].append(line)
    return {k: "\n".join(v) for k, v in out.items()}


def test_dockerfile_has_a_slim_web_target_and_a_full_target():
    s = stages()
    assert set(s) == {"base", "web", "full"}
    assert "requirements-web.txt" in s["web"] and "requirements.txt" not in s["web"].replace("requirements-web.txt", "")
    assert "SNOW_ROLE=web" in s["web"] and "SNOW_ROLE" not in s["full"]               # only the slim image is locked to the web role
    assert "pip install -r requirements.txt" in s["full"] and "VOLUME" in s["full"]


def test_images_run_as_a_non_root_user_with_a_health_check_and_no_baked_in_data():
    text = read("Dockerfile")
    web = text[text.index("AS web"):text.index("AS full")]
    # the full image runs as snow; the web image starts as root only to own the mounted volume, then the server runs as uid 10001
    assert text.count("USER snow") == 1 and "exec setpriv --reuid=10001" in web and "uvicorn" in web
    assert text.count("HEALTHCHECK") == 2 and "/healthz" in text
    copies = re.findall(r"^COPY (.+)$", text, re.M)
    for c in copies:
        assert not re.search(r"data|radar_cache|\.env|\.db|tests", c.split()[0]), f"COPY {c}"
    assert "COPY app ./app" in text and "COPY static ./static" in text


def test_dockerignore_keeps_data_and_secrets_out_of_the_build_context():
    ignored = {ln.strip() for ln in read(".dockerignore").splitlines() if ln.strip() and not ln.startswith("#")}
    for must in ("data", "radar_cache", "*.db", "*.npz", ".env", ".git", ".venv"):
        assert must in ignored, must
    assert "!.env.example" in ignored


# ---------- compose ----------
def test_compose_runs_the_full_target_with_persistent_volumes():
    d = yaml.safe_load(read("docker-compose.yml"))
    svc = d["services"]["snow"]
    assert svc["build"]["target"] == "full" and svc["restart"] == "unless-stopped"
    assert svc["ports"] == ["${SNOW_PORT:-8000}:8000"]
    assert set(svc["volumes"]) == {"snow-data:/app/data", "snow-radar:/app/radar_cache"} and set(d["volumes"]) == {"snow-data", "snow-radar"}
    assert svc["environment"]["SNOW_ARCHIVE"] == "/app/data/archive.db"
    assert svc["env_file"] == [{"path": ".env", "required": False}]                # works without a .env


# ---------- self-hosted assets ----------
PAGES = sorted((ROOT / "static" / "pages").glob("*.html"))
TILE_HOSTS = ("server.arcgisonline.com", "basemap.nationalmap.gov")


def test_no_page_asks_google_for_fonts_and_every_page_loads_the_local_ones():
    assert len(PAGES) == 9
    for p in PAGES:
        t = p.read_text(encoding="utf-8")
        assert "fonts.googleapis.com" not in t and "fonts.gstatic.com" not in t, p.name
        assert '<link rel="stylesheet" href="/static/css/fonts.css">' in t, p.name
        assert t.count('rel="preload"') == 2 and "barlowcondensed-800.woff" in t and "publicsans-latin.woff2" in t


def test_font_css_points_at_real_web_font_files_and_the_license_ships_with_them():
    css = read("static", "css", "fonts.css")
    urls = re.findall(r"url\(/static/(vendor/fonts/[\w.-]+)\)", css)
    assert len(urls) == 3 and len(set(urls)) == 3
    for u in urls:
        data = (ROOT / "static" / u).read_bytes()
        assert data[:4] == (b"wOF2" if u.endswith("woff2") else b"wOFF") and 5_000 < len(data) < 80_000, u
    assert css.count("@font-face") == 3 and css.count("font-display: swap") == 3
    assert "Barlow Condensed" in css and "Public Sans" in css and "Open Font License" in css
    lic = read("static", "vendor", "fonts", "OFL.txt")
    assert "SIL OPEN FONT LICENSE Version 1.1" in lic
    assert "Barlow Project Authors" in lic and "Public Sans Project Authors" in lic


FOOTER_LINKS = {"open-meteo.com", "avalanche.org", "www.weather.gov"}      # credits a visitor can click; nothing is fetched from them


def test_the_only_outside_hosts_the_front_end_contacts_are_the_map_tile_servers():
    hosts = set()
    footer = ""
    for d in ("pages", "css", "js"):
        for f in (ROOT / "static" / d).rglob("*"):
            if f.is_file() and f.suffix in (".html", ".css", ".js"):
                text = f.read_text(encoding="utf-8")
                if f.name == "shell.js":                                         # the footer's anchors are links, not requests
                    start = text.index("function siteFooter(")
                    footer = text[start:text.index("\n}\n", start)]
                    text = text.replace(footer, "")
                hosts |= set(re.findall(r"https?://([A-Za-z0-9.-]+)", text))
    # www.w3.org is the SVG namespace and schema.org the home page's JSON-LD "@context": names, never requested
    assert hosts - {"www.w3.org", "schema.org"} <= set(TILE_HOSTS), hosts
    linked = set(re.findall(r"\ba\('https://([A-Za-z0-9.-]+)", footer))
    assert linked == FOOTER_LINKS, linked                                         # each one is an anchor (a(...)), never fetch() or src
    assert set(re.findall(r"https?://([A-Za-z0-9.-]+)", footer)) == FOOTER_LINKS


def test_the_map_pages_share_one_credited_base_map():
    assert "Tiles &copy; Esri" in read("static", "js", "shell.js")                   # the one place a base layer is built
    for f in ("outlook.js", "pattern.js", "radar.js"):
        src = read("static", "js", f)
        assert "baseTiles(" in src, f                                                # no page builds its own tile layer
        assert "tileLayer(" not in src and "nationalmap.gov" not in src, f


def test_the_outlook_snow_palette_has_one_color_per_band_in_both_views():
    src = read("static", "js", "outlook.js")
    n_in = len(re.search(r"BANDS_IN = \[([^\]]*)\]", src).group(1).split(","))
    n_p = len(re.search(r"BANDS_P = \[([^\]]*)\]", src).group(1).split(","))
    colors = re.search(r"WEATHER = \[([^\]]*)\]", src).group(1).split(",")
    assert n_in == n_p == len(colors) == 9
    assert all(re.fullmatch(r"\s*'#[0-9a-f]{6}'\s*", c) for c in colors)


def test_woff2_is_served_with_the_right_type_on_every_platform():
    import mimetypes
    import app                                                           # noqa: F401  (registers the type on import)
    assert mimetypes.guess_type("publicsans-latin.woff2")[0] == "font/woff2"


def test_every_state_with_a_resort_has_an_emblem():
    from app.resorts import RESORTS
    for state in {r["state"] for r in RESORTS}:
        svg = ROOT / f"static/img/states/{state.lower()}.svg"
        assert svg.read_text(encoding="utf-8").startswith("<svg "), state
