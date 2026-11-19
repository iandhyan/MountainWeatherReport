"""Both stores honour one contract; the Supabase client is exercised over real HTTP against a local fake of its API."""
import time

import pytest

from app.blobstore import LocalStore, StoreError, SupabaseStore, check_name, open_store
from app.config import Settings
from tests.fake_supabase import KEY, FakeSupabase


@pytest.fixture
def fake():
    f = FakeSupabase()
    yield f
    f.close()


@pytest.fixture(params=["local", "supabase"])
def store(request, tmp_path, fake):
    if request.param == "local":
        return LocalStore(tmp_path / "blobs")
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


def test_storage_settings_validation():
    with pytest.raises(ValueError):
        Settings.from_env({"SNOW_STORAGE": "s3"})
    with pytest.raises(ValueError, match="SNOW_SUPABASE_URL"):
        Settings.from_env({"SNOW_STORAGE": "supabase"})
    s = Settings.from_env({"SNOW_PATTERN_KEEP": "2", "SNOW_SUPABASE_BUCKET": "demo"})
    assert s.pattern_keep == 2 and s.supabase_bucket == "demo" and s.storage == "local"
