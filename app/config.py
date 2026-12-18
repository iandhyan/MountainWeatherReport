"""Runtime settings, read once from the environment (and an optional .env file in the repo root).

Defaults reproduce the original single-process, local behaviour, so a plain `uvicorn app.main:app` works with no setup.

    SNOW_ROLE      all (default) | web | ingest.  `web` serves only and never polls; `ingest` is for the
                   scheduled job (python -m app.ingest_once).  Later steps of the deployment plan use this.
    SNOW_OFFLINE=1 never call the network (serve the archive only)
    SNOW_POLL=0    do not poll for new runs
    SNOW_TERRAIN_MAPS=0   hide the Terrain page's "Published map" view (the resorts' own trail-map images, see app/terrain.py)
    SNOW_RADAR=0 / SNOW_SNOTEL=0 / SNOW_HRRR=0 / SNOW_PATTERN=0   turn one background job off
    SNOW_ARCHIVE   path of the SQLite archive (default data/archive.db)
    SNOW_DB_URL    postgresql://... to use Postgres (e.g. Supabase) instead of SQLite; SNOW_DB_SCHEMA picks a schema
    SNOW_RETENTION_DAYS / SNOW_ROLLUP_DAYS   prune old runs / old daily rollups after this many days (0 = keep forever)
    SNOW_STORAGE   local (default) | r2 | supabase: where radar frames and GEFS pattern cycles live. r2 (Cloudflare R2) is the hosted
                   choice: it has no egress fee, and these files were most of the Supabase egress
    SNOW_R2_ENDPOINT / SNOW_R2_BUCKET   https://<account id>.r2.cloudflarestorage.com and the bucket (default snow-blobs)
    SNOW_R2_ACCESS_KEY_ID / SNOW_R2_SECRET_ACCESS_KEY   (SECRET) an R2 API token: Object Read & Write for the ingest job,
                   Object Read only for the web tier
    SNOW_SUPABASE_URL / SNOW_SUPABASE_BUCKET / SNOW_SUPABASE_KEY   the project URL, a private bucket (default snow-public),
                   and the service-role key (only the ingest job needs it; never put it in the web tier or the repo)
    SNOW_PATTERN_KEEP   GEFS pattern cycles to keep in storage (default 6)
    SNOW_PUBLIC=1  the site is open to strangers (always true for SNOW_ROLE=web): /api/status hides internals, requests are
                   rate-limited (SNOW_RATE_LIMIT per minute per client, default 240; 0 = off) and POST /api/refresh is closed
    SNOW_STATIC_RATE_LIMIT   pages and static files per minute per client on a public site (default 1200; 0 = off)
    SNOW_MAX_MISSES   answers the response cache may compute at the same time (default 3); the rest wait a few seconds, then get a 503
    SNOW_ADMIN_TOKEN   (secret) lets a caller who sends `Authorization: Bearer <token>` use POST /api/refresh
    SNOW_WATCH_S   how often a web-only process checks the archive for a newer run (default 300 for SNOW_ROLE=web)
    SNOW_CONTACT   contact string put in the User-Agent of outbound requests (recommended for a public deployment)
    SNOW_CACHE_MB  size cap of the in-process response cache (default 32; 0 = no cache). See app/cache.py
    SNOW_CACHE_TTL_S   how long an answer that reads the database (history, HRRR, SNOTEL, rollups) is reused (default 60);
                   also how long a web-only process reuses archive reads such as the status counts
    SNOW_VERIFY_DAYS   keep per-model station forecast snapshots (model performance, app/verify.py) this many days (default 200; 0 = forever)
    SNOW_VERIFY_STATIONS_PER_RESORT   SNOTEL stations per resort that get their own forecast point for verification (default 3, 0 = off)
    SNOW_STATION_KEEP_DAYS   how long the full forecast payloads of the station points are stored (default 2; 0 = as long as every other
                   run). Their compact daily snapshots, which the scores use, are kept SNOW_VERIFY_DAYS; the payloads are 2/3 of a day's data
    SNOW_RUN_CACHE_MB   compressed forecast runs shared in memory by every view (default 48)
    SNOW_CACHE_DIR   a folder on a persistent disk (the Fly volume, /data): payloads read from Postgres are kept there, so a restart
                   re-reads only runs it has never seen; also holds pattern cycles and the read counter. Unset = no disk cache
    SNOW_CACHE_DIR_MB   cap of the payload cache there (default 600)
    SNOW_EGRESS_BUDGET_MB   megabytes the web tier may read from Supabase per month before it pauses big reads (default 2500 on
                   SNOW_ROLE=web, otherwise 0 = no limit); SNOW_EGRESS_DAY_FRACTION is the share one day may use (default 0.05)
    SNOW_EGRESS_PASS_CAP_MB   megabytes one process may read from Supabase before big reads are refused (default 0 = no cap; the
                   data job's workflow sets it per run)
    SNOW_OBS_DAY_SHIFT   which forecast day a SNOTEL daily precipitation increment belongs to: 0 = the day it is dated (default),
                   -1 = the day before (NRCS labels the daily PREC column "start of day"). Scores report their own check of this
"""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def load_dotenv(path: Path | None = None) -> None:
    """Minimal .env reader (KEY=VALUE per line, # comments). Real environment variables win over the file."""
    path = path or ROOT / ".env"
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        return
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        key, value = key.strip(), value.strip().strip("'\"")
        if key and key not in os.environ:
            os.environ[key] = value


def _days(env, name: str) -> float:
    raw = env.get(name, "").strip()
    if not raw:
        return 0.0
    try:
        v = float(raw)
    except ValueError:
        raise ValueError(f"{name} must be a number of days (got {raw!r})") from None
    if v < 0:
        raise ValueError(f"{name} must not be negative")
    return v


def _shift(env, name: str) -> int:
    raw = env.get(name, "").strip()
    if not raw:
        return 0
    if raw not in ("-1", "0", "1"):
        raise ValueError(f"{name} must be -1, 0 or 1 (got {raw!r})")
    return int(raw)


@dataclass(frozen=True)
class Settings:
    role: str
    offline: bool
    poll: bool
    radar: bool
    snotel: bool
    hrrr: bool
    pattern: bool
    archive_path: Path
    contact: str
    db_url: str = ""             # postgresql://... -> Postgres archive instead of the SQLite file
    db_schema: str = ""          # optional Postgres schema (search_path); empty = the database default
    retention_days: float = 0    # prune forecast runs older than this (0 = keep everything)
    rollup_days: float = 0       # prune daily rollups older than this (0 = keep everything)
    storage: str = "local"       # where radar frames and pattern cycles live: local | r2 | supabase
    r2_endpoint: str = ""        # https://<account id>.r2.cloudflarestorage.com
    r2_bucket: str = "snow-blobs"
    r2_access_key_id: str = field(default="", repr=False)       # (SECRET) an R2 API token's key id: read-write for the ingest job, read-only for the web tier
    r2_secret_access_key: str = field(default="", repr=False)   # (SECRET)
    supabase_url: str = ""       # https://<project>.supabase.co
    supabase_key: str = ""       # service-role key (SECRET): only the ingest job sets it; never a public web host (use r2 there)
    supabase_bucket: str = "snow-public"
    pattern_keep: int = 6        # GEFS pattern cycles kept in storage
    public: bool = False         # exposed to strangers: trims /api/status, rate-limits, no open refresh
    admin_token: str = ""        # (SECRET) bearer token that unlocks POST /api/refresh; unset = see app/security.py
    rate_limit: int = 0          # API requests per minute per client (0 = off); on by default when public
    static_rate_limit: int = 0   # static files and pages per minute per client (0 = off); on by default when public. A first view of the 3D map is a few hundred small files
    max_misses: int = 3          # answers the response cache may compute at once (the rest wait, then get a 503), so a flood of uncached requests cannot starve the cached ones
    watch_s: float = 0           # a web-only process looks for newer runs in the archive this often (seconds)
    cache_mb: int = 32           # response cache cap in megabytes (0 = off)
    cache_ttl_s: float = 60.0    # reuse time for answers that read the database
    verify_days: float = 200     # keep station forecast snapshots this long (0 = forever)
    verify_stations: int = 3     # SNOTEL stations per resort with their own forecast point (0 = model performance off)
    station_keep_days: float = 2   # keep the full payloads of station points this long (their daily snapshots are kept per verify_days)
    obs_day_shift: int = 0       # SNOTEL daily precipitation dated d describes forecast day d + shift
    run_cache_mb: float = 48     # compressed forecast runs kept in memory and shared by every view (app/archive.py RunMemo)
    cache_dir: str = ""          # a folder on a persistent disk (the Fly volume): payloads read from Postgres, pattern cycles, the read counter
    cache_dir_mb: float = 600    # cap of the payload cache in that folder
    egress_budget_mb: float = 0  # megabytes the web tier may read from Supabase per month (0 = no limit); see app/egress.py
    egress_day_fraction: float = 0.05   # the share of that budget one day may use
    egress_pass_cap_mb: float = 0.0      # megabytes one process may read from Supabase (0 = no cap); the data job sets it per run
    terrain_maps: bool = True    # the Terrain page's "Published map" view (the resorts' own trail-map images); SNOW_TERRAIN_MAPS=0 turns it off

    @classmethod
    def from_env(cls, env=None) -> "Settings":
        env = os.environ if env is None else env
        role = env.get("SNOW_ROLE", "all").strip().lower() or "all"
        if role not in ("all", "web", "ingest"):
            raise ValueError(f"SNOW_ROLE must be all, web or ingest (got {role!r})")
        storage = env.get("SNOW_STORAGE", "local").strip().lower() or "local"
        if storage not in ("local", "r2", "supabase"):
            raise ValueError(f"SNOW_STORAGE must be local, r2 or supabase (got {storage!r})")
        r2 = {k: env.get(f"SNOW_R2_{k.upper()}", "").strip() for k in ("endpoint", "bucket", "access_key_id", "secret_access_key")}
        if storage == "r2":
            missing = [f"SNOW_R2_{k.upper()}" for k in ("endpoint", "access_key_id", "secret_access_key") if not r2[k]]
            if missing:
                raise ValueError(f"SNOW_STORAGE=r2 needs {', '.join(missing)}")
        supabase_url = env.get("SNOW_SUPABASE_URL", "").strip().rstrip("/")
        if storage == "supabase" and not supabase_url:
            raise ValueError("SNOW_STORAGE=supabase needs SNOW_SUPABASE_URL")
        public = role == "web" or env.get("SNOW_PUBLIC") == "1"
        offline = env.get("SNOW_OFFLINE") == "1"
        # a web-only process never talks to upstream services; the ingest job does that elsewhere
        can_poll = role != "web" and not offline and env.get("SNOW_POLL") != "0"

        def job(name: str) -> bool:
            return can_poll and env.get(name) != "0"

        return cls(
            role=role,
            offline=offline or role == "web",
            poll=can_poll,
            radar=role != "web" and not offline and env.get("SNOW_RADAR") != "0",
            snotel=job("SNOW_SNOTEL"),
            hrrr=job("SNOW_HRRR"),
            pattern=job("SNOW_PATTERN"),
            archive_path=Path(env.get("SNOW_ARCHIVE") or ROOT / "data" / "archive.db"),
            contact=env.get("SNOW_CONTACT", "").strip(),
            db_url=env.get("SNOW_DB_URL", "").strip(),
            db_schema=env.get("SNOW_DB_SCHEMA", "").strip(),
            retention_days=_days(env, "SNOW_RETENTION_DAYS"),
            rollup_days=_days(env, "SNOW_ROLLUP_DAYS"),
            storage=storage,
            r2_endpoint=r2["endpoint"].rstrip("/"),
            r2_bucket=r2["bucket"] or "snow-blobs",
            r2_access_key_id=r2["access_key_id"],
            r2_secret_access_key=r2["secret_access_key"],
            supabase_url=supabase_url,
            supabase_key=env.get("SNOW_SUPABASE_KEY", "").strip(),
            supabase_bucket=env.get("SNOW_SUPABASE_BUCKET", "").strip() or "snow-public",
            pattern_keep=max(1, int(_days(env, "SNOW_PATTERN_KEEP") or 6)),
            public=public,
            admin_token=env.get("SNOW_ADMIN_TOKEN", "").strip(),
            rate_limit=int(_days(env, "SNOW_RATE_LIMIT")) if env.get("SNOW_RATE_LIMIT", "").strip() else (240 if public else 0),
            static_rate_limit=int(_days(env, "SNOW_STATIC_RATE_LIMIT")) if env.get("SNOW_STATIC_RATE_LIMIT", "").strip() else (1200 if public else 0),
            max_misses=max(1, int(_days(env, "SNOW_MAX_MISSES"))) if env.get("SNOW_MAX_MISSES", "").strip() else 3,
            watch_s=_days(env, "SNOW_WATCH_S") if env.get("SNOW_WATCH_S", "").strip() else (300.0 if role == "web" else 0.0),
            cache_mb=int(_days(env, "SNOW_CACHE_MB")) if env.get("SNOW_CACHE_MB", "").strip() else 32,
            cache_ttl_s=_days(env, "SNOW_CACHE_TTL_S") if env.get("SNOW_CACHE_TTL_S", "").strip() else 60.0,
            verify_days=_days(env, "SNOW_VERIFY_DAYS") if env.get("SNOW_VERIFY_DAYS", "").strip() else 200.0,
            verify_stations=int(_days(env, "SNOW_VERIFY_STATIONS_PER_RESORT")) if env.get("SNOW_VERIFY_STATIONS_PER_RESORT", "").strip() else 3,
            station_keep_days=_days(env, "SNOW_STATION_KEEP_DAYS") if env.get("SNOW_STATION_KEEP_DAYS", "").strip() else 2.0,
            obs_day_shift=_shift(env, "SNOW_OBS_DAY_SHIFT"),
            run_cache_mb=_days(env, "SNOW_RUN_CACHE_MB") if env.get("SNOW_RUN_CACHE_MB", "").strip() else 48.0,
            cache_dir=env.get("SNOW_CACHE_DIR", "").strip(),
            cache_dir_mb=_days(env, "SNOW_CACHE_DIR_MB") if env.get("SNOW_CACHE_DIR_MB", "").strip() else 600.0,
            egress_budget_mb=_days(env, "SNOW_EGRESS_BUDGET_MB") if env.get("SNOW_EGRESS_BUDGET_MB", "").strip() else (
                2500.0 if role == "web" else 0.0),
            egress_day_fraction=min(max(_days(env, "SNOW_EGRESS_DAY_FRACTION"), 0.0), 1.0)
            if env.get("SNOW_EGRESS_DAY_FRACTION", "").strip() else 0.05,
            egress_pass_cap_mb=max(_days(env, "SNOW_EGRESS_PASS_CAP_MB"), 0.0),
            terrain_maps=env.get("SNOW_TERRAIN_MAPS", "1").strip() != "0",
        )


load_dotenv()
settings = Settings.from_env()
