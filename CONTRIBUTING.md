# Contributing

Thanks for looking. This is a small project with no build step on the front end and a plain FastAPI back end.

## Set up

```bash
./scripts/init.sh --dev --no-ingest        # Windows: .\scripts\init.ps1 --dev --no-ingest
python -m pytest -q
```

The test suite is network-free. The Postgres tests (the archive backend, the least-privilege roles, the migration) skip unless you give them a throwaway server:

```bash
docker run -d --name pgtest -p 5432:5432 -e POSTGRES_PASSWORD=postgres postgres:16
SNOW_TEST_PG_URL=postgresql://postgres:postgres@localhost:5432/postgres python -m pytest -q
```

CI runs the whole suite, Postgres included, on every push and pull request.

## Conventions

- **Tests with every change.** Prefer a test that fails without your change. Several suites exist to hold a promise: `tests/test_workflows.py` (no secrets in shell lines, no `pull_request_target`), `tests/test_db_schema.py` (the web role can only read), `tests/test_deploy_files.py` (Docker, Fly, fonts). If one fails, the change broke a promise, not just a test.
- **Generated file:** `supabase/schema.sql` comes from `app/db_schema.py`. Change the generator, then `python -m app.db_schema > supabase/schema.sql`; a test fails if they drift.
- **SQL lives in `app/archive.py` only**, written once for SQLite and Postgres (`?` placeholders, `ON CONFLICT`). Do not add backend-specific SQL elsewhere.
- **Python 3.11 syntax.** `tests/test_deploy_files.py` parses everything against the 3.11 grammar.
- **No secrets, ever.** Settings come from the environment (`app/config.py`); real values go in a git-ignored `.env`, repository secrets or `fly secrets`, never in the code, the workflows or `fly.toml`.
- **Keep the front end build-free:** plain JS modules under `static/js`, no bundler, no CDN (the only outside requests are map tiles).
- **Memory matters on the web tier.** It runs in 512 MB. Avoid holding decoded forecast payloads or per-state data beyond what `Service` and `History` already keep; see `app/archive.py` (`LazyRun`) and the compact datasets in `app/service.py`.

## Good first contributions

- Move the Colorado-specific parts (`app/resorts.py`, the time zone, map bounds) into a region config file, so others can point the app at their own mountains.
- A forecast-history chart on the resort page from `/api/rollup/{id}` (the data and endpoint exist; the chart does not).
- More resorts, and corrections to coordinates and elevations (some are approximate).

## Pull requests

Describe what changed and why, and say how you checked it. Please keep changes focused: one fix or feature per pull request.
