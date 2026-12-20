"""Reduce an upload to triangles. Never let an uploaded project configure the slicer."""
from __future__ import annotations

import io
import math
import struct
import zipfile

from lxml import etree

MAX_MODEL = 12 * 1024 * 1024
MAX_FACES = 240_000
FACE = struct.Struct("<12fH")
CORE = "{http://schemas.microsoft.com/3dmanufacturing/core/2015/02}"


def require(condition):
    if not condition:
        raise ValueError("Outside the supported single-mesh input format")


def _stl(data):
    if len(data) >= 84 and len(data) == 84 + FACE.size * struct.unpack_from("<I", data, 80)[0]:
        for face in FACE.iter_unpack(memoryview(data)[84:]):
            yield face[3:6], face[6:9], face[9:12]
        return

    lines = (line.strip().split() for line in io.BytesIO(data) if line.strip())
    require(next(lines, [])[:1] == [b"solid"])
    for line in lines:
        if line[0] == b"endsolid":
            require(next(lines, None) is None)
            return
        require(line[:2] == [b"facet", b"normal"] and next(lines, None) == [b"outer", b"loop"])
        triangle = []
        for _ in range(3):
            v = next(lines, [])
            require(len(v) == 4 and v[0] == b"vertex")
            triangle.append(tuple(map(float, v[1:])))
        require(next(lines, None) == [b"endloop"] and next(lines, None) == [b"endfacet"])
        yield triangle
    raise ValueError("Incomplete STL")


def _three_mf(data):
    # Read one bounded core part in memory. No extraction, external parts, embedded
    # toolpaths, project overrides or objects assembled from other files.
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        parts = z.infolist()
        require(len(parts) <= 64 and len(set(z.namelist())) == len(parts))
        require(not any(p.filename.lower().endswith((".gcode", ".gco")) for p in parts))
        models = [p for p in parts if p.filename.lower().endswith(".model")]
        require(len(models) == 1 and models[0].filename.lower() == "3d/3dmodel.model")
        require(models[0].file_size <= 24 * 1024 * 1024)
        xml = z.read(models[0])
    parser = etree.XMLParser(resolve_entities=False, no_network=True, load_dtd=False)
    root = etree.fromstring(xml, parser)
    require(not root.getroottree().docinfo.doctype and root.tag == CORE + "model")
    require(root.get("unit", "millimeter") == "millimeter" and not root.get("requiredextensions"))
    obj, = root.findall(f"{CORE}resources/{CORE}object")
    item, = root.findall(f"{CORE}build/{CORE}item")
    require(obj.get("id") and item.get("objectid") == obj.get("id") and item.get("printable", "1") in ("1", "true"))
    require(obj.get("type", "model") == "model" and obj.find(CORE + "components") is None)
    mesh, = obj.findall(CORE + "mesh")
    t = list(map(float, item.get("transform", "1 0 0 0 1 0 0 0 1 0 0 0").split()))
    require(len(t) == 12 and all(map(math.isfinite, t)))
    vertices = []
    for v in mesh.iterfind(f"{CORE}vertices/{CORE}vertex"):
        require(len(vertices) < MAX_FACES * 3)
        x, y, z = (float(v.attrib[k]) for k in "xyz")
        vertices.append(tuple(x*t[i] + y*t[i+3] + z*t[i+6] + t[i+9] for i in range(3)))
    for f in mesh.iterfind(f"{CORE}triangles/{CORE}triangle"):
        indices = [int(f.attrib[k]) for k in ("v1", "v2", "v3")]
        require(min(indices) >= 0 and max(indices) < len(vertices))
        yield [vertices[i] for i in indices]


def geometry(data: bytes, kind: str, rotate_x: bool, printer="h2d") -> tuple[bytes, list[float]]:
    """Build a clean, millimetre binary STL. Preserve size even for the fit profile."""
    require(0 < len(data) <= MAX_MODEL and kind in ("stl", "3mf"))
    out = bytearray(84)
    low, high = [math.inf] * 3, [-math.inf] * 3
    count = 0
    for count, triangle in enumerate((_stl if kind == "stl" else _three_mf)(data), 1):
        require(count <= MAX_FACES)
        coords = []
        for x, y, z in triangle:
            for i, v in enumerate((x, -z, y) if rotate_x else (x, y, z)):
                require(math.isfinite(v) and abs(v) < 10000)
                low[i], high[i] = min(low[i], v), max(high[i], v)
                coords.append(v)
        out.extend(FACE.pack(0, 0, 0, *coords, 0))
    size = [b-a for a, b in zip(low, high)]
    width = {"h2d": 350, "h3c": 330}[printer]
    require(count >= 4 and all(0.01 < n <= limit for n, limit in zip(size, (width, 320, 325))))
    struct.pack_into("<I", out, 80, count)
    return bytes(out), [round(n, 3) for n in size]
