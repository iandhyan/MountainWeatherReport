"""Status-feed adapters for the Terrain page that are not built into app/terrain.py (FEEDS).

One module per feed kind, named after it (`kind` in the resort's settings file `app/terrain_data/resorts/<id>.json`), with

    def adapter(feed: dict) -> Callable[[client], list[dict]]

returning the status items described in app/terrain.py (use `terrain.status_of` and `terrain.diff_of` for the wording). Fetch
only with `client.get_json(url, params, "meta", label)` (the ingest step's own client), never store or log a token, and keep it
defensive: raise on a changed shape so the last good document is kept. Test it with a fake client (see tests/test_terrain.py).
"""
