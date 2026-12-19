---
name: terrain-resort
description: Add a ski resort to the Terrain page (open/closed runs and lifts on a relief map and on the resort's own published trail map). Use when asked to build out, add or refresh a resort's terrain map, its live status feed, its OpenStreetMap geometry, or its published-map labels.
---

# Add a resort to the Terrain page

The Terrain page (`/terrain`) shows which runs and lifts are open, two ways:

- **Relief map**: OpenStreetMap run and lift lines on USGS aerial imagery with snow painted on by elevation (Esri hillshade in the 2D fallback), coloured by the live status.
- **Published map**: the resort's own trail-map PDF, with the NAME of every open run and lift lit up and everything else dimmed.

Both views join the resort's live status list to map features **by name only**. A resort needs six files, and each one belongs to
that resort alone. Resorts can therefore be added side by side, by parallel agents, without touching shared code.

| File | What | Made by |
|---|---|---|
| `app/terrain_data/resorts/<id>.json` | settings: map area, status feed, published PDF | you, by hand |
| `static/data/terrain/<id>.geojson` | run/lift lines from OpenStreetMap | `python scripts/build_terrain_geo.py <id>` |
| `app/terrain_data/<id>_aliases.json` | feed name -> map name, for the names that differ | you, from the unmatched list |
| `app/terrain_data/<id>_labels.json` | where each name is printed on the published map, in IMAGE pixels, plus `map.bearing` | `scripts/build_trail_map.py` + you reading the tiles |
| `app/terrain_feeds/<kind>.py` | only if the feed is a NEW kind (not `mtnpowder` or `powdr`) | you |
| `tests/test_terrain_<id>.py` | only with a new feed module: its adapter test with a fake client | you |

`<id>` is the resort's id in `app/resorts.py` (for example `arapahoe-basin`, `steamboat`, `eldora`). If it is not there, stop and
report: adding a resort to `resorts.py` also adds it to the forecasts, which is the owner's decision.

## Rules (from CLAUDE.md and the owner; do not break them)

- **No Anthropic API key, no API calls to any model.** You read the names off the map tiles yourself, in this session, with the
  Read tool on the tile images. `tests/test_terrain_map.py` fails if `anthropic` or `api_key` appears in `scripts/` or `app/`.
- **Published-map labels use no coordinates.** Labels are image pixels, read off the image. Coordinates appear in exactly one place:
  `build_trail_map.py bearing`, which compares printed names with the OSM lines to find which way the painting faces.
- **Never open, copy or write `data/archive.db`.** For status, use a scratch SQLite file in your scratchpad.
- **No secrets.** A feed token (Mtn Powder's `bearerToken`) is fetched on every poll and never stored, logged, printed in your
  report or committed.
- **Feed discovery is reading, not probing.** Fetch the resort's public pages, the scripts those pages load, and the requests
  those scripts make. Do not guess or enumerate ids, endpoints or parameters. If the page's own scripts don't reveal a feed, stop
  and report what you found.
- **Do not commit, push or deploy.** Do not restart port 8000. Use your own port for any scratch server (8021, 8022, 8023...).
- **When other agents work at the same time, edit only your resort's files** (the table above). Do not edit `app/terrain.py`,
  `app/main.py`, `app/resorts.py`, `static/js/*`, `static/css/*`, `scripts/*`, `CLAUDE.md`, `.gitignore` or existing tests. If
  one of them needs a change, put the exact change in your report and the coordinator will make it.
- Windows machine: Git Bash and PowerShell. `pdftoppm` (poppler) is on PATH via MiKTeX. Windows Python cannot write to `/tmp`:
  use your scratchpad. `python` on PATH has every dependency; run commands from the repo root.

## Step 1: the status feed

Find the endpoint the resort's own "lifts and terrain" status page calls. Fetch that page's HTML, list its `<script src>`, and
search the bundles for `api`, `feed`, `json`, `lift`, `trail`, `status`, `mtnfeed`, `mtnpowder`, `dor`.

Known families (check before assuming one):

- **Alterra** (Winter Park, Steamboat, and others): the lift/trail widget loads `https://v4.mtnfeed.com/resorts/<path>.json`, which
  carries `bearerToken` and `resortIds`. The feed is `https://mtnpowder.com/feed/v3.json?bearer_token=..&resortId[]=..`. Find
  `<path>` in the resort page's HTML or scripts. Settings: `"feed": {"kind": "mtnpowder", "path": "<path>"}`.
- **POWDR** (Copper, and others): `https://api.<resort domain>/api/v1/dor/drupal/trails` and `/lifts`. Settings:
  `"feed": {"kind": "powdr", "api": "https://api.<domain>/api/v1"}`. Confirm the domain from the page's scripts.
- **Anything else**: write `app/terrain_feeds/<kind>.py` with `adapter(feed: dict) -> callable(client) -> list[item]` (contract
  in `app/terrain_feeds/__init__.py`), fetching only with `client.get_json(url, params, "meta", label)`. Add
  `tests/test_terrain_<id>.py`, which builds the adapter with a fake client returning a trimmed real response (copy `FakeFeeds`
  from `tests/test_terrain.py`; trim to a few rows; no tokens). Choose a specific `<kind>` name, such as `vail_terrain`, never a
  generic one.

Each item: `{"kind": "trail"|"lift", "name", "status": "open"|"closed"|"hold"|"scheduled", "difficulty": "green"|"blue"|"black"|"dbl"|"park"|None, "groomed": bool|None}`.
Map the resort's wording with `terrain.status_of` and `terrain.diff_of`; unknown wording counts as closed. Also put the feed's own
status word on each item as `"raw"` (never stored): the data job lists wording it did not recognise in its summary, so a resort's
phrase for "opens later" gets mapped (to `scheduled`, shown yellow) instead of passing as closed. Keep winter alpine
runs and lifts only: drop uphill routes, Nordic trails, hiking, bike trails and summer lifts.

Check the feed and store a snapshot in your scratch database:

```bash
python -c "from app.archive import Archive; from app.fetch import Client; from app import terrain; a = Archive(r'<scratch>/terrain_<id>.db'); print(terrain.update(a, Client(a), '<id>')); d = terrain.load(a, '<id>'); print(len(d['items']), 'items'); import collections; print(collections.Counter((i['kind'], i['status']) for i in d['items']))"
```

A believable result: roughly the resort's published count of runs and lifts, and an open count that matches its website today.

## Step 2: settings file and geometry

Write `app/terrain_data/resorts/<id>.json`:

```json
{
 "_note": "<Resort> (<owner group>). Terrain page setup for this resort; see .claude/skills/terrain-resort/SKILL.md",
 "bbox": [south, west, north, east],
 "osm_area": "way/<id>",
 "tz": "America/Denver",
 "feed": {"kind": "...", "...": "..."},
 "map": {"url": "<PDF url>", "width": 3000, "map_x1": 1.0, "credit": "Trail map (c) <Resort>", "page": "<the resort page that links the PDF>"}
}
```

- `osm_area` is the resort's ski-area boundary in OpenStreetMap (`way/<id>` or `relation/<id>` with `landuse=winter_sports`; search the resort's name on openstreetmap.org). The build drops every line inside another ski area's boundary, so neighbours that sit in the box stay off the map (`terrain.foreign_ids`); it writes nothing if the boundary is not in the box.
- `bbox` must contain every run and lift but stay under 0.3 degrees each way. Start from the resort's lat/lon in `app/resorts.py`,
  about ±0.04, and widen it if lifts are cut off.
- `tz` is the resort's IANA time zone (America/Denver for Colorado, Utah, Wyoming and Montana; America/Los_Angeles for California;
  default America/Denver). Every run of the data job polls the resort at whatever
  hour it lands; its lifts are only taken from the feed while its local clock reads 09:00-16:00 (`terrain.lifts_live`), and the
  resort's "day" in the history follows it. No workflow edit is needed for a new time zone.
- Leave out `"map"` until Step 4. Add it once the PDF is found.

Then run `python scripts/build_terrain_geo.py <id>`. It uses Overpass and retries on 429/5xx; wait and retry if it still fails.
Check the printed counts. Most trails should be named, and every lift should be there. If OSM is clearly missing the resort's
runs, report it; do not draw geometry by hand.

Then run `python scripts/build_terrain_dem.py <id>` for the 3D view's elevation tiles (Terrain Tiles on AWS Open Data, fetched
once; written to `static/data/terrain/dem/<id>/`). Check the printed MB: at most 8 per resort (the script drops z14 when over,
and `tests/test_terrain.py` checks it). A bigger bbox means more tiles, another reason to keep it tight.

## Step 3: aliases

List the feed names that matched nothing on the map:

```bash
python -c "from app.archive import Archive; from app import terrain; a = Archive(r'<scratch>/terrain_<id>.db'); v = terrain.view(a, '<id>'); print(v['counts']); print('\n'.join(v['unmatched'])); print([ (f['id'], f['matched']) for f in v['features'] if f['matched'] == 'fuzzy'])"
```

Write `app/terrain_data/<id>_aliases.json`:

```json
{"_note": "resort-feed name -> OpenStreetMap name. Only clear cases: a renamed trail, or a trail OSM draws as one line.", "Feed Name": "Map Name"}
```

**A run the feed lists in sections** (several rows like `Run - Upper`, `Run - Middle`, each with its own status, where OSM and the printed map have one name) cannot be aliased to that one name: the most open row would light the whole run. Find them with `python scripts/section_audit.py <id>` (it lists every run whose rows land on one map name, the OSM pieces with their elevations, and, for a run OSM draws as one line, junctions to cut at). Write `app/terrain_data/<id>_sections.json` instead: `{"Run - Upper": {"ways": [<OSM way ids>], "labels": [<label ids>]}}` (see `winter-park_sections.json`). Keys are the feed's exact row names. Assign pieces from the elevation order (Upper is higher) and the order along the run; leave `labels` out when the map prints the name once. For a run OSM draws as one line add `"cuts": {"<way id>": {"at": [<vertex index>], "why": "<junction>"}}`, run `python scripts/build_terrain_geo.py --cuts-only <id>`, and name the pieces (way id*10+1 is the way's start, the Upper end). A row for a run the map does not draw gets a `null` alias, so it cannot fuzzy-match a neighbour. Remove those rows' old aliases.

Add an alias only when you are sure the two names are the same run or lift: a spelling difference, a "Lower"/"Upper" split, or a
park drawn on its host run. Leave genuinely absent runs unmatched; the page lists them. Check every fuzzy match too. Aim for at
least 90% of feed names matched, and every lift.

## Step 4: the published map

1. **Find the PDF.** Use the newest winter trail map linked from the resort's own maps page. If the PDF has several pages,
   `render` uses page 1; if the map is not on page 1, report it. Add the `"map"` block to the settings file:
   - `width`: 3000-3600. Use the larger value when the printed names are small.
   - `map_x1`: the fraction of the width that is map. Use less than 1.0 when a legend column sits on the right; check by eye
     after rendering.
2. **Render the image and cut tiles:**
   ```bash
   python scripts/build_trail_map.py render <id>
   python scripts/build_trail_map.py tiles <id>
   python scripts/build_trail_map.py names <id> --db <scratch>/terrain_<id>.db
   ```
   The image goes to `maps_cache/<id>.jpg`, which is git-ignored because it is the resort's copyrighted artwork. Tiles go to
   `maps_cache/tiles/<id>/r<row>c<col>.png`: 1100x800 px, overlapping by 130 px, with a magenta 100 px ruler. `names` prints
   every name to look for.
3. **Read every tile** with the Read tool and write `maps_cache/<id>_tiles.json`:
   ```json
   {"r0c0": [{"t": "Sleepers", "k": "trail", "x": 410, "y": 220, "w": 120, "h": 22, "a": -35}], "r0c1": []}
   ```
   - Fields: `t` = the name as printed; `k` = `trail` or `lift`; `x`,`y` = the centre of the printed name in TILE pixels (use the
     ruler); `w`,`h` = the size along and across the text; `a` = the text angle in degrees (0 = left to right, positive =
     clockwise, between -90 and 90).
   - Lifts are usually white text on red or dark banners, or have a lift icon. Trail names follow the run in the run's colour.
   - Write down every name you can read, including names not in the `names` list.
   - Skip legends, logos, lodges, parking, title blocks and inset maps that are not part of the main panorama.
   - Every tile key must appear, even when its list is empty.
   - When a name is too small to place, crop that region at full size with Pillow into your scratchpad and look again.
4. **Merge, then check:**
   ```bash
   python scripts/build_trail_map.py merge <id>
   python scripts/build_trail_map.py preview <id> --db <scratch>/terrain_<id>.db
   python scripts/build_trail_map.py preview <id> --db <scratch>/terrain_<id>.db --scale 1 --crop x0,y0,x1,y1
   ```
   - `merge` writes `app/terrain_data/<id>_labels.json`.
   - The first `preview` prints the feed names not found on the image.
   - The `--crop` form shows a region at full size. Use it to confirm that boxes sit on their names (within about 15 px).
   - Fix misses in `<id>_tiles.json` and merge again. Goal: at least 90% of feed names found on the image, and at least 95% of
     the names that are open today. Names that exist only on an inset map may stay missing; say so in the report.
5. **Bearing:** run `python scripts/build_trail_map.py bearing <id>`. It writes `map.bearing`, the compass direction at the top of
   the painting, so the relief map opens turned the same way. Sanity check: most Colorado maps are drawn from the base looking
   up the mountain. Run it again after any later `merge`.

## Step 5: verify

- **Tests:** `python -m pytest tests/test_terrain.py tests/test_terrain_map.py -q -k "<id>"`, then the full files.
  `test_resort_settings_are_complete` checks the settings, the geometry and the aliases, and requires a labels file when `"map"`
  is set. Failures that name another resort may come from an agent still mid-way; say so and don't fix them.
- **Optional, on your own port:** start a scratch server and look at `/terrain?resort=<id>&view=topo` and `&view=published`.
  ```bash
  SNOW_DB_URL=' ' SNOW_ARCHIVE='<scratch>/terrain_<id>.db' SNOW_ROLE=web SNOW_STORAGE=local python -m uvicorn app.main:app --port 80xx --log-level warning
  ```
  In PowerShell, set each variable with `$env:NAME = 'value'` first; a single space keeps `SNOW_DB_URL` from falling back to
  `.env`. Stop the server when done.

## Report (your final message)

1. **Feed:** the endpoint(s) (no token), how you found them, and today's counts (trails and lifts, open and total).
2. **Geometry:** OSM counts for trails, named trails and lifts.
3. **Matching:** feed names matched to OSM (x of y), the aliases you added, and what remains unmatched and why.
4. **Published map:** PDF URL, image size, tiles read, labels written, feed names found on the image (x of y; open: x of y),
   what is missing and why, and the bearing.
5. **Files** created, and **changes needed in shared files** (exact diffs), if any.
6. **Problems** to look at: anything uncertain, such as a guessed alias or a status word you weren't sure how to map.
