"""printmap: turn a resort's stored relief and OpenStreetMap runs/lifts into a print-ready colour model.

Pure functions over numpy and Pillow. Reads only files that are already in the repository (static/data/terrain),
imports nothing from app/, never touches the network and never calls a model.
"""
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
TERRAIN_DIR = REPO_ROOT / "static" / "data" / "terrain"
DEM_DIR = TERRAIN_DIR / "dem"

CREDIT = "Runs and lifts: (c) OpenStreetMap contributors (ODbL). Relief: USGS 3DEP via Terrain Tiles on AWS."
