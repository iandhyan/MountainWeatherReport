# Deploying the website on Fly.io

The hosted site is two independent pieces: a **data job** that fills a Supabase project (GitHub Actions, see [`../supabase/README.md`](../supabase/README.md)) and a **read-only website** that serves it. This page deploys the website: one small Fly.io machine built from the `web` target of the [`Dockerfile`](../Dockerfile).

Do the Supabase steps first (project, schema, roles, GitHub secrets, a first successful `ingest` run). The website then needs only two things from them: the **`web_ro` connection string** and the **project URL**. It must not get the service-role key.

## 1. One-time setup

Install [flyctl](https://fly.io/docs/flyctl/install/) and sign in (`fly auth login`; Fly asks for a card even for small machines). From the repository root:

```bash
fly launch --no-deploy --copy-config --name <your-app-name>
```

`--copy-config` keeps [`fly.toml`](../fly.toml) as it is (the app name is filled in; answer **no** to adding a Postgres or Redis, and no to deploying now). The region in `fly.toml` should be near your Supabase project; change `primary_region` if not (`fly platform regions`).

## 2. Secrets

Everything project-specific is a Fly secret, so the repository stays generic and public:

```bash
fly secrets set \
  SNOW_DB_URL='<the web_ro connection string>' \
  SNOW_SUPABASE_URL='https://<project-ref>.supabase.co' \
  SNOW_CONTACT='you@example.com'
```

`fly.toml` already sets `SNOW_ROLE=web`, `SNOW_STORAGE=supabase` and `SNOW_DB_SCHEMA=snow`. Do **not** set `SNOW_SUPABASE_KEY` here: the web tier reads the public bucket and has no business writing to it. (`SNOW_ROLE=web` also turns on the trimmed `/api/status`, the rate limit and the closed refresh endpoints.)

## 3. Deploy and check

```bash
fly deploy
fly status
curl https://<your-app-name>.fly.dev/healthz          # {"ok":true}
curl https://<your-app-name>.fly.dev/api/status       # "ready": true once the dataset has loaded
```

Open the site. If `ready` stays false, `fly logs` shows why (usually a wrong `SNOW_DB_URL`, or the ingest job has not stored a first run yet). Later releases are just `fly deploy`.

## 4. Your own domain (optional)

```bash
fly certs add example.com
```

Fly prints the DNS records to create at your registrar; HTTPS is automatic once they resolve. A domain costs about $10 a year; the `.fly.dev` address is free.

## Cost

The machine is a `shared-cpu-1x` with 512 MB. With `auto_stop_machines = "stop"` and `min_machines_running = 0` (as shipped) Fly stops it when nobody is visiting and starts it on the next request, and a stopped machine is not billed for CPU or RAM. The price is a cold start of roughly 10 to 20 seconds on the first visit after a quiet spell, while the forecast dataset loads from Postgres. For a site you want always warm, set `min_machines_running = 1`; that is roughly $3 to $4 a month at the time of writing (check [Fly's pricing](https://fly.io/docs/about/pricing/)). Supabase and GitHub Actions are free at this size, so the machine is essentially the whole bill.

## Memory: measured, and what to do if it grows

Measured on the `web` image, run with a hard 512 MB limit and no swap, after loading every page and every heavy API several times:

| | |
|---|---|
| dataset loaded, idle | about 160 MB |
| after every page and API | about 260 MB steady, 305 MB peak (process) |
| container peak including file cache | 356 MB of 512 MB, no out-of-memory kill |

The two things that keep it there: forecast runs stay compressed until a single point is needed (loading all of them decoded peaked near 500 MB), and the older runs behind the "what changed" views are kept as compact snow-only datasets, about 2.5 MB each. The main growth risk is the number of stored forecast states: they are held in memory for the changes views. With the shipped 14-day retention that is a few dozen. If `fly logs` ever shows the machine being out-of-memory killed, either lower `SNOW_RETENTION_DAYS` for the ingest job or scale up: `fly scale memory 1024` (about double the price).

## Operating notes

- **Logs:** `fly logs`. **Restart:** `fly machine restart`. **Remove everything:** `fly apps destroy <name>`.
- **Rate limiting** is per machine and trusts Fly's `Fly-Client-IP` header for the visitor's address, which is correct behind Fly's proxy. Do not point another proxy at this app without checking that header.
- **The site never fetches data itself.** If the pages go stale, look at the GitHub Actions `ingest` runs, not at Fly.
- **A database blip** does not restart the machine: `/healthz` checks only that the process is up, and the site keeps serving the dataset it has loaded until the database returns.

## Speed and metrics

- **Caching.** Answers are cached in the process (`SNOW_CACHE_MB`, default 32; `SNOW_CACHE_TTL_S`, default 60 for answers that read the database). A new forecast run invalidates the forecast-derived answers on its own. Browsers also get an `ETag` and a short `Cache-Control`.
- **Cold start.** The machine stops when idle. On start the site answers at once and shows real loading progress while the dataset is read in the background; the run-over-run history is then rebuilt in the background too, so the first few clicks can still be slower than later ones. `min_machines_running = 1` in `fly.toml` removes the cold start for a small monthly cost.
- **Metrics.** Every `/api/` answer has a `Server-Timing` header (browser DevTools, Network, Timing). `GET /api/metrics` gives per-route p50/p95, database time, cache hit rate, dataset age and `boot_to_ready_s`. It is closed on the public site unless you set a token: `fly secrets set SNOW_ADMIN_TOKEN=<a long random value>`, then `curl -H "Authorization: Bearer <token>" https://<your-app-name>.fly.dev/api/metrics`. Slow requests (over 1 s) also log a `snow.perf` line in `fly logs`.

## What was and was not tested

Tested here: the `web` image builds, starts, passes its health check and runs as a non-root user; under the 512 MB limit above all 28 pages and APIs returned 200; refresh returned 403; the `full` image decoded real radar and HRRR GRIB files on Linux; `fly.toml` parses and its values are checked by the test suite.

**Not tested:** an actual `fly launch` / `fly deploy` (no flyctl or Fly account was available), so Fly-side behavior such as the stop/start timing, the `auto_stop_machines = "stop"` syntax on your flyctl version, and the cold-start time over a real Supabase connection are unconfirmed until your first deploy. If `fly deploy` rejects the file, `auto_stop_machines = true` is the older spelling of the same setting.
