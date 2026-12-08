"""Put the rendered trail-map images (maps_cache/<resort>.jpg, from build_trail_map.py) into the private bucket, once.

    SNOW_STORAGE=r2 SNOW_R2_ENDPOINT=... SNOW_R2_BUCKET=... SNOW_R2_ACCESS_KEY_ID=... SNOW_R2_SECRET_ACCESS_KEY=... \\
        python scripts/upload_trail_maps.py            # every resort with a labels file
        python scripts/upload_trail_maps.py copper     # one

Run by hand with a read-write R2 token (the same kind the data job holds in GitHub). It is NOT part of the daily job: the images
change once a season. The website only reads them (through its volume cache; R2 downloads are not billed against Supabase).
The images are the resorts' copyrighted artwork: the page credits them and links the official PDF; to take one down, delete the
object `maps/<resort>.jpg` from the bucket (or set SNOW_TERRAIN_MAPS=0).
"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app import terrain  # noqa: E402
from app.blobstore import LOCAL_DIRS, LocalStore, open_store  # noqa: E402


def upload(settings, rids: list[str]) -> list[str]:
    """Copy each resort's rendered image from the local folder to the `maps` namespace of the configured bucket."""
    if settings.storage == "local":
        raise SystemExit("set SNOW_STORAGE=r2 and the SNOW_R2_* values (a read-write token): this script uploads to the bucket")
    local, remote = LocalStore(LOCAL_DIRS["maps"]), open_store(settings, "maps")
    done = []
    for rid in rids:
        doc = terrain.load_labels(rid)
        if doc is None:
            raise SystemExit(f"{rid}: no labels file (run scripts/build_trail_map.py first)")
        name = doc["map"]["file"]
        data = local.get(name)
        if data is None:
            raise SystemExit(f"{rid}: {LOCAL_DIRS['maps'] / name} is missing (run `build_trail_map.py render {rid}`)")
        remote.put(name, data, "image/jpeg", cache="public, max-age=86400")
        done.append(f"{name} ({len(data) / 1e6:.1f} MB)")
    return done


def main(argv=None) -> int:
    from app.config import settings
    rids = list(argv if argv is not None else sys.argv[1:]) or [r for r in terrain.RESORT_IDS if terrain.load_labels(r)]
    unknown = [r for r in rids if r not in terrain.RESORT_IDS]
    if unknown:
        raise SystemExit(f"unknown resort(s) {', '.join(unknown)}; known: {', '.join(terrain.RESORT_IDS)}")
    for line in upload(settings, rids):
        print("uploaded", line)
    return 0


if __name__ == "__main__":
    sys.exit(main())
