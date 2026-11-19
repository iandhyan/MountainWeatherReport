"""Runtime settings, read once from the environment (and an optional .env file in the repo root).

Defaults reproduce the original single-process, local behaviour, so a plain `uvicorn app.main:app` works with no setup.

    SNOW_ROLE      all (default) | web | ingest.  `web` serves only and never polls; `ingest` is for the
                   scheduled job (python -m app.ingest_once).  Later steps of the deployment plan use this.
    SNOW_OFFLINE=1 never call the network (serve the archive only)
    SNOW_POLL=0    do not poll for new runs
    SNOW_RADAR=0 / SNOW_SNOTEL=0 / SNOW_HRRR=0 / SNOW_PATTERN=0   turn one background job off
    SNOW_ARCHIVE   path of the SQLite archive (default data/archive.db)
    SNOW_DB_URL    postgresql://... to use Postgres (e.g. Supabase) instead of SQLite; SNOW_DB_SCHEMA picks a schema
    SNOW_RETENTION_DAYS / SNOW_ROLLUP_DAYS   prune old runs / old daily rollups after this many days (0 = keep forever)
    SNOW_STORAGE   local (default) | supabase: where radar frames and GEFS pattern cycles live
    SNOW_SUPABASE_URL / SNOW_SUPABASE_BUCKET / SNOW_SUPABASE_KEY   the project URL, a public-read bucket (default snow-public),
                   and the service-role key (only the ingest job needs it; never put it in the web tier or the repo)
    SNOW_PATTERN_KEEP   GEFS pattern cycles to keep in storage (default 6)
    SNOW_PUBLIC=1  the site is open to strangers (always true for SNOW_ROLE=web): /api/status hides internals, requests are
                   rate-limited (SNOW_RATE_LIMIT per minute per client, default 240; 0 = off) and POST /api/refresh is closed
    SNOW_ADMIN_TOKEN   (secret) lets a caller who sends `Authorization: Bearer <token>` use POST /api/refresh
    SNOW_WATCH_S   how often a web-only process checks the archive for a newer run (default 300 for SNOW_ROLE=web)
    SNOW_CONTACT   contact string put in the User-Agent of outbound requests (recommended for a public deployment)
"""
from __future__ import annotations

import os
from dataclasses import dataclass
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
    storage: str = "local"       # where radar frames and pattern cycles live: local | supabase
    supabase_url: str = ""       # https://<project>.supabase.co
    supabase_key: str = ""       # service-role key: only the ingest job sets it (SECRET); the web tier reads the public bucket
    supabase_bucket: str = "snow-public"
    pattern_keep: int = 6        # GEFS pattern cycles kept in storage
    public: bool = False         # exposed to strangers: trims /api/status, rate-limits, no open refresh
    admin_token: str = ""        # (SECRET) bearer token that unlocks POST /api/refresh; unset = see app/security.py
    rate_limit: int = 0          # API requests per minute per client (0 = off); on by default when public
    watch_s: float = 0           # a web-only process looks for newer runs in the archive this often (seconds)

    @classmethod
    def from_env(cls, env=None) -> "Settings":
        env = os.environ if env is None else env
        role = env.get("SNOW_ROLE", "all").strip().lower() or "all"
        if role not in ("all", "web", "ingest"):
            raise ValueError(f"SNOW_ROLE must be all, web or ingest (got {role!r})")
        storage = env.get("SNOW_STORAGE", "local").strip().lower() or "local"
        if storage not in ("local", "supabase"):
            raise ValueError(f"SNOW_STORAGE must be local or supabase (got {storage!r})")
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
            supabase_url=supabase_url,
            supabase_key=env.get("SNOW_SUPABASE_KEY", "").strip(),
            supabase_bucket=env.get("SNOW_SUPABASE_BUCKET", "").strip() or "snow-public",
            pattern_keep=max(1, int(_days(env, "SNOW_PATTERN_KEEP") or 6)),
            public=public,
            admin_token=env.get("SNOW_ADMIN_TOKEN", "").strip(),
            rate_limit=int(_days(env, "SNOW_RATE_LIMIT")) if env.get("SNOW_RATE_LIMIT", "").strip() else (240 if public else 0),
            watch_s=_days(env, "SNOW_WATCH_S") if env.get("SNOW_WATCH_S", "").strip() else (300.0 if role == "web" else 0.0),
        )


load_dotenv()
settings = Settings.from_env()
