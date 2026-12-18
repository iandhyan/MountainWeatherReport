"""One resort in, one folder of print files out."""
from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path

import numpy as np

from . import bodies, export, features, frame as framemod, heights, legend, mesh as meshmod, preview, raster, texture
from .style import LAYER_NAME, LAYER_ORDER, LAYER_RAISE_MM, LAYER_RGB, PLAIN_RGB


@dataclass
class Options:
    size_mm: float = 152.0
    exaggeration: float = 1.6
    base_mm: float = 6.0
    floor_mm: float = 1.0
    grid: int = 240              # terrain mesh cells per side
    tex_px: int = 2048           # texture width
    cell_mm: float = 0.3         # lattice of the raised colour bodies
    max_labels: int = 60
    margin: float = 0.06
    title: str | None = None
    previews: bool = True
    preview_grid: int = 480


def title_for(resort_id: str) -> str:
    return resort_id.replace("-", " ").title()


@dataclass
class Model:
    resort_id: str
    title: str
    frame: framemod.Frame
    heights: np.ndarray
    dem_zoom: int
    feats: list
    labels: list
    layout: texture.TextureLayout
    layers: dict
    texture: object
    mesh: meshmod.Mesh
    opts: Options


def build_model(resort_id: str, opts: Options | None = None, terrain_dir: Path | None = None, dem_dir: Path | None = None) -> Model:
    """Everything in memory: frame, heights, features, labels, texture and the watertight mesh."""
    opts = opts or Options()
    kw = {"terrain_dir": terrain_dir} if terrain_dir else {}
    rows = features.load_lonlat(resort_id, **kw)
    pts = np.array([p for r in rows for p in r[4]])
    fr = framemod.fit_frame(pts, opts.size_mm, opts.margin)
    h, z = heights.sample_heights(resort_id, fr, opts.grid, dem_dir=dem_dir)
    feats = features.load_features(resort_id, fr, **kw)
    labels = features.place_labels(feats, fr.size_mm, max_labels=opts.max_labels)
    layout = texture.TextureLayout.for_tile(opts.tex_px, fr.size_mm, opts.base_mm)
    layers = raster.render_layers(feats, labels, fr.size_mm, opts.tex_px)
    title = opts.title or title_for(resort_id)
    tex = texture.build_texture(h, fr, layers, layout, title, opts.base_mm)
    m = meshmod.build_mesh(h, fr, layout, opts.exaggeration, opts.base_mm, opts.floor_mm)
    return Model(resort_id, title, fr, h, z, feats, labels, layout, layers, tex, m, opts)


def colour_bodies(model: Model) -> list[tuple[str, np.ndarray, np.ndarray, tuple[int, int, int]]]:
    """The 3MF bodies: the white base, then one raised body per colour that has any cells."""
    o = model.opts
    n = int(round(o.size_mm / o.cell_mm))
    own = raster.owners(raster.render_layers(model.feats, model.labels, o.size_mm, n, ss=3))
    own = np.flipud(own)                                          # row 0 = south, like the mesh
    zs = bodies.surface_sampler(model.mesh.z_grid, o.size_mm)
    bv, bf = meshmod.weld(model.mesh.v, model.mesh.f)
    out = [("base", bv, bf, PLAIN_RGB)]
    for k, name in enumerate(LAYER_ORDER, start=1):
        body = bodies.lattice_body(own == k, o.size_mm, zs, LAYER_RAISE_MM[name])
        if body is not None:
            out.append((LAYER_NAME[name], body[0], body[1], LAYER_RGB[name]))
    return out


def write_all(model: Model, out_dir: Path, with_3mf: bool = True) -> dict:
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    files: list[Path] = []
    header = f"{model.title}, {model.frame.size_mm:g} mm square, scale 1:{model.frame.scale:,}, vertical x{model.opts.exaggeration:g}, units mm"
    files += export.write_obj(out / "model.obj", model.mesh, model.texture, name="tile", header=header)
    bv, bf = meshmod.weld(model.mesh.v, model.mesh.f)
    files.append(export.write_stl(out / "model.stl", bv, bf))
    model.texture.save(out / "texture.png")
    files.append(out / "texture.png")
    stats = {"bodies": None}
    if with_3mf:
        bs = colour_bodies(model)
        files.append(export.write_3mf(out / "model.3mf", bs, title=model.title))
        stats["bodies"] = {n: int(len(f)) for n, _, f, _ in bs}
    files.append(out / "legend.png")
    legend.legend_card(model.title, model.labels, model.frame.scale).save(out / "legend.png")
    (out / "legend.txt").write_text(legend.legend_text(model.title, model.labels, model.frame.scale), encoding="utf-8")
    files.append(out / "legend.txt")
    if model.opts.previews:
        o = model.opts
        preview.render_iso(model.texture, model.layout.top, model.mesh.z_grid, o.size_mm, o.base_mm,
                           grid=o.preview_grid).save(out / "preview_iso.png")
        preview.render_iso(model.texture, model.layout.top, model.mesh.z_grid, o.size_mm, o.base_mm, azimuth=-35,
                           elevation=24, grid=o.preview_grid).save(out / "preview_low.png")
        model.texture.crop((0, 0, model.layout.top, model.layout.top)).resize((1400, 1400)).save(out / "preview_flat.png")
        files += [out / "preview_iso.png", out / "preview_low.png", out / "preview_flat.png"]
    z = model.mesh.v[:, 2]
    summary = {
        "resort": model.resort_id, "title": model.title, "size_mm": model.frame.size_mm, "scale": f"1:{model.frame.scale}",
        "height_mm": round(float(z.max()), 2), "exaggeration": model.opts.exaggeration, "dem_zoom": model.dem_zoom,
        "runs_and_lifts": len(model.feats), "labels": len(model.labels),
        "triangles": int(len(bf)), "watertight": meshmod.is_watertight(bf),
        "volume_cm3": round(meshmod.volume(bv, bf) / 1000.0, 1), **stats,
        "files": [p.name for p in files],
    }
    (out / "summary.json").write_text(json.dumps(summary, indent=1) + "\n", encoding="utf-8")
    return summary
