"""Write the model: OBJ + MTL + texture (full-colour farms), binary STL (one colour), 3MF with one object per colour."""
from __future__ import annotations

import struct
import zipfile
from pathlib import Path

import numpy as np
from PIL import Image

from . import CREDIT
from .mesh import Mesh


def write_obj(path: Path, mesh: Mesh, texture: Image.Image, name: str = "model", header: str = "") -> list[Path]:
    """model.obj + model.mtl + texture.png next to it. Vertex i has texture coordinate i (seams are duplicated vertices)."""
    path = Path(path)
    stem = path.stem
    tex_name = f"{stem}_texture.png"
    mtl_name = f"{stem}.mtl"
    texture.save(path.with_name(tex_name), "PNG", optimize=True)
    path.with_name(mtl_name).write_text(
        f"newmtl {name}\nKa 1 1 1\nKd 1 1 1\nKs 0 0 0\nillum 1\nmap_Kd {tex_name}\n", encoding="utf-8")
    lines = ["# " + CREDIT, f"# {header}" if header else "# units: millimetres", f"mtllib {mtl_name}", f"o {name}", f"usemtl {name}"]
    lines += [f"v {x:.4f} {y:.4f} {z:.4f}" for x, y, z in mesh.v]
    lines += [f"vt {u:.6f} {v:.6f}" for u, v in mesh.uv]
    f = mesh.f + 1
    lines += [f"f {a}/{a} {b}/{b} {c}/{c}" for a, b, c in f]
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return [path, path.with_name(mtl_name), path.with_name(tex_name)]


def write_stl(path: Path, v: np.ndarray, f: np.ndarray, name: str = "ski-print") -> Path:
    path = Path(path)
    p0, p1, p2 = v[f[:, 0]], v[f[:, 1]], v[f[:, 2]]
    nrm = np.cross(p1 - p0, p2 - p0)
    ln = np.linalg.norm(nrm, axis=1)
    nrm = nrm / np.where(ln == 0, 1, ln)[:, None]
    rec = np.zeros(len(f), dtype=[("n", "<f4", 3), ("v", "<f4", (3, 3)), ("a", "<u2")])
    rec["n"], rec["v"] = nrm, np.stack([p0, p1, p2], axis=1)
    with open(path, "wb") as fh:
        fh.write(name.encode("ascii", "replace")[:80].ljust(80, b" "))
        fh.write(struct.pack("<I", len(f)))
        fh.write(rec.tobytes())
    return path


def _hex(rgb) -> str:
    return "#%02X%02X%02X" % tuple(int(c) for c in rgb)


def write_3mf(path: Path, bodies: list[tuple[str, np.ndarray, np.ndarray, tuple[int, int, int]]], title: str = "ski-print") -> Path:
    """One object per colour body (name, vertices, faces, rgb), millimetres, with a base-material colour on each.

    Slicers (Bambu Studio, OrcaSlicer, PrusaSlicer) offer to load several objects as one multi-part object: say yes."""
    mats = "".join(f'<base name="{n}" displaycolor="{_hex(c)}"/>' for n, _, _, c in bodies)
    objs, items = [], []
    for k, (n, v, f, _) in enumerate(bodies):
        oid = k + 2
        vx = "".join(f'<vertex x="{x:.4f}" y="{y:.4f}" z="{z:.4f}"/>' for x, y, z in v)
        tr = "".join(f'<triangle v1="{a}" v2="{b}" v3="{c}"/>' for a, b, c in f)
        objs.append(f'<object id="{oid}" type="model" name="{n}" pid="1" pindex="{k}"><mesh><vertices>{vx}</vertices>'
                    f'<triangles>{tr}</triangles></mesh></object>')
        items.append(f'<item objectid="{oid}"/>')
    model = ('<?xml version="1.0" encoding="UTF-8"?>\n'
             '<model unit="millimeter" xml:lang="en-US" xmlns="http://schemas.microsoft.com/3dmanufacturing/core/2015/02">'
             f'<metadata name="Title">{title}</metadata><metadata name="Copyright">{CREDIT}</metadata>'
             f'<resources><basematerials id="1">{mats}</basematerials>{"".join(objs)}</resources>'
             f'<build>{"".join(items)}</build></model>')
    types = ('<?xml version="1.0" encoding="UTF-8"?>\n<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
             '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
             '<Default Extension="model" ContentType="application/vnd.ms-package.3dmanufacturing-3dmodel+xml"/></Types>')
    rels = ('<?xml version="1.0" encoding="UTF-8"?>\n<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            '<Relationship Target="/3D/3dmodel.model" Id="rel0" Type="http://schemas.microsoft.com/3dmanufacturing/2013/01/3dmodel"/></Relationships>')
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("[Content_Types].xml", types)
        z.writestr("_rels/.rels", rels)
        z.writestr("3D/3dmodel.model", model)
    return Path(path)
