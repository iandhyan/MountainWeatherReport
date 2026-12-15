"""Resort registry.

Coordinates and elevations are approximate mid-mountain values. The ensemble grid is
0.25 degrees (~25 km), so a few hundred metres of coordinate error changes nothing;
elevation matters because Open-Meteo lapse-rate-corrects temperature to it.
The first three entries are carried over unchanged from basefile.py.
"""

M_TO_FT = 3.28084

RESORTS = [
    {"id": "winter-park", "name": "Winter Park", "lat": 39.870, "lon": -105.782, "elev_m": 3261},
    {"id": "copper", "name": "Copper Mountain", "lat": 39.485, "lon": -106.160, "elev_m": 3353},
    {"id": "arapahoe-basin", "name": "Arapahoe Basin", "lat": 39.633, "lon": -105.879, "elev_m": 3627},
    {"id": "loveland", "name": "Loveland", "lat": 39.680, "lon": -105.898, "elev_m": 3475},
    {"id": "eldora", "name": "Eldora", "lat": 39.937, "lon": -105.583, "elev_m": 3050},
    {"id": "vail", "name": "Vail", "lat": 39.606, "lon": -106.355, "elev_m": 3140},
    {"id": "breckenridge", "name": "Breckenridge", "lat": 39.480, "lon": -106.067, "elev_m": 3353},
    {"id": "keystone", "name": "Keystone", "lat": 39.605, "lon": -105.943, "elev_m": 3292},
    {"id": "beaver-creek", "name": "Beaver Creek", "lat": 39.604, "lon": -106.516, "elev_m": 2960},
    {"id": "aspen", "name": "Aspen Mountain", "lat": 39.186, "lon": -106.818, "elev_m": 3018},
    {"id": "aspen-highlands", "name": "Aspen Highlands", "lat": 39.170, "lon": -106.862, "elev_m": 3000},
    {"id": "buttermilk", "name": "Buttermilk", "lat": 39.209, "lon": -106.862, "elev_m": 2710},
    {"id": "snowmass", "name": "Snowmass", "lat": 39.213, "lon": -106.938, "elev_m": 3140},
    {"id": "crested-butte", "name": "Crested Butte", "lat": 38.899, "lon": -106.965, "elev_m": 3292},
    {"id": "telluride", "name": "Telluride", "lat": 37.934, "lon": -107.834, "elev_m": 3260},
    {"id": "steamboat", "name": "Steamboat", "lat": 40.457, "lon": -106.805, "elev_m": 2652},
    # Beyond Colorado. Coordinates, mid-mountain elevations and base / summit heights are approximate, from memory.
    {"id": "jackson-hole", "name": "Jackson Hole", "lat": 43.588, "lon": -110.828, "elev_m": 2560, "state": "WY"},
    {"id": "alta", "name": "Alta", "lat": 40.588, "lon": -111.639, "elev_m": 2896, "state": "UT"},
    {"id": "deer-valley", "name": "Deer Valley", "lat": 40.637, "lon": -111.478, "elev_m": 2438, "state": "UT"},
    {"id": "park-city", "name": "Park City", "lat": 40.651, "lon": -111.508, "elev_m": 2570, "state": "UT"},
    {"id": "brighton", "name": "Brighton", "lat": 40.598, "lon": -111.583, "elev_m": 2926, "state": "UT"},
    {"id": "snowbird", "name": "Snowbird", "lat": 40.581, "lon": -111.656, "elev_m": 2865, "state": "UT"},
    {"id": "solitude", "name": "Solitude", "lat": 40.620, "lon": -111.592, "elev_m": 2800, "state": "UT"},
    {"id": "snowbasin", "name": "Snowbasin", "lat": 41.216, "lon": -111.857, "elev_m": 2400, "state": "UT"},
    {"id": "big-sky", "name": "Big Sky", "lat": 45.286, "lon": -111.402, "elev_m": 2835, "state": "MT"},
    # California: Lake Tahoe, the eastern Sierra and the San Bernardino Mountains. Same caveat: coordinates, mid-mountain elevations and heights are approximate, from memory.
    {"id": "palisades-tahoe", "name": "Palisades Tahoe", "lat": 39.197, "lon": -120.236, "elev_m": 2350, "state": "CA"},
    {"id": "northstar", "name": "Northstar", "lat": 39.274, "lon": -120.121, "elev_m": 2290, "state": "CA"},
    {"id": "heavenly", "name": "Heavenly", "lat": 38.935, "lon": -119.940, "elev_m": 2530, "state": "CA"},
    {"id": "kirkwood", "name": "Kirkwood", "lat": 38.685, "lon": -120.065, "elev_m": 2680, "state": "CA"},
    {"id": "mammoth", "name": "Mammoth Mountain", "lat": 37.631, "lon": -119.033, "elev_m": 3000, "state": "CA"},
    {"id": "big-bear", "name": "Big Bear", "lat": 34.236, "lon": -116.875, "elev_m": 2316, "state": "CA"},
]
for _r in RESORTS:
    _r.setdefault("state", "CO")
    _r["region"] = "california" if _r["state"] == "CA" else "rockies"     # which map grid the resort is drawn on (app/geo.py)

# Extra forecast points: NOT resorts. Each sits in a 0.25 degree model cell that no resort occupies,
# so it contributes data the resorts do not. All are evaluated at one mid-mountain elevation so
# the map compares geography, not elevation. Coordinates are approximate.
POINT_ELEV_M = 3300
POINTS = [
    {"id": "pt-granby", "name": "Granby", "lat": 40.09, "lon": -105.94, "elev_m": POINT_ELEV_M},
    {"id": "pt-guanella", "name": "Guanella Pass", "lat": 39.59, "lon": -105.71, "elev_m": POINT_ELEV_M},
    {"id": "pt-leadville", "name": "Leadville", "lat": 39.25, "lon": -106.29, "elev_m": POINT_ELEV_M},
    {"id": "pt-grand-lake", "name": "Grand Lake", "lat": 40.25, "lon": -105.82, "elev_m": POINT_ELEV_M},
]

# Base and summit elevations (feet), approximate and from memory, used for the rain/snow line and the
# base / mid / summit snow totals. "Mid" is elev_m, the elevation the forecast is requested at.
BASE_SUMMIT_FT = {
    "winter-park": (9000, 12060), "copper": (9712, 12313), "arapahoe-basin": (10780, 13050), "loveland": (10800, 13010),
    "eldora": (9200, 10600), "vail": (8120, 11570), "breckenridge": (9600, 12998), "keystone": (9280, 12408), "beaver-creek": (8100, 11440), "park-city": (6900, 10026),
    "aspen": (7945, 11212), "aspen-highlands": (8040, 11675), "buttermilk": (7870, 9900), "snowmass": (8104, 12510), "crested-butte": (9375, 12162), "telluride": (8725, 12570), "steamboat": (6900, 10568),
    "jackson-hole": (6311, 10450), "alta": (8530, 10550), "deer-valley": (6570, 9570), "brighton": (8755, 10500), "snowbird": (7760, 11000), "solitude": (7988, 10488), "snowbasin": (6400, 9350), "big-sky": (7500, 11166),
    "palisades-tahoe": (6200, 9050), "northstar": (6330, 8610), "heavenly": (6540, 10067), "kirkwood": (7800, 9800),
    "mammoth": (8900, 11053), "big-bear": (6900, 8805),
}
for _r in RESORTS:
    _b, _t = BASE_SUMMIT_FT[_r["id"]]
    _r["base_m"], _r["top_m"] = round(_b / M_TO_FT), round(_t / M_TO_FT)

# Model-grid points: one per 0.25 degree forecast cell in the mountain areas that matter, placed at the cell centre so the
# value is that cell's own forecast. ("Raggeds", 39.25 N 107.0 W, and "Holy Cross", 39.5 N 106.5 W, were dropped when Snowmass and Beaver Creek joined the resorts: each sits in that cell, and the resort now gives that cell's forecast.) The map blends the rest.
GRID = [
    ("Hahns Peak", 40.75, -106.75), ("Walden", 40.5, -106.25), ("Cameron Pass", 40.5, -105.75), ("Gore Range north", 40.25, -106.5),
    ("Williams Fork", 40.25, -106.25), ("Estes Park", 40.25, -105.5), ("Yampa valley", 40.0, -106.75), ("Kremmling", 40.0, -106.5),
    ("Byers Peak", 40.0, -106.25), ("Fraser", 40.0, -105.75), ("Eagle", 39.75, -106.75), ("Gore Range south", 39.75, -106.5),
    ("Green Mountain", 39.75, -106.25), ("Georgetown", 39.75, -105.5), ("Basalt", 39.5, -106.75),
    ("Evergreen", 39.5, -105.5), ("Mount Elbert", 39.25, -106.5), ("Fairplay", 39.25, -106.0), ("South Park", 39.25, -105.75),
    ("Sawatch south", 39.0, -106.5), ("Collegiate Peaks", 39.0, -106.25), ("Maroon Bells", 39.0, -106.75),
    ("Gunnison", 38.75, -107.0),
]
for _name, _lat, _lon in GRID:
    POINTS.append({"id": f"pt-g{round(_lat * 100)}{round(-_lon * 100)}", "name": _name, "lat": _lat, "lon": _lon, "elev_m": POINT_ELEV_M})

for _r in POINTS:
    _r["region"] = "rockies"
for _r in RESORTS + POINTS:
    _r["elev_ft"] = round(_r["elev_m"] * M_TO_FT / 10) * 10
for _r in RESORTS:
    _r["base_ft"], _r["top_ft"] = BASE_SUMMIT_FT[_r["id"]]
for _r in RESORTS:
    _r["kind"] = "resort"
for _r in POINTS:
    _r["kind"] = "point"

# States that have at least one resort, in the order the picker lists them (most resorts first, then A-Z).
STATE_NAMES = {"CO": "Colorado", "UT": "Utah", "WY": "Wyoming", "MT": "Montana", "ID": "Idaho", "NM": "New Mexico", "CA": "California"}
STATES = sorted({r["state"] for r in RESORTS}, key=lambda s: (-sum(1 for r in RESORTS if r["state"] == s), s))



def picker_payload() -> dict:
    """What the resort picker needs (GET /api/resorts): the states that have resorts, and each resort's place and elevation."""
    return {"states": [{"id": s, "name": STATE_NAMES.get(s, s)} for s in STATES],
            "resorts": [{k: r[k] for k in ("id", "name", "state", "lat", "lon", "elev_ft")} for r in RESORTS]}


LOCS = RESORTS + POINTS
BY_ID = {r["id"]: r for r in RESORTS}
LOC_BY_ID = {r["id"]: r for r in LOCS}

# Approximate I-70 alignment (lat, lon) used only as a map reference line.
I70 = [
    (39.640, -106.375),  # Vail
    (39.575, -106.100),  # Frisco
    (39.630, -106.070),  # Silverthorne
    (39.680, -105.910),  # Eisenhower Tunnel
    (39.710, -105.700),  # Georgetown
    (39.740, -105.515),  # Idaho Springs
]
