# Rockies snow outlook

A self-hosted snow forecast for Colorado, Utah, Wyoming and Montana ski areas. It stores every ensemble run of six weather models (ECMWF IFS and AIFS, GFS, GEM, NOAA AIGEFS, Google WeatherNext 2) and shows what they say about snow at 16 resorts: totals with ranges, chance of a big storm, how the forecast changed since yesterday, rain/snow line, hourly detail, short-range HRRR snowfall, observed SNOTEL snow depth, a model radar loop and a 15-day large-scale pressure pattern.

Everything is free data and a free-tier-friendly design: run it on your own computer in a few minutes, or host a public copy for a few dollars a month.

**Pages:** Outlook `/` · Resorts `/resorts` · Resort `/resort/{id}` · Changes `/changes` · Radar `/radar` · Pattern `/pattern` · Method `/method`

## Run it yourself

You need Python 3.11 or newer (3.12 recommended). No accounts, no keys.

```bash
git clone <this repository> && cd <folder>
./scripts/init.sh            # Windows PowerShell:  .\scripts\init.ps1
```

The script creates a virtual environment, installs the packages, creates a `.env`, fetches the first data (about 5 minutes: the forecast service is rate limited, and a 256 MB climatology file is downloaded once), and tells you how to start:

```bash
.venv/bin/python -m uvicorn app.main:app --port 8000        # Windows: .venv\Scripts\python ...
# open http://localhost:8000
```

Useful flags: `--no-ingest` (skip the first fetch; the app fetches it itself), `--yes` (no questions), `--start` (launch when done), `--dev` (also install the test tools), `--supabase` (keep the data in a Supabase project, see [supabase/README.md](supabase/README.md)).

**Docker instead:** `docker compose up --build` then open http://localhost:8000 (`SNOW_PORT=8080 docker compose up` for another port). History is kept in Docker volumes across restarts and rebuilds.

**By hand:** `pip install -r requirements.txt` then `python -m uvicorn app.main:app --port 8000`.

History starts at the first stored run: Open-Meteo serves only the latest run, so runs published while the app is off are not recoverable. Leave it running (or run the ingest job on a schedule) and the "what changed" views fill in over a day or two.

## Configuration

Settings are environment variables, or a `.env` file in the repository root (copy `.env.example`; real environment variables win). All are optional.

| Variable | Effect |
|---|---|
| `SNOW_ROLE` | `all` (default: serve and fetch in one process), `web` (serve only, never touches an upstream service), `ingest` (for a scheduled job) |
| `SNOW_CONTACT` | an email or URL added to the User-Agent of outbound requests; set it for a public deployment |
| `SNOW_OFFLINE=1` | never use the network; serve the archive only |
| `SNOW_POLL=0`, `SNOW_RADAR=0`, `SNOW_SNOTEL=0`, `SNOW_HRRR=0`, `SNOW_PATTERN=0` | turn one background job off |
| `SNOW_ARCHIVE` | SQLite archive path (default `data/archive.db`) |
| `SNOW_DB_URL`, `SNOW_DB_SCHEMA` | keep the archive in Postgres (e.g. Supabase, pooler string) instead of SQLite; the schema is `snow` on Supabase |
| `SNOW_RETENTION_DAYS`, `SNOW_ROLLUP_DAYS` | prune stored runs / daily rollups older than this (default 0 = keep everything; the newest run of each model is never pruned) |
| `SNOW_STORAGE` | `local` (default: `radar_cache/`, `data/pattern/`), `r2` (a Cloudflare R2 bucket: no egress fee, the hosted choice) or `supabase` (a Storage bucket) for radar frames and pattern cycles |
| `SNOW_R2_ENDPOINT`, `SNOW_R2_BUCKET` | `https://<account id>.r2.cloudflarestorage.com` and the bucket (default `snow-blobs`, private) |
| `SNOW_R2_ACCESS_KEY_ID`, `SNOW_R2_SECRET_ACCESS_KEY` | an R2 API token: Object Read & Write for the job that writes, Object Read only for a web host. Secret |
| `SNOW_SUPABASE_URL`, `SNOW_SUPABASE_BUCKET` | the project URL and a **private** bucket (default `snow-public`; reading it needs the key, so a public web host uses `r2`) |
| `SNOW_SUPABASE_KEY` | the service-role key. Only the job that writes needs it; never put it on a web host, in a browser or in git |
| `SNOW_PATTERN_KEEP` | GEFS pattern cycles kept in storage (default 6; 2 suffices for a hosted site) |
| `SNOW_PUBLIC=1` | the site is open to strangers (always on for `SNOW_ROLE=web`): `/api/status` hides internals, API calls are rate limited, manual refresh is closed |
| `SNOW_RATE_LIMIT` | API requests per minute per client when public (default 240, `0` = off) |
| `SNOW_ADMIN_TOKEN` | secret; a caller sending `Authorization: Bearer <token>` may `POST /api/refresh`. Without a token the Refresh button works on a local app and is closed on a public one |
| `SNOW_WATCH_S` | how often a web-only process checks the archive for a newer run (default 300) |

## How it works

```
 data sources (free, no keys)           ingest                         storage                       website
 Open-Meteo ensembles  ─┐
 NOAA HRRR / GFS / GEFS ─┼─►  one pass: python -m app.ingest_once  ─►  Postgres or SQLite   ─►  FastAPI + plain HTML/JS
 NRCS SNOTEL           ─┘     (or the app's own background threads)    + bucket or folders      reads only what is stored
```

Every forecast run is stored once and never fetched again, so runs can be compared over time. Every number on a page is computed from the stored runs. The only network traffic is the ingest side.

- `app/stats.py`: the snow maths on the joint (per-member) distribution.
- `app/archive.py`, `app/archive_pg.py`: the write-once archive. One set of SQL runs on SQLite (default) and Postgres.
- `app/ingest.py`, `app/fetch.py`, `app/hrrr.py`, `app/snotel.py`, `app/radar.py`, `app/pattern.py`: the fetchers. `app/ingest_once.py` runs one pass of all of them and exits, for a scheduler.
- `app/service.py`, `app/history.py`: datasets built from stored runs; run-over-run change by calendar date. Older runs are held as compact snow-only datasets, and runs stay compressed until a point is needed, which keeps the web process near 260 MB.
- `app/rollup.py`: one compact summary per resort per day, kept after old runs are pruned (`/api/rollup/{id}`).
- `app/blobstore.py`: where radar frames and pattern cycles live: a local folder or a Supabase Storage bucket.
- `app/security.py`: refresh policy, trimmed public status, rate limiter. `app/config.py`: settings.
- `app/db_schema.py`, `app/migrate.py`: Postgres/Supabase setup (tables, least-privilege roles, row-level security, bucket) and the SQLite to Postgres copy.
- `app/main.py`: routes. `static/pages`, `static/js`, `static/css`: the pages (no build step). Fonts and Leaflet are bundled; the only outside requests are map tiles.
- `legacy/basefile.py`: the original single-file matplotlib script, kept for reference.

Forecast method notes: the 40+ forecast points are blended into a map with a Gaussian kernel, faded 35 km beyond the outermost point. HRRR snowfall uses its own snow-to-liquid ratio, so it can differ from the ensembles for that reason as well as for precipitation. Models left out on purpose: ICON (its run-time file is stale, so a run cannot be identified, and it reaches only 7.8 days), UKMO (3 to 6 times drier than the others), BOM (no precipitation). The rain/snow line is the stored mid-mountain temperature minus Open-Meteo's lapse rate (3.56 F per 1,000 ft); base and summit elevations are approximate. The Method page explains the rest.

## A public copy for a few dollars a month

| Piece | Where | Cost |
|---|---|---|
| Data jobs (weather: 8 passes a day timed to model posts; terrain: 9, 10 and 12 local) | GitHub Actions on a public repository: [`.github/workflows`](.github/workflows) | free |
| Database + file storage | a Supabase free project: [`supabase/README.md`](supabase/README.md) | free (500 MB database, 1 GB storage) |
| Website | one small Fly.io machine, read-only: [`docs/deploy-fly.md`](docs/deploy-fly.md) | roughly $2 to $4 a month, less if it sleeps between visits |

The web machine holds only a read-only database role and no storage key; the data job holds the write credentials, as encrypted repository secrets. Nothing secret is ever in the repository. The hosted copy keeps 14 days of full runs plus about three months of daily summaries, which stays far inside the free database.

## Data sources and terms

All data is free and needs no key, but each source has terms you should read before running a public site:

- **Open-Meteo** ensemble API: free for non-commercial use within fair-use limits. A commercial site needs their paid plan. Set `SNOW_CONTACT`.
- **NOAA** HRRR, GFS and GEFS on AWS Open Data, and the NOAA PSL climatology: public data.
- **NRCS SNOTEL**: public data. The station assignment and daily fetch were checked against the live service in November 2026.
- **Map tiles** (browser side): Esri and USGS The National Map, credited on every map; check their terms for heavy or commercial use.
- **Archivo** and **Archivo Narrow** fonts (SIL Open Font License) and **Leaflet** (BSD-2) are bundled under `static/vendor`.

## Made for Colorado

The resort list (`app/resorts.py`: 16 resorts, 4 hand-placed points and a model grid), the Mountain time zone, the radar/pattern map bounds and the I-70 corridor view are specific to the Rockies. Pointing it at another region means editing those; a config-file version is a good first contribution (see CONTRIBUTING.md). Some resort coordinates and elevations are approximate.

## Development

```bash
./scripts/init.sh --dev --no-ingest        # or: pip install -r requirements-dev.txt
python -m pytest -q                        # network-free; the Postgres tests skip unless SNOW_TEST_PG_URL is set
```

To run the Postgres tests too: `docker run -d -p 5432:5432 -e POSTGRES_PASSWORD=postgres postgres:16` then `SNOW_TEST_PG_URL=postgresql://postgres:postgres@localhost:5432/postgres python -m pytest -q`. The CI workflow does exactly that on every push. See [CONTRIBUTING.md](CONTRIBUTING.md).

## License

[MIT](LICENSE).
