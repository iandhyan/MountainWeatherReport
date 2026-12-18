"""Every store honours one contract; the Supabase and R2 clients are exercised over real HTTP against local fakes of their APIs."""
import time
from datetime import datetime, timezone

import pytest

from app.blobstore import (EMPTY_SHA256, CachedStore, LocalStore, R2Store, StoreError, SupabaseStore, check_name, open_store,
                           sigv4_headers)
from app.config import Settings
from app.egress import EgressMeter
from tests.fake_r2 import RO, RW, FakeR2
from tests.fake_supabase import KEY, FakeSupabase


@pytest.fixture
def fake():
    f = FakeSupabase()
    yield f
    f.close()


@pytest.fixture
def r2():
    f = FakeR2()
    yield f
    f.close()


def r2_store(f, key=RW, prefix="radar"):
    return R2Store(f.url, f.bucket, prefix, *key, backoff=0.01)


@pytest.fixture(params=["local", "supabase", "r2"])
def store(request, tmp_path, fake, r2):
    if request.param == "local":
        return LocalStore(tmp_path / "blobs")
    if request.param == "r2":
        return r2_store(r2)
    return SupabaseStore(fake.url, fake.bucket, "radar", key=KEY)


# ---------- the shared contract ----------
def test_put_get_exists_list_delete(store):
    assert store.list() == [] and store.get("a.png") is None and not store.exists("a.png")
    store.put("a.png", b"AAA", "image/png")
    store.put("b.png", b"BBB", "image/png")
    assert store.get("a.png") == b"AAA" and store.exists("b.png")
    assert store.list() == ["a.png", "b.png"]
    store.put("a.png", b"A2", "image/png")                         # replacing in place is allowed
    assert store.get("a.png") == b"A2"
    store.delete(["a.png", "never-existed.png"])
    assert store.list() == ["b.png"] and store.get("a.png") is None
    store.delete([])


@pytest.mark.parametrize("bad", ["../x", "a/b.png", "..", "", ".hidden", "a b.png", "x\\y", "a/../b"])
def test_bad_names_are_rejected(store, bad):
    with pytest.raises(StoreError):
        store.put(bad, b"x")
    with pytest.raises(StoreError):
        store.get(bad)


def test_check_name_accepts_the_names_the_app_uses():
    for n in ("hrrr_20261119T12_f000_52365c.png", "gefs_2026111906.npz", "manifest.json", "latest.json", "clim500.npz"):
        assert check_name(n) == n


# ---------- local ----------
def test_local_store_creates_nothing_until_written_and_leaves_no_temp_files(tmp_path):
    root = tmp_path / "deep" / "blobs"
    s = LocalStore(root)
    assert not root.exists() and s.list() == [] and s.get("x.png") is None      # reading never creates the folder
    s.put("x.png", b"1")
    assert [p.name for p in root.iterdir()] == ["x.png"]


def test_local_stamp_changes_when_bytes_are_replaced(tmp_path):
    s = LocalStore(tmp_path)
    assert s.stamp("x.json") is None
    s.put("x.json", b"1")
    first = s.stamp("x.json")
    time.sleep(0.02)
    s.put("x.json", b"2")
    assert s.stamp("x.json") > first and s.local and s.public_url("x.json") is None


# ---------- supabase ----------
def test_supabase_upload_sends_key_content_type_cache_and_upsert(fake):
    s = SupabaseStore(fake.url, fake.bucket, "radar", key=KEY)
    s.put("f.png", b"PNG", "image/png", cache="max-age=31536000")
    method, path, h = [r for r in fake.log if r[0] == "POST"][-1]
    assert path == f"/storage/v1/object/{fake.bucket}/radar/f.png"
    assert h["authorization"] == f"Bearer {KEY}" and h["apikey"] == KEY
    assert h["content-type"] == "image/png" and h["x-upsert"] == "true" and h["cache-control"] == "max-age=31536000"
    assert fake.objects["radar/f.png"]["data"] == b"PNG" and fake.objects["radar/f.png"]["cache"] == "max-age=31536000"


def test_namespaces_do_not_see_each_other(fake):
    radar = SupabaseStore(fake.url, fake.bucket, "radar", key=KEY)
    pattern = SupabaseStore(fake.url, fake.bucket, "pattern", key=KEY)
    radar.put("a.png", b"1")
    pattern.put("gefs_2026111906.npz", b"2")
    assert radar.list() == ["a.png"] and pattern.list() == ["gefs_2026111906.npz"]
    assert fake.paths() == ["pattern/gefs_2026111906.npz", "radar/a.png"]


def test_a_reader_without_the_key_can_get_but_not_write_or_list(fake):
    w = SupabaseStore(fake.url, fake.bucket, "pattern", key=KEY)
    w.put("latest.json", b'{"name": 1}')
    r = SupabaseStore(fake.url, fake.bucket, "pattern")                  # the web tier: no key
    assert r.get("latest.json") == b'{"name": 1}' and r.get("missing.json") is None and r.exists("latest.json")
    gets = [x for x in fake.log if x[0] == "GET"]
    assert gets and all("authorization" not in h and "/object/public/" in p for _, p, h in gets)
    for op in (lambda: r.put("x.json", b"1"), r.list, lambda: r.delete(["latest.json"])):
        with pytest.raises(StoreError, match="SNOW_SUPABASE_KEY"):
            op()
    assert fake.paths() == ["pattern/latest.json"]


def test_public_url_is_what_a_browser_can_fetch(fake):
    s = SupabaseStore(fake.url, fake.bucket, "radar", key=KEY)
    s.put("f.png", b"PNG", "image/png")
    import requests
    url = s.public_url("f.png")
    assert url == f"{fake.url}/storage/v1/object/public/{fake.bucket}/radar/f.png"
    assert requests.get(url).content == b"PNG"


def test_a_wrong_key_fails_loudly_and_never_echoes_the_key(fake):
    s = SupabaseStore(fake.url, fake.bucket, "radar", key="not-the-key-SECRET123")
    with pytest.raises(StoreError) as e:
        s.put("a.png", b"1")
    assert "HTTP 400" in str(e.value) and "SECRET123" not in str(e.value)
    with pytest.raises(StoreError):
        s.list()


def test_list_pages_through_more_than_a_thousand_objects_and_skips_folders(fake):
    with fake.lock:
        for i in range(1005):
            fake.objects[f"radar/f{i:04d}.png"] = {"data": b"x", "type": "", "cache": None}
        fake.objects["radar/sub/deep.png"] = {"data": b"x", "type": "", "cache": None}
    names = SupabaseStore(fake.url, fake.bucket, "radar", key=KEY).list()
    assert len(names) == 1005 and names[0] == "f0000.png" and "sub" not in names


def test_delete_is_batched(fake):
    s = SupabaseStore(fake.url, fake.bucket, "radar", key=KEY)
    with fake.lock:
        for i in range(250):
            fake.objects[f"radar/f{i:03d}.png"] = {"data": b"x", "type": "", "cache": None}
    s.delete([f"f{i:03d}.png" for i in range(250)])
    assert fake.paths() == [] and len([r for r in fake.log if r[0] == "DELETE"]) == 3


def test_a_transient_server_error_is_retried_for_uploads_and_downloads(fake):
    s = SupabaseStore(fake.url, fake.bucket, "radar", key=KEY)
    fake.fail_next = 1
    s.put("a.png", b"1")                                   # first attempt 503, the retry lands
    fake.fail_next = 1
    assert s.get("a.png") == b"1"
    assert len([r for r in fake.log if r[0] == "POST"]) == 2 and fake.objects["radar/a.png"]["data"] == b"1"


def test_a_persistent_server_error_surfaces_instead_of_hanging(fake):
    s = SupabaseStore(fake.url, fake.bucket, "radar", key=KEY, backoff=0.01)
    fake.fail_next = 100
    with pytest.raises(Exception):                         # retries are exhausted: a StoreError or the retry error, never a hang
        s.get("a.png")
    fake.fail_next = 0


def test_supabase_needs_a_url():
    with pytest.raises(StoreError):
        SupabaseStore("", "b", "radar")


# ---------- settings -> store ----------
def test_open_store_follows_the_settings(tmp_path):
    local = open_store(Settings.from_env({}), "pattern")
    assert isinstance(local, LocalStore) and local.root.name == "pattern" and local.root.parent.name == "data"
    assert open_store(Settings.from_env({}), "radar").root.name == "radar_cache"
    s = Settings.from_env({"SNOW_STORAGE": "supabase", "SNOW_SUPABASE_URL": "https://abc.supabase.co/", "SNOW_SUPABASE_KEY": "k"})
    st = open_store(s, "radar")
    assert isinstance(st, SupabaseStore) and st.bucket == "snow-public" and st.prefix == "radar"
    assert st.public_url("f.png") == "https://abc.supabase.co/storage/v1/object/public/snow-public/radar/f.png"


# ---------- R2 (S3 API) ----------
AWS_AK, AWS_SK = "AKIAIOSFODNN7EXAMPLE", "wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY"
AWS_DAY = datetime(2013, 5, 24, tzinfo=timezone.utc)


def test_sigv4_matches_the_published_aws_examples():
    """The worked examples in AWS's SigV4 documentation (S3, header-based auth): a GET of an object with a Range header, and a
    bucket listing with a query string. A signer that differs in any detail of the canonical request fails these."""
    h = sigv4_headers("GET", "https://examplebucket.s3.amazonaws.com/test.txt", AWS_AK, AWS_SK, "us-east-1", EMPTY_SHA256,
                      {"Range": "bytes=0-9"}, AWS_DAY)
    assert h["Authorization"] == ("AWS4-HMAC-SHA256 Credential=AKIAIOSFODNN7EXAMPLE/20130524/us-east-1/s3/aws4_request, "
                                  "SignedHeaders=host;range;x-amz-content-sha256;x-amz-date, "
                                  "Signature=f0e8bdb87c964420e857bd35b5d6ed310bd44f0170aba48dd91039c6036bdb41")
    assert h["x-amz-date"] == "20130524T000000Z" and h["x-amz-content-sha256"] == EMPTY_SHA256
    h = sigv4_headers("GET", "https://examplebucket.s3.amazonaws.com/?max-keys=2&prefix=J", AWS_AK, AWS_SK, "us-east-1",
                      EMPTY_SHA256, None, AWS_DAY)
    assert h["Authorization"].endswith("Signature=34b48302e7b5fa45bde8084f4b7868a86f0a534bc59db6670ed5711ef69dc6f7")


def test_r2_upload_keeps_content_type_and_cache_and_lists_across_pages(r2):
    s = r2_store(r2)
    s.put("f.png", b"PNG", "image/png", cache="max-age=31536000")
    assert r2.objects["radar/f.png"] == {**r2.objects["radar/f.png"], "data": b"PNG", "type": "image/png", "cache": "max-age=31536000"}
    names = [f"f{i}.png" for i in range(5)]
    for n in names:
        s.put(n, b"x", "image/png")
    r2_store(r2, prefix="pattern").put("latest.json", b"{}", "application/json")
    assert s.list() == sorted(names + ["f.png"])                          # 6 keys at 2 a page: three pages, other folder left out
    assert sum(1 for m, p, _ in r2.log if m == "GET" and "list-type=2" in p) >= 3
    assert r2_store(r2, prefix="pattern").list() == ["latest.json"]


def test_r2_read_only_token_reads_but_cannot_write_and_keys_never_leak(r2):
    r2_store(r2).put("a.png", b"A", "image/png")
    ro = r2_store(r2, RO)
    assert ro.get("a.png") == b"A" and ro.exists("a.png") and ro.list() == ["a.png"]
    with pytest.raises(StoreError, match="403") as e:
        ro.put("b.png", b"B")
    with pytest.raises(StoreError):
        ro.delete(["a.png"])
    bad = R2Store(r2.url, r2.bucket, "radar", RW[0], "wrong-secret", backoff=0.01)
    with pytest.raises(StoreError) as e2:
        bad.get("a.png")
    for err in (e, e2):
        assert RW[1] not in str(err.value) and RO[1] not in str(err.value) and "wrong-secret" not in str(err.value)
    assert all(RW[1] not in str(h) and RO[1] not in str(h) for _, _, h in r2.log)     # only signatures cross the wire


def test_r2_pointer_files_are_revalidated_with_their_etag(r2):
    s = r2_store(r2)
    s.put("manifest.json", b'{"v":1}', "application/json")
    assert s.get("manifest.json") == b'{"v":1}'
    assert s.get("manifest.json") == b'{"v":1}'
    gets = [h for m, p, h in r2.log if m == "GET" and p.endswith("/manifest.json")]
    assert "if-none-match" not in gets[0] and gets[1]["if-none-match"] == r2.objects["radar/manifest.json"]["etag"]
    s.put("manifest.json", b'{"v":2}', "application/json")
    assert s.get("manifest.json") == b'{"v":2}'                          # changed in place: the new bytes, not the remembered ones


def test_r2_reads_are_counted_but_never_spend_the_supabase_budget(r2, monkeypatch):
    from app import egress
    meter = EgressMeter()
    meter.configure(None, budget_mb=1)
    monkeypatch.setattr(egress, "METER", meter)
    s = r2_store(r2)
    s.put("big.npz", b"x" * 2_000_000)
    assert len(s.get("big.npz")) == 2_000_000
    snap = meter.snapshot()
    assert snap["since_boot_mb"]["r2"] == 2.0 and snap["month_mb"] == 0 and meter.paused() is None
    meter.add("db", 2_000_000)
    assert meter.paused()                                                 # what Supabase bills still counts


def test_r2_needs_its_settings():
    with pytest.raises(StoreError, match="SNOW_R2_ENDPOINT"):
        R2Store("", "b", "radar", "k", "s")


def test_open_store_for_r2_caches_on_disk_where_pages_are_served(tmp_path):
    env = {"SNOW_STORAGE": "r2", "SNOW_R2_ENDPOINT": "https://acct.r2.cloudflarestorage.com/", "SNOW_R2_ACCESS_KEY_ID": "k",
           "SNOW_R2_SECRET_ACCESS_KEY": "s"}
    ingest = open_store(Settings.from_env({**env, "SNOW_ROLE": "ingest"}), "pattern")
    assert isinstance(ingest, R2Store) and ingest.bucket == "snow-blobs" and ingest.prefix == "pattern"
    assert ingest.endpoint == "https://acct.r2.cloudflarestorage.com"
    web = open_store(Settings.from_env({**env, "SNOW_ROLE": "web", "SNOW_CACHE_DIR": str(tmp_path)}), "radar")
    assert isinstance(web, CachedStore) and isinstance(web.remote, R2Store) and web.root == tmp_path / "radar"
    assert web.public_url("f.png") is None                               # the bucket is private: browsers come to the app
    assert isinstance(open_store(Settings.from_env({**env, "SNOW_ROLE": "all"}), "radar"), CachedStore)


def test_the_web_tier_serves_r2_files_from_its_volume_after_one_download(r2, tmp_path):
    r2_store(r2).put("hrrr_20261119T12_f000_52365c.png", b"PNG", "image/png")
    web = CachedStore(r2_store(r2, RO), tmp_path)
    for _ in range(3):
        p = web.file_path("hrrr_20261119T12_f000_52365c.png")
        assert p.read_bytes() == b"PNG"
    assert sum(1 for m, p, _ in r2.log if m == "GET" and p.endswith(".png")) == 1


def test_storage_settings_validation():
    with pytest.raises(ValueError):
        Settings.from_env({"SNOW_STORAGE": "s3"})
    with pytest.raises(ValueError, match="SNOW_R2_ENDPOINT, SNOW_R2_ACCESS_KEY_ID, SNOW_R2_SECRET_ACCESS_KEY"):
        Settings.from_env({"SNOW_STORAGE": "r2"})
    with pytest.raises(ValueError, match="SNOW_R2_SECRET_ACCESS_KEY"):
        Settings.from_env({"SNOW_STORAGE": "r2", "SNOW_R2_ENDPOINT": "https://e", "SNOW_R2_ACCESS_KEY_ID": "k"})
    s = Settings.from_env({"SNOW_STORAGE": "r2", "SNOW_R2_ENDPOINT": "https://e", "SNOW_R2_ACCESS_KEY_ID": "k",
                           "SNOW_R2_SECRET_ACCESS_KEY": "secret-value", "SNOW_R2_BUCKET": "mine"})
    assert s.r2_bucket == "mine" and "secret-value" not in repr(s)
    with pytest.raises(ValueError, match="SNOW_SUPABASE_URL"):
        Settings.from_env({"SNOW_STORAGE": "supabase"})
    s = Settings.from_env({"SNOW_PATTERN_KEEP": "2", "SNOW_SUPABASE_BUCKET": "demo"})
    assert s.pattern_keep == 2 and s.supabase_bucket == "demo" and s.storage == "local"


# ---------- names that do not exist (the web tier takes names from strangers) ----------
def test_a_name_the_bucket_does_not_have_is_asked_for_once_not_on_every_request(r2, tmp_path):
    web = CachedStore(r2_store(r2, RO), tmp_path)
    name = "hrrr_20261119T12_f000_aaaaaa.png"                     # fits the pattern, is not in the bucket
    for _ in range(5):
        assert web.file_path(name) is None
    assert sum(1 for m, p, _ in r2.log if m == "GET" and p.endswith(name)) == 1


def test_a_missing_name_is_asked_for_again_once_it_has_been_stored_or_the_wait_is_over(r2, tmp_path, monkeypatch):
    import time
    web = CachedStore(r2_store(r2, RO), tmp_path)
    name = "hrrr_20261119T12_f000_bbbbbb.png"
    assert web.file_path(name) is None
    r2_store(r2).put(name, b"PNG", "image/png")
    assert web.file_path(name) is None                            # still inside the wait: a stranger cannot make us poll the bucket
    real = time.monotonic
    monkeypatch.setattr("app.blobstore.time.monotonic", lambda: real() + CachedStore.MISS_TTL_S + 1)
    assert web.file_path(name).read_bytes() == b"PNG"


def test_remembered_misses_are_bounded(r2, tmp_path, monkeypatch):
    monkeypatch.setattr(CachedStore, "MISS_MAX", 20)
    web = CachedStore(r2_store(r2, RO), tmp_path)
    for i in range(200):
        web.file_path(f"hrrr_20261119T12_f000_{i:06x}.png")
    assert len(web._miss) <= 20


def test_one_slow_download_does_not_hold_up_a_different_name(tmp_path):
    import threading
    from app.blobstore import LocalStore

    class Slow(LocalStore):
        def __init__(self, root):
            super().__init__(root)
            self.gate, self.inside = threading.Event(), threading.Event()

        def get(self, name):
            if name.endswith("cccccc.png"):
                self.inside.set()
                self.gate.wait(5)                                 # a bucket round trip that takes its time
                return None
            return b"PNG"

    remote = Slow(tmp_path / "remote")
    web = CachedStore(remote, tmp_path / "volume")
    slow_name, other = "hrrr_20261119T12_f000_cccccc.png", "hrrr_20261119T12_f000_dddddd.png"
    t = threading.Thread(target=lambda: web.file_path(slow_name))
    t.start()
    assert remote.inside.wait(5)
    got = {}
    t2 = threading.Thread(target=lambda: got.setdefault("p", web.file_path(other)))
    t2.start()
    t2.join(3)
    assert not t2.is_alive() and got["p"].read_bytes() == b"PNG"  # served while the other name's bucket call is still in flight
    remote.gate.set()
    t.join(5)
