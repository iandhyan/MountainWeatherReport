# CLAUDE.md

Guidance for Claude Code (and any other agent) working in this repository. Keep it accurate; update it when the architecture or a rule changes.

## What this is

**Rockies snow outlook**: a FastAPI app with a plain HTML/JS front end that stores every ensemble forecast run of six weather models (ECMWF IFS and AIFS, GFS, GEM, NOAA AIGEFS, Google WeatherNext 2) and shows what they say about snow at 16 Colorado, Utah, Wyoming and Montana ski areas. It also shows HRRR short-range snowfall, observed SNOTEL snow depth, a model radar loop, a 15-day large-scale pressure pattern (GEFS) and a model-performance page that scores each model against SNOTEL gauges.

It runs two ways from one codebase:

1. **Self-hosted, one process (default).** `SNOW_ROLE=all`, SQLite archive, local folders, no accounts or keys.
2. **Hosted demo, three pieces.** A scheduled **data job** (GitHub Actions) writes to **Supabase** (Postgres) and a private **Cloudflare R2** bucket (radar frames, pattern cycles; R2 has no egress fee). A small **read-only website** (Fly.io, `SNOW_ROLE=web`) serves what is stored. It is built to cost about nothing: Fly's Free plan with a card on file ($5 of usage a month included), R2's and Supabase's free tiers, and free Actions minutes on a public repo.

The repository is public and open source (MIT). Treat everything committed as public.

## Commands

```bash
python -m pytest -q                                   # whole suite; network-free; Postgres tests skip without SNOW_TEST_PG_URL
SNOW_TEST_PG_URL=postgresql://postgres:postgres@localhost:5432/postgres python -m pytest -q   # include Postgres tests (docker run -p 5432:5432 -e POSTGRES_PASSWORD=postgres postgres:16)
python -m uvicorn app.main:app --port 8000 --log-level warning    # run the app (does not auto-reload)
python -m app.ingest_once                             # one ingest pass of every fetcher, then exit (what the scheduler runs)
python -m app.db_schema > supabase/schema.sql         # regenerate the schema file after changing app/db_schema.py
python -m app.migrate --from data/archive.db --to <URL> --schema snow --days 14 --dry-run     # SQLite -> Postgres copy
./scripts/init.sh --dev --no-ingest                   # fresh setup (Windows: .\scripts\init.ps1)
docker compose up --build                             # full self-hosted stack
```

On the owner's Windows machine there is no `.venv`; the `python` on PATH has the dependencies. Use forward slashes in Git Bash, and PowerShell syntax (backtick continuation, no `&&`) in PowerShell.

## Layout

| Path | Contents |
|---|---|
| `app/main.py` | FastAPI routes, startup (role-aware), page serving |
| `app/config.py` | All settings, read once from the environment and `.env`. Add new settings here, never read `os.environ` elsewhere |
| `app/archive.py`, `app/archive_pg.py` | The write-once archive. **The only place SQL lives.** One set of SQL for SQLite and Postgres |
| `app/ingest.py`, `fetch.py`, `hrrr.py`, `snotel.py`, `radar.py`, `pattern.py` | Fetchers for each data source. `ingest_once.py` runs one pass of all of them |
| `app/service.py`, `history.py`, `stats.py`, `hourly.py`, `rollup.py` | Datasets stitched from stored derived rows (`service.stitch`; `assemble` is the payload-based reference the tests compare against), the snow maths, run-over-run changes, daily rollups |
| `app/derive.py` | **Computed once at ingest, not at runtime.** `derive_point` turns one payload into float32 arrays (daily snow at three levels, liquid, rain/snow line, highs/lows, half-day snow for the map); stored in table `run_daily` (`snow` part, `extra` part). `load_rows` reads them and falls back to deriving from the payload when a row is missing. `python -m app.derive --from data/archive.db --to <URL>` backfills from a local file without reading the remote database |
| `app/answers.py`, `aggregate.py` | `answers` builds the JSON of meta, outlook, resort, changes and the map from a Dataset (the routes in `main.py` call it). `aggregate` (ingest step `aggregate`) stores the default-view answers in kv `agg/<name>` with the run keys and settings they were built for; `main.stored_answer` serves one only on an exact match, otherwise the route computes it. Map frames are not stored (megabytes of reads vs a third of a second of CPU) |
| `app/scenarios.py` | The Models tab's storm-scenario lines. Per (model, resort) it sums the newest run's hourly snow into 6 h steps (ending where the models' own blocks end, UTC multiples of 6 h), groups the members by how their running total builds (deterministic k-means, at most 3 groups, numpy only) and stores a 3-5 KB document in kv `scen/<model>/<resort>` (per level: the groups' mean lines, plus the median `p50` and `p10`/`p90` of ALL members' running totals, taken with `stats.wquantile` like every accumulation view; the page draws the median solid and the groups dashed) (`{v, run, doc}`; overwritten each run, so no schema change and no growth). Written by `Ingestor._derive` while the payload is in memory (no extra reads), repaired by the `derive` step and by the all-in-one app's housekeeping (`scenarios.repair`). `GET /api/scenarios/<id>` serves a document only when its `run` and `v` (`ALGO_VERSION`) match the loaded dataset, otherwise builds it from `Service.hourly_detail` (`source: "computed"`). One answer for all levels; the page scales by `S.orog`. Resorts only (never map-grid or gauge points) |
| `app/verify.py`, `stations.py`, `stations_data.json` | Model performance. `stations_data.json` (written by `scripts/pick_stations.py`) lists the SNOTEL gauges that get their own forecast point. `verify.py` keeps what each run said about each gauge's days at 1/5/10/15 days ahead (`fcst_station_daily`), scores them against observed precipitation (amount, probability, storm hits, timing, by region) and writes one summary document (kv `verify_summary`) that `/api/performance` serves |
| `app/blobstore.py` | Radar frames and pattern cycles: a local folder, a Cloudflare R2 bucket (`R2Store`, S3 API with a hand-written SigV4 signer: no SDK, so the web image stays slim; tested against AWS's published vectors and `tests/fake_r2.py`), or a Supabase Storage bucket (older). A serving process wraps R2 in `CachedStore` (the volume) because the bucket is private |
| `app/security.py` | Public-mode refresh policy, trimmed `/api/status`, rate limiter |
| `app/egress.py` | Counts bytes read from Supabase (database rows, Storage downloads) and pauses big reads when `SNOW_EGRESS_BUDGET_MB` is spent (web tier, default 2500 a month) |
| `app/cache.py`, `app/metrics.py` | In-process response cache (bounded, keyed by dataset version plus TTL, ETag/304) and request timing (`Server-Timing`, `GET /api/metrics`). The archive's `read_ttl` memo (web tier only) sits under them |
| `app/db_schema.py`, `app/migrate.py` | Postgres setup (tables, least-privilege roles, row-level security, bucket) and the SQLite-to-Postgres copy |
| `static/pages`, `static/js`, `static/css`, `static/vendor` | Eight pages, no build step, bundled fonts and Leaflet |
| `supabase/` | `schema.sql` (generated) and the setup README |
| `.github/workflows/` | `ci.yml` (tests), `ingest.yml` (every 3 h), `pattern.yml` (06:40 and 18:40 UTC: the 00Z and 12Z GEFS cycles), `keepalive.yml` |
| `Dockerfile`, `docker-compose.yml`, `fly.toml` | Two image targets: `web` (slim, read-only) and `full` (everything) |
| `docs/deploy-fly.md` | Generic Fly deployment guide |
| `legacy/basefile.py` | The original single-file script, reference only |
| `tests/` | One suite per module, plus suites that hold promises (see below) |

Requirements files: `requirements-web.txt` (the website), `requirements.txt` (everything, including the ingest libraries), `requirements-dev.txt` (adds pytest, pyyaml, httpx).

## Rules that must not be broken

These are enforced by tests. If one fails, the change broke a promise, not just a test.

1. **No secrets anywhere in the repo.** Settings come from the environment or a git-ignored `.env`. Real values live in GitHub secrets, `fly secrets` or the owner's password manager. Never put a password, key or connection string in code, a workflow, `fly.toml`, a test, a doc or a commit message. Examples must use placeholders. (`tests/test_workflows.py`, `tests/test_deploy_files.py`)
2. **Least privilege.** The web tier uses the read-only `web_ro` Postgres role and must never receive `SNOW_SUPABASE_KEY` (the service-role key). Only the ingest job writes. (`tests/test_db_schema.py`, `tests/test_web_tier.py`)
3. **Workflows:** secrets reach jobs only through `env:`, never inside a shell line. No `pull_request_target`. The ingest workflow is gated on the repository variable `SNOW_INGEST_ENABLED == 'true'` and hardcodes no repository name. (`tests/test_workflows.py`)
4. **SQL lives in `app/archive.py` and `app/archive_pg.py` only**, written once for SQLite and Postgres (`?` placeholders, `ON CONFLICT`). No backend-specific SQL elsewhere.
5. **`supabase/schema.sql` is generated** from `app/db_schema.py`. Change the generator, then regenerate. A test fails if they drift.
6. **The website never fetches weather data.** `SNOW_ROLE=web` serves only what is stored. `/healthz` touches no backend. A database blip must not restart the machine.
7. **Python 3.11 is the floor.** A test parses all code against the 3.11 grammar. Do not use newer syntax.
8. **Front end stays build-free:** plain JS modules, no bundler, no CDN. The only outside requests are map tiles (Esri, USGS), and the pages must credit them. Fonts are self-hosted.
9. **Memory budget on the web tier is 512 MB** (measured about 260 MB steady, 305 MB peak). Do not hold decoded forecast payloads or per-state data beyond what `Service` and `History` already keep. Forecast runs stay compressed until a single point is needed.
10. **Payloads stay compressed `bytea` (zlib), not `jsonb`.** `jsonb` would be several times larger and bust the 500 MB free database tier.
11. **Public hosting is hardened:** manual refresh is closed on a public site unless `SNOW_ADMIN_TOKEN` is sent, `/api/status` is trimmed, API calls are rate limited, and the rate limiter trusts Fly's `Fly-Client-IP` header only.
12. **Tests with every change.** Prefer a test that fails without the change. The suite is network-free: use the fakes in `tests/` (for example `fake_supabase.py`), never a live service.

## Deployment (generic)

```
GitHub Actions (cron) ──writes──►  Supabase Postgres (schema `snow`)      Cloudflare R2 bucket `snow-blobs` (private)
                                         ▲ reads (web_ro role)                   ▲ reads (read-only token), once per volume
Browser ───────────────────────►  Fly.io machine (SNOW_ROLE=web, volume /data) ───┘
```

- **Roles:** `snow_ingest` writes (GitHub secret `SNOW_DB_URL`). `web_ro` reads (Fly secret `SNOW_DB_URL`). R2: an Object Read & Write token for GitHub (secrets `SNOW_R2_ACCESS_KEY_ID`, `SNOW_R2_SECRET_ACCESS_KEY`), a separate Object Read token for Fly (same names). Nothing needs the Supabase service-role key any more; the workflows no longer receive `SNOW_SUPABASE_KEY`.
- **GitHub variables:** `SNOW_INGEST_ENABLED=true`, `SNOW_SUPABASE_URL`, `SNOW_R2_ENDPOINT`, `SNOW_CONTACT`. Optional: `SNOW_R2_BUCKET` (snow-blobs). Optional: `SNOW_RETENTION_DAYS` (14), `SNOW_ROLLUP_DAYS` (92), `SNOW_PATTERN_KEEP` (2).
- **Fly secrets:** `SNOW_DB_URL`, `SNOW_SUPABASE_URL`, `SNOW_R2_ENDPOINT`, `SNOW_R2_ACCESS_KEY_ID`, `SNOW_R2_SECRET_ACCESS_KEY` (read-only token), `SNOW_CONTACT`. `fly.toml` (committed with `app = "CHANGE-ME"`; deploy with `fly deploy -a <name>`) sets `SNOW_ROLE=web`, `SNOW_STORAGE=r2`, `SNOW_DB_SCHEMA=snow`, `SNOW_CACHE_DIR=/data` and mounts the volume `snow_cache` there (`fly volumes create snow_cache --size 1 --region iad`). A volume belongs to one machine, so the site runs one machine (`fly scale count 1`); the image starts as root only to chown the mount, then runs the server as uid 10001.
- **Connection strings in the cloud must be the Session POOLER (IPv4).** The direct host `db.<ref>.supabase.co` is IPv6-only on the free tier: it works on some home networks and fails on GitHub runners and Fly. Pooler user form: `<role>.<project-ref>`.
- **Ship a change:** run the tests, push to `main` (CI runs), then `fly deploy` from the repo root. The data job picks up new code on its next run because each run checks out `main`.
- **Stale pages** mean the `ingest` runs on GitHub stopped or failed. Look there, not at Fly.
- Details: `docs/deploy-fly.md`, `supabase/README.md`, and each workflow's header comment.
- If `AGENT_DEPLOY_NOTES.md` exists in the repo root, read it: it holds this owner's live names, current state and operating notes. It is git-ignored on purpose. Never move its contents into tracked files.

## Working conventions

- **Restart the app after code changes** (owner's standing request). The uvicorn process on port 8000 does not auto-reload. Find the process listening on port 8000, stop only that process, start it again detached, and check that `/`, `/radar` and `/api/radar/manifest` return 200. Use another port for scratch servers, never 8000.
- **Do not touch `data/archive.db`.** It is the owner's long-term forecast history, is git-ignored, and cannot be rebuilt because the forecast service serves only the latest run. Back up before any destructive migration. Never delete or overwrite it.
- **Resort scope:** a visitor first picks resorts (all, or checkboxes in one dropdown per state, then Load). The choice lives in `S.resorts` (`undefined` = not chosen yet, `'all'`, or a list of ids), is saved in localStorage with every other setting (`snow.settings`). Links between pages are plain (`/resort/<id>?tab=changes`) and `saveState()` strips settings from the address bar; only the **Copy link** button (`shareUrl()` in `shell.js`) builds the long form, where the choice travels as `sel=` (not `r=`, which `method.js` uses) and `loadState()` still reads it, so shared links work. `shell.js` owns it (`ensureScope`, `scopePicker`, `inScope`, `scopedResorts`, `scopeBounds`); the picker is built from `GET /api/resorts`, which reads only `app/resorts.py` so it answers before the forecast loads. Scoping is done in the browser by filtering the responses the server already caches (`/api/outlook`, `/api/changes`), so it adds no cache variants and no server load; the exception is `/api/pattern/point?resorts=`, which averages snow over the chosen resorts. A page reacts to a new choice through its `onScope()` (default: re-render); `scope: false` on a page (Method) skips the gate. New pages must filter with `inScope` and frame maps with `scopeBounds`. Tests: `tests/test_scope.py`.
- **Stored-run semantics:** each forecast run is stored once and never refetched. Idempotent ingest relies on the `kv` markers and `run_key` logic, so keep passes safely repeatable.
- **Pruning:** the newest run of each model is never pruned. Retention and rollup windows come from `SNOW_RETENTION_DAYS` and `SNOW_ROLLUP_DAYS`.
- **Data-source terms:** Open-Meteo's free tier is for non-commercial use. Keep the contact string (`SNOW_CONTACT`) in the User-Agent for public deployments. Models left out on purpose are ICON (stale run-time file), UKMO (much drier than the rest) and BOM (no precipitation): do not add them back without checking why.
- **Colorado-specific by default.** Resorts (`app/resorts.py`), the time zone (`America/Denver`, also used for California's day boundaries, so a California "day" is shifted by an hour) and map bounds are hardcoded. Moving them to a region config is a known good first contribution, not a hidden requirement.
- **Map grids are per area** (`geo.REGIONS`: `rockies`, `california`), because one grid cannot cover both at about 3.7 km cells without tripling the frames payload. Each resort carries a `region`; `/api/frames?region=` blends only the points on that grid, and Outlook draws one image per area the chosen resorts lie on. A new far-away area needs a `geo.REGIONS` and `geo.GRID` entry (`tests/test_regions.py` checks the grid reaches past every resort). A resort added to the registry has no data until the next ingest backfills it onto the current run; `/api/meta` lists only resorts with data, and the pages cope with a region that has none yet.
- **California has no verification stations yet.** `app/stations_data.json` comes from `scripts/pick_stations.py`, which re-picks every resort's stations, so it was not re-run. California resorts have a region in `app/stations.py` for when it is.
- **Keep changes focused:** one fix or feature per commit, with a message that says what and why. Do not commit `.env`, `data/`, `radar_cache/`, `*.db` or `*.npz`. Check `git status` before committing.
- **Outward-facing and hard-to-reverse actions need the owner's go-ahead:** pushing, force-pushing or rewriting history, `fly deploy`, changing GitHub secrets or variables, rotating database passwords, schema changes against the live database. Local edits and tests do not.

## Performance notes

- **Nothing heavy is computed on the web tier at boot.** The data job derives each run's arrays when it fetches the run (`Ingestor._derive`), the `derive` step repairs any run that lacks them, and the `aggregate` step stores the default answers. The web `Service.reload` reads the newest derived rows (about 4 MB, then cached on the volume) and stitches them (about 0.1 s of CPU locally; it was 1.7 s plus decoding every payload); `History.dataset_for` reads only the `snow` part of the rows. A row that is missing falls back to deriving from the payload (the old, slow path), so a site whose job has not run yet still works. The hourly views (`/api/hourly`, `/api/example`) read the stored payload of one resort through `Service.hourly_detail`.
- **The data job keeps a cache folder between passes** (`actions/cache` on `.snow-cache`, `SNOW_CACHE_DIR`), so building answers reads only new rows from Supabase. If the cache is evicted the next pass re-reads the history once. Watch the "Read from Supabase" line in the job summary.
- Known, accepted difference from `assemble`: a day with 23 of its 24 hours (the last day of a run) counts as complete for that run alone, where `assemble` blanked it whenever another model's run reached further. It only matters at the end of the horizon.

- **Supabase's free plan allows 5 GB of egress a month** (data leaving it: every database row and Storage download). It was overrun about 7x once, mostly by the web machines re-reading every forecast run on each wake-up. Rules of thumb now in the code: read resort points only (never the SNOTEL gauge points) on the web tier; `ArchiveBase.get_run_lazy` keeps each run compressed in a shared in-memory memo (`RunMemo`, `SNOW_RUN_CACHE_MB`) and, with `SNOW_CACHE_DIR` set (the Fly volume at `/data`), in an on-disk `PayloadCache`, so a payload crosses the network once per volume; radar frames and pattern cycles are downloaded once into `CachedStore` and served from the machine (`/api/radar/frames/<name>`), never by sending browsers to the bucket; `/api/status` makes no query unless `?detail=1`; the radar page loads only nearby frames until Play. `app/egress.py` counts every byte (`GET /api/metrics` -> `egress`, and the ingest job summary prints it) and pauses big reads at the budget (`/api/status` -> `reads_paused`, 503 with `paused` from routes that need a read). A new feature that reads from the database or bucket must go through these layers and say what it costs per wake-up. Tests: `tests/test_egress.py`.
- **Never read a whole run without point ids** (`get_run_lazy(model, run_key)` with no ids): it skips the memo and the disk cache and pulls every point from Postgres. `verify.record_run` did that for every new run (about 1 GB a month) until it was fixed to ask for the station points only; `tests/test_verify.py` guards it.
- **Files live in R2, not Supabase Storage** (Dec 2026): Storage downloads (pattern cycles 26 MB each, radar frames) were most of the egress that got the project restricted. R2 bytes are counted as `r2` with `billed=False` (`EgressMeter.add`), shown in the job summary and `/api/metrics`, never against the budget. Expected Supabase egress now: 1-3 MB per ingest pass, about 0.4-1 GB a month in all.
- **Caps on the data job too** (it had none: `open_archive` configured the meter for `web` only). Any process with a remote database now gets `SNOW_EGRESS_BUDGET_MB` (job: 1500 a month via the workflow, website: 2500; together under Supabase's 5000) and `SNOW_EGRESS_PASS_CAP_MB` (per process: 60 per scheduled run, or the `read_cap_mb` input of a manual run). The job's counter is saved in `.snow-cache/egress.json`, which `actions/cache` carries between runs. A capped step fails with "read cap ... used"; writes, radar and SNOTEL go on. A manual run can do only some steps (`only`, e.g. `radar`, which reads nothing from Supabase). Copying local runs up (`app.migrate`, `app.derive --from`) is ingress and free; only reading back costs, so `app.migrate --spot-checks` reads one point per check.
- **Models tab scenarios (`/api/scenarios/<id>`) cost:** one `kv_get_many` of 6 documents, about 26 KB of JSON text for a resort (all models, all three levels), then held in the process cache with the other dataset-keyed answers. Nothing is read from payloads when the documents are current. If egress ever matters, zlib+base64 the stored `doc` (about 3x smaller). Each model's colour is a fixed CSS token (`--m1`..`--m6`, by place in `META.models`), used only by that chart; the rest of the site keeps models neutral. Tests: `tests/test_scenarios.py`.
- The ingest job is scheduled every 3 hours (HRRR and the radar change only at 00/06/12/18Z). GitHub drops many scheduled runs: at a 2-hour schedule it really ran 1-4 times a day. The pattern job stores two GEFS cycles a day.

- The forecast `Dataset` is in memory, but the day-over-day and history datasets (`History.dataset_for`) are built from the archive on first use and live only as long as the process. The Fly machine stops when idle, so every cold start rebuilds them. `prewarm()` in `app/main.py` does it in a background thread after each load (default Outlook, every resort's default page, then the run history). History datasets cover resorts only (`assemble(only=...)`), and a view of one resort builds just that resort: `History.dataset_for(models, only=...)` reads only those points (`get_run_lazy(..., point_ids)`) and its memo is a bounded LRU (`MEMO_MAX_LOCS`, never more than the old all-resorts worst case). Pages that show every resort (Outlook, Changes) pass all of them, so each state is built once and shared; a full dataset in memory also answers single-resort requests. Tests: `tests/test_history_scope.py`.
- On `SNOW_ROLE=web` the dataset loads in a background thread (`Service.start(background=True)`), so `/healthz`, the page shell and `/api/status` (with real progress) answer while the archive is read.
- `GET /api/metrics` shows per-route p50/p95, database time, cache hit rate and `boot_to_ready_s`. On the web tier it is closed unless `SNOW_ADMIN_TOKEN` is set as a Fly secret and sent as a bearer token. Every `/api/` answer carries a `Server-Timing` header.
- Settings: `SNOW_CACHE_MB` (32), `SNOW_CACHE_TTL_S` (60). Do not hold more than that in process (rule 9).
- If a first request after a restart is still slow on Fly, read `/api/metrics`: `db` time high means Supabase, total high with low db means CPU (a `shared-cpu-1x` is throttled once its burst credit is spent).

## Model performance (how it works, what to remember)

- **Scored at the gauge, not the resort.** Each SNOTEL station in `stations_data.json` is a forecast point (`st-<number>-<state>`), fetched with the resorts but kept out of `LOCS` so the map and outlook never see it. The target is daily gauge precipitation (liquid), so no snow-ratio guess enters.
- **Snapshots are captured at ingest time** (`ingest_once` step `verify`, before housekeeping), because runs are pruned after `SNOW_RETENTION_DAYS`. The full payloads of station points are themselves dropped after `SNOW_STATION_KEEP_DAYS` (2): they are two thirds of a run's points and the 500 MB database tier cannot hold them for 14 days. The compact rows live `SNOW_VERIFY_DAYS`.
- **Storm track** is judged only by where and when precipitation arrived (regions, timing). No per-model pressure fields are stored.
- **Suggested weights are advice.** Nothing weights the forecasts by them (a `skill` weight mode for `stats.weights` is a possible follow-up, default off).
- Settings: `SNOW_VERIFY_STATIONS_PER_RESORT` (3; 0 turns it off), `SNOW_VERIFY_DAYS`, `SNOW_STATION_KEEP_DAYS`, `SNOW_OBS_DAY_SHIFT`.

## Known gaps

- **SNOTEL day alignment is unconfirmed.** NRCS labels the daily `PREC` column "start of day", which suggests the value dated `d` is the midnight reading that opens day `d` (so `PREC[d] - PREC[d-1]` is day `d-1`). The code assumes the stamped day (`SNOW_OBS_DAY_SHIFT=0`), as the older `_verification` does. Every performance summary reports the lead-1 correlation at -1/0/+1; once a few weeks are scored, set `SNOW_OBS_DAY_SHIFT=-1` if that clearly wins.
- Aspen, Jackson Hole and Big Sky have only one SNTL station with recent precipitation within 60 km; Winter Park and Copper have two.

- `fly.toml` carries the real Fly app name after `fly launch`, but `tests/test_deploy_files.py` asserts the committed value is `CHANGE-ME`. Resolve this before committing `fly.toml`.
- Not yet verified on live infrastructure: a Fly deploy (including the `auto_stop_machines = "stop"` spelling; `true` is the older one), the cold-start time against real Supabase, and the stop/start behaviour.
- Scheduled GitHub workflows auto-disable after 60 days without repository activity; `keepalive.yml` exists to prevent that.
