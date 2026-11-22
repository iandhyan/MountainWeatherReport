"""Where the bulky generated files live: radar PNG frames and GEFS pressure-pattern cycles.

    LocalStore     a directory on disk (the default; today's layout: radar_cache/, data/pattern/)
    SupabaseStore  a Supabase Storage bucket, over its REST API (plain `requests`, no extra SDK)

A store holds flat object names under one namespace ("radar" or "pattern"); in a bucket the namespace is a folder prefix.
The hosted setup splits who may do what:
  * the ingest job holds the service key: it can put / list / delete;
  * the web tier holds no key: it only GETs from the bucket's public URL, so it can read a bucket it cannot list.
    That is why readers find the newest object through a small pointer file (pattern/latest.json, radar/manifest.json)
    instead of listing.
Stale objects are deleted by the writer. Object names embed their content identity (model, run, grid), so a name's bytes
never change and can be cached forever.
"""
from __future__ import annotations

import os
import re
import tempfile
import threading
from pathlib import Path
from urllib.parse import quote

import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

ROOT = Path(__file__).resolve().parent.parent
LOCAL_DIRS = {"radar": ROOT / "radar_cache", "pattern": ROOT / "data" / "pattern"}
_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")


class StoreError(Exception):
    pass


def check_name(name: str) -> str:
    """Object names are flat file names: no folders, no dots-only, no traversal."""
    if not _NAME.match(name) or ".." in name:
        raise StoreError(f"bad object name {name!r}")
    return name


class BlobStore:
    """The interface both stores implement."""
    local = False

    def put(self, name: str, data: bytes, content_type: str = "application/octet-stream", cache: str | None = None) -> None:
        raise NotImplementedError

    def get(self, name: str) -> bytes | None:
        """The object's bytes, or None if it does not exist."""
        raise NotImplementedError

    def exists(self, name: str) -> bool:
        raise NotImplementedError

    def list(self) -> list[str]:
        """All object names, sorted."""
        raise NotImplementedError

    def delete(self, names: list[str]) -> None:
        raise NotImplementedError

    def public_url(self, name: str) -> str | None:
        """A URL a browser can fetch directly, or None when only this app serves the object."""
        return None

    def stamp(self, name: str) -> float | None:
        """Changes when the object's bytes are replaced in place; None when objects are immutable."""
        return None


class LocalStore(BlobStore):
    local = True

    def __init__(self, root: str | Path):
        self.root = Path(root)                  # created on first write, never at import time

    def path(self, name: str) -> Path:
        return self.root / check_name(name)

    def put(self, name, data, content_type="application/octet-stream", cache=None):
        p = self.path(name)
        p.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=p.parent, suffix=".tmp")      # write then rename: a reader never sees half a file
        try:
            with os.fdopen(fd, "wb") as f:
                f.write(data)
            os.replace(tmp, p)
        except BaseException:
            Path(tmp).unlink(missing_ok=True)
            raise

    def get(self, name):
        try:
            return self.path(name).read_bytes()
        except FileNotFoundError:
            return None

    def exists(self, name):
        return self.path(name).is_file()

    def list(self):
        if not self.root.is_dir():
            return []
        return sorted(p.name for p in self.root.iterdir() if p.is_file() and not p.name.endswith(".tmp"))

    def delete(self, names):
        for n in names:
            self.path(n).unlink(missing_ok=True)

    def stamp(self, name):
        try:
            return self.path(name).stat().st_mtime
        except FileNotFoundError:
            return None


class SupabaseStore(BlobStore):
    """Supabase Storage over REST. `key` (the service-role key) is needed to write, list or delete; reads of a public bucket
    need none. The key is only ever sent in request headers and never appears in an error message."""

    def __init__(self, url: str, bucket: str, prefix: str, key: str = "", session: requests.Session | None = None,
                 timeout: float = 120, backoff: float = 1.0):
        if not url:
            raise StoreError("SNOW_SUPABASE_URL is not set")
        self.base = url.rstrip("/") + "/storage/v1"
        self.bucket, self.prefix, self.key, self.timeout = bucket, prefix.strip("/"), key, timeout
        if session is None:
            session = requests.Session()
            retry = Retry(total=3, backoff_factor=backoff, status_forcelist=(429, 500, 502, 503, 504),
                          allowed_methods=None, respect_retry_after_header=True)
            session.mount("https://", HTTPAdapter(max_retries=retry, pool_maxsize=16))
            session.mount("http://", HTTPAdapter(max_retries=retry, pool_maxsize=16))
        self._s = session
        self._lock = threading.Lock()
        self._etags: dict[str, tuple[str, bytes]] = {}       # object name -> (ETag, bytes) of the small files read so far

    # -- helpers
    def _path(self, name: str) -> str:
        return f"{self.prefix}/{check_name(name)}" if self.prefix else check_name(name)

    def _auth(self) -> dict:
        if not self.key:
            raise StoreError("this operation needs SNOW_SUPABASE_KEY (the service-role key)")
        return {"Authorization": f"Bearer {self.key}", "apikey": self.key}

    @staticmethod
    def _fail(what: str, r: requests.Response) -> StoreError:
        return StoreError(f"supabase storage {what} failed: HTTP {r.status_code} {r.text[:200]}")

    def public_url(self, name):
        return f"{self.base}/object/public/{self.bucket}/{quote(self._path(name))}"

    # -- operations
    def put(self, name, data, content_type="application/octet-stream", cache=None):
        headers = {**self._auth(), "Content-Type": content_type, "x-upsert": "true"}
        if cache:
            headers["Cache-Control"] = cache
        r = self._s.post(f"{self.base}/object/{self.bucket}/{quote(self._path(name))}", data=data, headers=headers,
                         timeout=self.timeout)
        if r.status_code >= 300:
            raise self._fail(f"upload of {name}", r)

    def get(self, name):
        from .egress import METER
        headers = {}
        seen = self._etags.get(name)
        if seen:                                             # a file read before: ask only whether it changed (a 304 has no body)
            headers["If-None-Match"] = seen[0]
        if self.key:                                         # a writer reads through the API; the web tier through the public URL
            r = self._s.get(f"{self.base}/object/authenticated/{self.bucket}/{quote(self._path(name))}",
                            headers={**self._auth(), **headers}, timeout=self.timeout)
        else:
            r = self._s.get(self.public_url(name), headers=headers, timeout=self.timeout)
        if r.status_code == 304 and seen:
            return seen[1]
        if r.status_code in (400, 404):                      # Supabase answers a missing object with 400 or 404
            return None
        if r.status_code >= 300:
            raise self._fail(f"download of {name}", r)
        METER.add("storage", len(r.content))
        etag = r.headers.get("ETag")
        if etag and len(r.content) <= 1_000_000:             # remember small files (the pointers); the big immutable ones are cached on disk
            self._etags[name] = (etag, r.content)
        return r.content

    def exists(self, name):
        r = self._s.head(self.public_url(name), timeout=self.timeout)
        if r.status_code == 200:
            return True
        if r.status_code in (400, 404):
            return False
        raise self._fail(f"lookup of {name}", r)

    def list(self):
        out, offset = [], 0
        while True:
            r = self._s.post(f"{self.base}/object/list/{self.bucket}", headers=self._auth(), timeout=self.timeout,
                             json={"prefix": self.prefix, "limit": 1000, "offset": offset,
                                   "sortBy": {"column": "name", "order": "asc"}})
            if r.status_code >= 300:
                raise self._fail("list", r)
            page = [o["name"] for o in r.json() if o.get("id")]          # folders come back without an id
            out += page
            if len(page) < 1000:
                return sorted(out)
            offset += 1000

    def delete(self, names):
        names = list(names)
        for i in range(0, len(names), 100):
            r = self._s.delete(f"{self.base}/object/{self.bucket}", headers=self._auth(), timeout=self.timeout,
                               json={"prefixes": [self._path(n) for n in names[i:i + 100]]})
            if r.status_code >= 300:
                raise self._fail("delete", r)


IMMUTABLE = re.compile(r"^(?:(?:hrrr|gfs)_\d{8}T\d{2}_f\d{3}_[0-9a-f]{6}\.png|gefs_\d+\.npz|clim500\.npz)$")


class CachedStore(BlobStore):
    """A remote store with a folder on local disk (the Fly volume) in front of it, for the web tier. Objects whose name embeds
    their content (radar frames, pattern cycles, the climatology) are downloaded once and then served from the folder, however
    many visitors ask and however often the machine restarts. The small pointer files (manifest.json, latest.json) change in place
    and always go to the remote. Writes, lists and deletes pass straight through (the web tier does none).
    `file_path(name)` makes the file available locally and returns its path, so the app can serve it without sending the browser to
    the bucket (and so without the bucket's egress being charged for every visitor)."""

    def __init__(self, remote: BlobStore, root: str | Path, max_mb: float = 300):
        self.remote = remote
        self.root = Path(root)
        self.max_bytes = int(max_mb * 1_000_000)
        self._lock = threading.Lock()

    def _local(self, name: str) -> Path:
        return self.root / check_name(name)

    def file_path(self, name: str) -> Path | None:
        """The local file for an immutable object, fetched from the remote the first time; None if there is no such object."""
        if not IMMUTABLE.match(name):
            return None
        p = self._local(name)
        if p.is_file():
            return p
        from .egress import METER
        with self._lock:
            if p.is_file():
                return p
            METER.check()                                  # a spent read budget stops new downloads, never serving what is held
            data = self.remote.get(name)
            if data is None:
                return None
            LocalStore(self.root).put(name, data)
            self._trim(keep=p)
        return p

    def _trim(self, keep: Path) -> None:
        """Delete the oldest files until the folder fits the cap again (never the one just written)."""
        files = sorted((f for f in self.root.iterdir() if f.is_file() and f != keep and not f.name.endswith(".tmp")),
                       key=lambda f: f.stat().st_mtime)
        total = sum(f.stat().st_size for f in files) + keep.stat().st_size
        for f in files:
            if total <= self.max_bytes:
                break
            total -= f.stat().st_size
            f.unlink(missing_ok=True)

    def get(self, name):
        if IMMUTABLE.match(name):
            p = self.file_path(name)
            return None if p is None else p.read_bytes()
        return self.remote.get(name)

    def put(self, name, data, content_type="application/octet-stream", cache=None):
        self.remote.put(name, data, content_type, cache)

    def exists(self, name):
        return self._local(name).is_file() or self.remote.exists(name)

    def list(self):
        return self.remote.list()

    def delete(self, names):
        self.remote.delete(names)

    def public_url(self, name):
        return None                                        # browsers come to this app for objects, not to the bucket

    def stamp(self, name):
        return self.remote.stamp(name)


def open_store(settings, namespace: str) -> BlobStore:
    """The store the settings ask for, for one namespace ("radar" or "pattern")."""
    if settings.storage == "supabase":
        remote = SupabaseStore(settings.supabase_url, settings.supabase_bucket, namespace, key=settings.supabase_key)
        cache_dir = getattr(settings, "cache_dir", "")
        if cache_dir and not settings.supabase_key:        # the web tier (it holds no key): keep what it downloads on the volume
            return CachedStore(remote, Path(cache_dir) / namespace)
        return remote
    return LocalStore(LOCAL_DIRS[namespace])
