# Supabase setup

The hosted site keeps its forecast archive in one Supabase project (**Postgres**) and its big files (radar frames, pressure-pattern cycles) in a private **Cloudflare R2** bucket. The free plans of both are enough. Nothing here is needed to run the app locally.

Why R2 for the files: Supabase's free plan allows 5 GB of egress a month, and every Storage download counts. The pattern cycles alone (26 MB each, several a day) could use most of it. R2 charges nothing for egress, and its free tier (10 GB stored, 1M writes, 10M reads a month) covers this site. A Supabase Storage bucket still works (`SNOW_STORAGE=supabase`, the older setup) but is not recommended. Step 2 creates it **private** (and turns an existing public one private), so reading it needs the service-role key, which must never go to a web host.

```
GitHub Actions (cron) --snow_ingest role--> Supabase Postgres  <--web_ro role (read only)-- web host
                      --R2 read-write token--> R2 bucket       <--R2 read-only token------- web host (downloads each file once)
```

| Who | Holds | Can |
|---|---|---|
| the scheduled ingest job | `SNOW_DB_URL` (role `snow_ingest`), an R2 Object Read & Write token | read and write the `snow` tables, write the bucket. Cannot create or drop tables |
| the web host | `SNOW_DB_URL` (role `web_ro`), an R2 Object Read token | `SELECT` on the `snow` tables, read the bucket. **Cannot change anything** |
| the browser | nothing | calls the app's own API, which also serves the radar images |
| you, once | the project's admin (`postgres`) connection | apply the schema, run the migration |

The tables live in their own schema, `snow`, not `public`, so Supabase's auto-generated Data API never exposes them; row-level security is on as a second wall (`anon` and `authenticated` get nothing).

## 1. Create the project

1. [supabase.com](https://supabase.com) -> New project (free plan). Pick the region nearest the web host. Save the database password.
2. **Connect** (top bar) -> **Connection string**. Choose the **pooler** string (the *Session pooler*, port 5432, works everywhere; the *Transaction pooler*, port 6543, suits a web host with many connections). Use a pooler, not the direct connection: the direct host is IPv6-only on the free plan and GitHub's runners are IPv4-only.
   It looks like `postgresql://postgres.<project-ref>:<password>@aws-0-<region>.pooler.supabase.com:5432/postgres`. This is your **admin URL**: keep it on your own machine and never put it in a secret store the jobs can read.

> **Upgrading an existing project:** the table `run_daily` (precomputed forecast arrays) was added later. Re-run step 2 (it is idempotent), then fill it once without reading the database: `python -m app.derive --from data/archive.db --to "$SNOW_DB_URL" --schema snow` (any runs the local file does not hold are filled by the next `ingest` pass), then run the `ingest` workflow once so `aggregate` stores the default answers.

## 2. Create the tables, roles and bucket

From the repository, on your machine:

```bash
python -m app.db_schema --apply "<ADMIN URL>" --set-passwords
```

This runs [`schema.sql`](schema.sql) and gives the two roles random passwords. It prints the two connection strings **once**: copy them now. (Prefer the SQL editor? Paste `schema.sql`, then `ALTER ROLE snow_ingest PASSWORD '...'; ALTER ROLE web_ro PASSWORD '...';` and build the URLs by swapping the user: pooler users are `snow_ingest.<project-ref>` and `web_ro.<project-ref>`.) It is safe to run again after an upgrade; `--set-passwords` rotates the passwords, so only add it when you mean to.

## 3. Move your existing data (optional)

```bash
python -m app.migrate --from data/archive.db --to "<snow_ingest URL>" --schema snow --dry-run   # what would be copied, and the size
python -m app.migrate --from data/archive.db --to "<snow_ingest URL>" --schema snow --days 14
```

Full forecast runs from the last 14 days and the newest run of every model are copied, with their original timestamps. Older days become daily rollups. Your SQLite file is only read. Repeating the command is harmless. The archive grows by about 5 MB a day, so a 14-day window is roughly 70 MB of the 500 MB free database; the dry run prints the size and warns above 80%, in which case lower `--days`.

## 4. File storage (Cloudflare R2)

1. [dash.cloudflare.com](https://dash.cloudflare.com) -> **R2**. Cloudflare asks for a payment method before R2 can be used, even on the free tier.
2. **Create bucket** `snow-blobs` (any location). Leave public access off: the app reads with a token.
3. R2 -> **Manage API tokens** -> create two tokens, both scoped to that bucket only:
   - **Object Read & Write** for the ingest job;
   - **Object Read** for the web host.
   Each shows an Access Key ID and a Secret Access Key once, and the S3 endpoint `https://<account-id>.r2.cloudflarestorage.com`.
4. Copy the **Project URL** from Supabase (Project settings -> **API**). The service_role key is no longer needed by anything.

## 5. GitHub (the ingest job)

Repository -> Settings -> Secrets and variables -> Actions:

| Kind | Name | Value |
|---|---|---|
| Secret | `SNOW_DB_URL` | the `snow_ingest` URL from step 2 |
| Secret | `SNOW_R2_ACCESS_KEY_ID`, `SNOW_R2_SECRET_ACCESS_KEY` | the R2 **Object Read & Write** token from step 4 |
| Variable | `SNOW_R2_ENDPOINT` | `https://<account-id>.r2.cloudflarestorage.com` |
| Variable (optional) | `SNOW_R2_BUCKET` | if the bucket is not called `snow-blobs` |
| Variable | `SNOW_SUPABASE_URL` | the Project URL (not secret) |
| Variable | `SNOW_INGEST_ENABLED` | `true` (the jobs do nothing without it, so forks never run them) |
| Variable (optional) | `SNOW_CONTACT` | an email or your site URL, sent in the User-Agent to Open-Meteo / NOAA |

The first runs: Actions -> **ingest** -> Run workflow, then **pattern**. Each run page shows a results table. The repository should be **public**: public repositories get free Actions minutes, while a private one has a monthly allowance (2,000 minutes on the free plan at the time of writing) that a frequent job could use up. In a private repo, lengthen the cron in `ingest.yml`.

Secrets are encrypted, masked in logs, and not given to pull requests from forks. Nothing sensitive is ever committed: `.env` is git-ignored and only `.env.example` (placeholders) is in the repo.

## 6. The web host

Give it only the read-only role and the read-only R2 token:

```
SNOW_ROLE=web
SNOW_DB_URL=<web_ro URL from step 2>
SNOW_DB_SCHEMA=snow
SNOW_STORAGE=r2
SNOW_R2_ENDPOINT=<the R2 endpoint>
SNOW_R2_ACCESS_KEY_ID=<Object Read token key id>
SNOW_R2_SECRET_ACCESS_KEY=<Object Read token secret>
SNOW_SUPABASE_URL=<Project URL>
SNOW_CACHE_DIR=/data
SNOW_CONTACT=<same as above>
```

With `SNOW_CACHE_DIR` on a persistent disk, every file and forecast payload crosses the network once per disk, not once per visitor.

(`SNOW_ROLE=web` turns on the trimmed status, the rate limit and the closed refresh endpoints by itself.)

## Things to know

- **Free-plan pause:** a project with no activity for 7 days is paused. The weather ingest (8 passes a day) and the terrain job keep it active.
- **Egress:** over the 5 GB a month the free plan allows, Supabase restricts the project until the billing cycle resets (or until an upgrade to Pro). Each `ingest` run summary prints "Read from Supabase"; expect 1-3 MB of database and no storage per pass, about 0.4-1 GB a month with the web host.
- **Read caps:** the data job may read at most 60 MB from Supabase per run and 1,500 MB a month (GitHub variable `SNOW_EGRESS_BUDGET_MB`); the web host 2,500 MB a month. A manual run (Actions -> ingest -> Run workflow) can set its own `read_cap_mb` and run only some steps (`only`, e.g. `radar`). Writing into Supabase (new runs, `app.migrate`) is free; reading out is what counts.
- **Scheduled workflows** are switched off by GitHub after 60 days without repository activity; `keepalive.yml` tries to prevent that (best effort, see the file). Any push also resets the clock.
- **Rotating a secret:** `--set-passwords` again, then update the GitHub / host secret. The old password stops working immediately.
- **Leaked a key?** service_role: Project settings -> API -> reset JWT secret (rotates every key). A role password: `--set-passwords`.
- **Not verified against a live project yet:** the Storage REST calls and the `storage.buckets` step are tested against a local stand-in of the API, and the schema, roles, migration and both jobs against a real Postgres, but not yet against Supabase itself. Also unconfirmed until then: the pooler's `user.<project-ref>` naming for the custom roles, and that Storage honours the `Cache-Control` the app sends. The first `ingest` run on a real project is the check; if the bucket step, a login or an upload fails, the run page shows the error.
- **R2 not yet verified against a real bucket:** the signer matches AWS's published SigV4 examples and the client is tested against a local stand-in (`tests/fake_r2.py`), but the first `ingest` and `pattern` runs with real tokens are the check. A `403 SignatureDoesNotMatch` there means a wrong secret or endpoint, not a code fault, until shown otherwise.
