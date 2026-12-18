"""Where the bulky generated files live: radar PNG frames and GEFS pressure-pattern cycles.

    LocalStore     a directory on disk (the default; today's layout: radar_cache/, data/pattern/)
    R2Store        a Cloudflare R2 bucket (S3 API, signed with SigV4 here; plain `requests`, no SDK). R2 charges nothing for
                   egress, so this is the hosted default: the files are big and Supabase's free plan allows 5 GB of egress a month
    SupabaseStore  a Supabase Storage bucket, over its REST API (plain `requests`, no extra SDK). Still works; superseded by R2

A store holds flat object names under one namespace ("radar", "pattern" or "maps": the resorts' trail-map images); in a bucket the namespace is a folder prefix.
The hosted setup splits who may do what:
  * the ingest job holds a write key (R2: an Object Read & Write token; Supabase: the service key): it can put / list / delete;
  * the web tier holds a read-only key (R2: an Object Read token). It downloads each file
    once onto its volume (`CachedStore`) and serves it from there.
    Readers find the newest object through a small pointer file (pattern/latest.json, radar/manifest.json) instead of listing.
Stale objects are deleted by the writer. Object names embed their content identity (model, run, grid), so a name's bytes
never change and can be cached forever.
"""
from __future__ import annotations

import hashlib
import hmac
import os
import re
import tempfile
import threading
import time
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import quote, urlsplit

import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

ROOT = Path(__file__).resolve().parent.parent
LOCAL_DIRS = {"radar": ROOT / "radar_cache", "pattern": ROOT / "data" / "pattern", "maps": ROOT / "maps_cache"}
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


def _retrying_session(backoff: float = 1.0) -> requests.Session:
    session = requests.Session()
    retry = Retry(total=3, backoff_factor=backoff, status_forcelist=(429, 500, 502, 503, 504),
                  allowed_methods=None, respect_retry_after_header=True)
    session.mount("https://", HTTPAdapter(max_retries=retry, pool_maxsize=16))
    session.mount("http://", HTTPAdapter(max_retries=retry, pool_maxsize=16))
    return session


class SupabaseStore(BlobStore):
    """Supabase Storage over REST. `key` (the service-role key) is needed to write, list or delete. The bucket app/db_schema.py makes
    is private, so reads need it too; the key-less public-URL read below only works on a bucket someone made public.
    The key is only ever sent in request headers and never appears in an error message."""

    def __init__(self, url: str, bucket: str, prefix: str, key: str = "", session: requests.Session | None = None,
                 timeout: float = 120, backoff: float = 1.0):
        if not url:
            raise StoreError("SNOW_SUPABASE_URL is not set")
        self.base = url.rstrip("/") + "/storage/v1"
        self.bucket, self.prefix, self.key, self.timeout = bucket, prefix.strip("/"), key, timeout
        self._s = session or _retrying_session(backoff)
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


# ---------------------------------------------------------------------------- S3 / Cloudflare R2
EMPTY_SHA256 = hashlib.sha256(b"").hexdigest()
_S3_NS = "{http://s3.amazonaws.com/doc/2006-03-01/}"


def _uri(s: str, safe: str = "/") -> str:
    """S3's URI encoding: every byte except A-Z a-z 0-9 - _ . ~ (and `safe`) as %XX."""
    return quote(s, safe=safe + "-_.~")


def canonical_query(params: dict[str, str]) -> str:
    return "&".join(f"{_uri(k, '')}={_uri(v, '')}" for k, v in sorted(params.items()))


def sigv4_headers(method: str, url: str, access_key: str, secret_key: str, region: str, payload_sha256: str,
                  headers: dict[str, str] | None = None, now: datetime | None = None, service: str = "s3") -> dict[str, str]:
    """AWS Signature Version 4 for one request -> the headers to send (the given ones, plus x-amz-date, x-amz-content-sha256 and
    Authorization). Every given header is signed. `url` must already carry its query in canonical order (`canonical_query`)
    and an encoded path, exactly as it is sent. https://docs.aws.amazon.com/AmazonS3/latest/API/sig-v4-header-based-auth.html"""
    now = now or datetime.now(timezone.utc)
    amz_date, day = now.strftime("%Y%m%dT%H%M%SZ"), now.strftime("%Y%m%d")
    parts = urlsplit(url)
    out = {**(headers or {}), "x-amz-date": amz_date, "x-amz-content-sha256": payload_sha256}
    signed = {"host": parts.netloc, **{k.lower(): " ".join(str(v).split()) for k, v in out.items()}}
    names = sorted(signed)
    canonical = "\n".join([method.upper(), parts.path or "/", parts.query,
                           "".join(f"{n}:{signed[n]}\n" for n in names), ";".join(names), payload_sha256])
    scope = f"{day}/{region}/{service}/aws4_request"
    to_sign = "\n".join(["AWS4-HMAC-SHA256", amz_date, scope, hashlib.sha256(canonical.encode()).hexdigest()])
    key = ("AWS4" + secret_key).encode()
    for part in (day, region, service, "aws4_request"):
        key = hmac.new(key, part.encode(), hashlib.sha256).digest()
    sig = hmac.new(key, to_sign.encode(), hashlib.sha256).hexdigest()
    out["Authorization"] = f"AWS4-HMAC-SHA256 Credential={access_key}/{scope}, SignedHeaders={';'.join(names)}, Signature={sig}"
    return out


class R2Store(BlobStore):
    """A Cloudflare R2 bucket (any S3-compatible store, path-style URLs) under one folder prefix. The keys are only ever sent as
    a signature and never appear in an error message. The ingest job uses a read-write token, the web tier a read-only one.
    Its downloads are counted by the read meter under "r2" but never against the Supabase egress budget: R2 has no egress fee."""

    def __init__(self, endpoint: str, bucket: str, prefix: str, access_key: str, secret_key: str,
                 session: requests.Session | None = None, timeout: float = 120, backoff: float = 1.0, region: str = "auto"):
        if not (endpoint and bucket and access_key and secret_key):
            raise StoreError("R2 storage needs SNOW_R2_ENDPOINT, SNOW_R2_ACCESS_KEY_ID and SNOW_R2_SECRET_ACCESS_KEY")
        self.endpoint, self.bucket, self.prefix = endpoint.rstrip("/"), bucket, prefix.strip("/")
        self._ak, self._sk, self.region, self.timeout = access_key, secret_key, region, timeout
        self._s = session or _retrying_session(backoff)
        self._etags: dict[str, tuple[str, bytes]] = {}       # object name -> (ETag, bytes) of the small files read so far

    # -- helpers
    def _key(self, name: str) -> str:
        return f"{self.prefix}/{check_name(name)}" if self.prefix else check_name(name)

    def _url(self, key: str = "", query: dict[str, str] | None = None) -> str:
        url = f"{self.endpoint}/{_uri(self.bucket)}" + (f"/{_uri(key)}" if key else "")
        return url + (f"?{canonical_query(query)}" if query else "")

    def _call(self, method: str, url: str, body: bytes = b"", headers: dict[str, str] | None = None,
              unsigned: dict[str, str] | None = None) -> requests.Response:
        digest = hashlib.sha256(body).hexdigest() if body else EMPTY_SHA256
        h = sigv4_headers(method, url, self._ak, self._sk, self.region, digest, headers)
        return self._s.request(method, url, data=body or None, headers={**h, **(unsigned or {})}, timeout=self.timeout)

    @staticmethod
    def _fail(what: str, r: requests.Response) -> StoreError:
        return StoreError(f"r2 {what} failed: HTTP {r.status_code} {r.text[:200]}")

    # -- operations
    def put(self, name, data, content_type="application/octet-stream", cache=None):
        headers = {"Content-Type": content_type}
        if cache:
            headers["Cache-Control"] = cache
        r = self._call("PUT", self._url(self._key(name)), bytes(data), headers)
        if r.status_code >= 300:
            raise self._fail(f"upload of {name}", r)

    def get(self, name):
        from .egress import METER
        seen = self._etags.get(name)
        unsigned = {"If-None-Match": seen[0]} if seen else None      # a file read before: ask only whether it changed
        r = self._call("GET", self._url(self._key(name)), unsigned=unsigned)
        if r.status_code == 304 and seen:
            return seen[1]
        if r.status_code == 404:
            return None
        if r.status_code >= 300:
            raise self._fail(f"download of {name}", r)
        METER.add("r2", len(r.content), billed=False)
        etag = r.headers.get("ETag")
        if etag and len(r.content) <= 1_000_000:             # remember small files (the pointers); the big immutable ones are cached on disk
            self._etags[name] = (etag, r.content)
        return r.content

    def exists(self, name):
        r = self._call("HEAD", self._url(self._key(name)))
        if r.status_code == 200:
            return True
        if r.status_code == 404:
            return False
        raise self._fail(f"lookup of {name}", r)

    def list(self):
        pre = f"{self.prefix}/" if self.prefix else ""
        out, token = [], None
        while True:
            q = {"list-type": "2", "prefix": pre}
            if token:
                q["continuation-token"] = token
            r = self._call("GET", self._url(query=q))
            if r.status_code >= 300:
                raise self._fail("list", r)
            root = ET.fromstring(r.content)
            ns = _S3_NS if root.tag.startswith(_S3_NS) else ""
            for c in root.findall(f"{ns}Contents"):
                rest = (c.findtext(f"{ns}Key") or "")[len(pre):]
                if rest and "/" not in rest:
                    out.append(rest)
            token = root.findtext(f"{ns}NextContinuationToken")
            if (root.findtext(f"{ns}IsTruncated") or "").lower() != "true" or not token:
                return sorted(out)

    def delete(self, names):
        for n in names:
            r = self._call("DELETE", self._url(self._key(n)))
            if r.status_code >= 300 and r.status_code != 404:
                raise self._fail(f"delete of {n}", r)


IMMUTABLE = re.compile(r"^(?:(?:east_)?(?:hrrr|gfs)_\d{8}T\d{2}_f\d{3}_[0-9a-f]{6}\.png|gefs_\d+\.npz|clim500\.npz)$")


class CachedStore(BlobStore):
    """A remote store with a folder on local disk (the Fly volume) in front of it, for the web tier. Objects whose name embeds
    their content (radar frames, pattern cycles, the climatology) are downloaded once and then served from the folder, however
    many visitors ask and however often the machine restarts. The small pointer files (manifest.json, latest.json) change in place
    and always go to the remote. Writes, lists and deletes pass straight through (the web tier does none).
    `file_path(name)` makes the file available locally and returns its path, so the app can serve it without sending the browser to
    the bucket (and so without the bucket's egress being charged for every visitor)."""

    MISS_TTL_S = 60.0           # an object the bucket does not have is not asked for again this soon
    MISS_MAX = 2048             # names remembered as missing (bounded: a stranger can invent any number of valid-looking names)

    def __init__(self, remote: BlobStore, root: str | Path, max_mb: float = 300):
        self.remote = remote
        self.root = Path(root)
        self.max_bytes = int(max_mb * 1_000_000)
        self._lock = threading.Lock()                      # short: bookkeeping and trimming, never a network call
        self._miss: dict[str, float] = {}                  # name -> when the "not there" answer expires
        self._fetching: dict[str, list] = {}               # name -> [lock, users]: one download per name, other names go on in parallel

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
            if self._miss.get(name, 0.0) > time.monotonic():
                return None                                # asked for and absent a moment ago: no second bucket request
            rec = self._fetching.setdefault(name, [threading.Lock(), 0])
            rec[1] += 1
        try:
            # the lock is per name and the bucket call happens under it, not under self._lock: a stream of requests for names that do
            # not exist (any 6 hex digits fit the pattern) used to queue every real download behind one bucket round trip each
            with rec[0]:
                if p.is_file():
                    return p
                METER.check()                              # a spent read budget stops new downloads, never serving what is held
                data = self.remote.get(name)
                if data is None:
                    with self._lock:
                        self._remember_missing(name)
                    return None
                LocalStore(self.root).put(name, data)
                with self._lock:
                    self._trim(keep=p)
            return p
        finally:
            with self._lock:
                rec[1] -= 1
                if rec[1] == 0:
                    self._fetching.pop(name, None)

    def _remember_missing(self, name: str) -> None:        # caller holds self._lock
        now = time.monotonic()
        if len(self._miss) >= self.MISS_MAX:
            self._miss = {k: t for k, t in self._miss.items() if t > now}
            if len(self._miss) >= self.MISS_MAX:
                self._miss.clear()
        self._miss[name] = now + self.MISS_TTL_S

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
        with self._lock:
            self._miss.pop(name, None)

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
    """The store the settings ask for, for one namespace ("radar", "pattern" or "maps")."""
    if settings.storage == "r2":
        remote = R2Store(settings.r2_endpoint, settings.r2_bucket, namespace, settings.r2_access_key_id, settings.r2_secret_access_key)
        if settings.role == "ingest":                      # the data job writes, lists and deletes; it serves nothing
            return remote
        # a process that serves pages: the bucket is private, so every file a browser asks for is downloaded once onto local disk
        # (the Fly volume when SNOW_CACHE_DIR is set) and served from there
        root = Path(getattr(settings, "cache_dir", "") or Path(tempfile.gettempdir()) / "snow-blobs")
        return CachedStore(remote, root / namespace)
    if settings.storage == "supabase":
        remote = SupabaseStore(settings.supabase_url, settings.supabase_bucket, namespace, key=settings.supabase_key)
        cache_dir = getattr(settings, "cache_dir", "")
        if cache_dir and not settings.supabase_key:        # the web tier (it holds no key): keep what it downloads on the volume
            return CachedStore(remote, Path(cache_dir) / namespace)
        return remote
    return LocalStore(LOCAL_DIRS[namespace])
