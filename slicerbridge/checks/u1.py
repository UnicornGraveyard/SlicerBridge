#!/usr/bin/env python3
"""
checks/u1.py -- the audit every Snapmaker U1 file passes before it's written, and
the 3MF readers the other checks share (paint decoder, plates, stamps).

    slicerbridge verify "out/My Model/My Model - Snapmaker U1.3mf" --source my-model.3mf

Checks a U1 file for:

  1. WHITE-BLOB BUG — the big one. bl2u1/u1convert.com read the filament palette
     from Metadata/slice_info.config. Bambu projects saved *unsliced* have an
     empty stub there, so the converter finds no filaments and silently pads the
     output with 4 dummy WHITE PLA entries. The file opens fine and prints as a
     white blob with the ColorStacking gone. Every source in this project was
     saved unsliced, so anything converted on the website is suspect.

  2. Printer identity actually retargeted to the U1.
  3. Filament count fits the U1's 4 extruders.
  4. paint_color mesh data still present (ColorStacking survived).

Given the Bambu source, against what the u1 engine should have made
of it: the slots the source actually paints or assigns, compacted to 1..K.

  5. Palette: extruder k carries the color of the k-th used source slot.
  6. Every paint state and every extruder/filament number is <= 4, and the
     part/object extruders are the source's, mapped.
  7. Painted faces in == out.
  8. Paint leaves per extruder in == out after the mapping. Every paint string
     is decoded into its leaves on both sides and counted per state -- the proof
     the colors landed on the right extruders, not just that paint exists.

And on its own, whatever the source:

  9. Every printed vertex, through its build transform, is inside its own plate
     of the U1 bed and under the max height. Snapmaker Orca lays plates out in a
     grid, each 1.2 beds apart, and won't slice a plate whose object hangs over
     the edge ("no object is fully inside the print volume"). A model bigger than
     the bed is converted at full size anyway -- it gets a ⚠ with the scale that
     would fit, for whoever prints it. A prime tower footprint that may overlap
     the model's bounding box is flagged with a ⚠ too, at the size Snapmaker Orca
     prints a tower (tower_footprint): slicing it there shows the rest.
 10. The version stamp (Application, X-BBL-Client-Version) is the U1 template's
     (Bambu Studio 2.2.1, the version the project settings say too) or Snapmaker
     Orca's own, not the Bambu Studio 2.6-2.8 that saved the source -- newer than
     Snapmaker Orca 2.4.0.
 11. Size unchanged: each plate's printed parts measure the same as in the
     source, to 0.01 mm (width and depth swap if it was turned 90 degrees).
 12. A plate taller than TALL_PRINT_MM carries at least the heavier prime tower
     the u1 engine gives tall prints (tall.py's). U1 users lost Gatefang's
     tower (200 mm print) around layer 665 on a much lighter one. Where the heavier
     base can't fit at the file's tower spot (it would touch the model's footprint
     or leave the bed), the same on the file's own ribs is required; where that
     can't fit either, only the slower tower, with a ⚠.

Standard library only: the paint decoder here is written from the format, not
borrowed from Panda2Prusa, so the conversion engine isn't checking itself.
"""
from __future__ import annotations

import json
import math
import re
import zipfile
import xml.etree.ElementTree as ET
from collections import Counter
from pathlib import Path

DATA = Path(__file__).resolve().parent.parent / "data" / "u1"  # bl2u1's U1 templates (GPLv3)
APPLICATION = re.compile(r'<metadata name="Application">([^<]*)</metadata>')
CLIENT_VERSION = re.compile(r'key="X-BBL-Client-Version" value="([^"]*)"')
WHITE = {"#FFFFFF", "#FFFFFFFF"}
TOOLS = 4
PLATE_STRIDE = 1.2        # Bambu's PartPlate layout: plates one bed + a fifth of a bed apart
EPS = 1e-4
# Snapmaker Orca builds the U1's tower from the purge it holds, about square, whatever
# prime_tower_width says (OrcaSlicer 2.4.2 keeps the width). Measured in Snapmaker Orca
# 2.4.1 on the template's tower (prime volume 45, ribs +8 x 8 mm), inside its brim
# (2026-11-24), where 30 x 40 mm had been assumed and SoftMaw's tower ran off the bed:
#   colors  layer  spacing  ribs      printed        tower_footprint()
#   4       0.20   120%     +8 x 8    47.0 x 56.1    50.0 x 60.0   SoftMaw
#   4       0.16   150%     +8 x 8    56.7 x 65.1    57.1 x 69.4   SoftMaw, the tall tower's brim and spacing
#   4       0.12   120%     +8 x 8    56.7 x 70.5    58.2 x 71.0   a 40 mm cube
#   3       0.16   120%     +8 x 8    45.6 x 46.5    47.5 x 48.0   a 40 mm cube
#   3       0.20   120%     +8 x 8    41.6 x 43.5    44.7 x 45.2   a 40 mm cube
#   2       0.16   120%     +8 x 8    38.1 x 37.7    39.9 x 40.4   a 40 mm cube
#   3       0.16   150%     +20 x 12  61.1 x 58.8    61.9 x 62.4   a 120 mm cube, the whole tall tower
# A side is the square root of one change fewer than the colors, each prime_volume at
# the layer height and line spacing, and four colors' runs a third deeper. TOWER_WALLS
# is what its walls add across and deep, beside the ribs. A fit to these, kept on the
# long side: a tower sized short runs off the bed, one sized long only costs room.
TOWER_WALLS = (10.2, 10.7)

# Check 12: a print taller than this needs at least the tower the u1 engine gives
# it (tall.py). Written out here on purpose, not imported from the engine.
TALL_PRINT_MM = 100.0
TALL_TOWER_MIN = (  # (setting, value, True if the value is a ceiling)
    ("prime_tower_brim_width", 10.0, False),
    ("wipe_tower_extra_rib_length", 20.0, False),
    ("wipe_tower_rib_width", 12.0, False),
    ("wipe_tower_extra_spacing", 150.0, False),
    ("wipe_tower_max_purge_speed", 60.0, True),
)
# No room for the longer ribs: the rest, on the file's own ribs.
TALL_TOWER_MIN_STOCK_RIBS = tuple(t for t in TALL_TOWER_MIN
                                  if t[0] not in ("wipe_tower_extra_rib_length", "wipe_tower_rib_width"))

CORE = "{http://schemas.microsoft.com/3dmanufacturing/core/2015/02}"
P_PATH = "{http://schemas.microsoft.com/3dmanufacturing/production/2015/06}path"
VERTEX_OR_OBJECT = re.compile(rb'<object\b[^>]*?\bid="(\d+)"|<vertex x="([^"]+)" y="([^"]+)" z="([^"]+)"')

PAINT = re.compile(rb' paint_color="([0-9A-Fa-f]*)"')
EXTRUDER = re.compile(r'key="extruder" value="(\d+)"')
OBJECT_TRIANGLE_OR_PAINT = re.compile(rb'<object\b[^>]*?\bid="(\d+)"|<triangle\b| paint_color="([0-9A-Fa-f]*)"')
ANY_FILAMENT = re.compile(r'key="(?:extruder|[a-z_]+_filament)" value="(\d+)"')


def _num(v) -> float | None:
    """A config number, "150%" included; None if it isn't one."""
    try:
        return float(str(v).strip().rstrip("%"))
    except (TypeError, ValueError):
        return None


def rib_reach(cfg: dict) -> float:
    """How far a rib wall reaches past the tower's sides at the base: about half the
    extra rib length along each diagonal, plus half the rib width."""
    if cfg.get("enable_prime_tower") != "1" or cfg.get("wipe_tower_wall_type") != "rib":
        return 0.0
    extra = _num(cfg.get("wipe_tower_extra_rib_length")) or 0.0
    width = _num(cfg.get("wipe_tower_rib_width")) or 0.0
    return max(0.0, (extra + width) / (2 * math.sqrt(2)))


def tower_footprint(cfg: dict) -> tuple[float, float]:
    """(width, depth) in mm of the prime tower Snapmaker Orca prints for these settings, inside
    its brim, from the corner wipe_tower_x/y name (TOWER_WALLS). Sized for every filament the
    file lists: the U1's lists all four."""
    colors = len(cfg.get("filament_colour") or []) or 1
    layer = _num(cfg.get("layer_height")) or 0.2
    volume = _num(cfg.get("prime_volume")) or 45.0
    spacing = (_num(cfg.get("wipe_tower_extra_spacing")) or 100.0) / 100
    side = math.sqrt(max(colors - 1, 1) * volume / layer * spacing)
    ribs = 2 * rib_reach(cfg)
    return side + TOWER_WALLS[0] + ribs, side * (4 / 3 if colors >= 4 else 1.0) + TOWER_WALLS[1] + ribs


def tower_box(cfg: dict, at: tuple) -> tuple:
    """(x0, y0, x1, y1) the tower at corner `at` covers, its brim included."""
    w, d = tower_footprint(cfg)
    brim = max(_num(cfg.get("prime_tower_brim_width")) or 0.0, 0.0)
    return at[0] - brim, at[1] - brim, at[0] + w + brim, at[1] + d + brim


def heavy_base_fits(cfg: dict, boxes: list[tuple], rules: tuple = TALL_TOWER_MIN) -> bool:
    """Whether `rules`' wider base, at this file's tower spots, clears every plate's model
    footprint and stays on its bed. The same box check 9 draws. Rules that set the ribs
    want a rib wall; others keep the file's own."""
    pts = [tuple(float(c) for c in p.split("x")) for p in cfg["printable_area"]]
    area = (min(p[0] for p in pts), min(p[1] for p in pts), max(p[0] for p in pts), max(p[1] for p in pts))
    heavy = dict(cfg)
    for key, want, _ceiling in rules:
        heavy[key] = f"{want:g}"
    if any(key == "wipe_tower_rib_width" for key, _w, _c in rules):
        heavy["wipe_tower_wall_type"] = "rib"
    txs, tys = cfg.get("wipe_tower_x") or [], cfg.get("wipe_tower_y") or []
    for idx, (number, a, b) in enumerate(boxes):
        if idx >= len(txs) or idx >= len(tys) or a[0] == float("inf"):
            return False
        bx0, by0, bx1, by1 = plate_area(number - 1, len(boxes), area)
        t = tower_box(heavy, (float(txs[idx]) + bx0 - area[0], float(tys[idx]) + by0 - area[1]))
        if t[0] < bx0 - EPS or t[1] < by0 - EPS or t[2] > bx1 + EPS or t[3] > by1 + EPS:
            return False
        if t[0] < b[0] and t[2] > a[0] and t[1] < b[1] and t[3] > a[1]:
            return False
    return True


def owed_step(cfg: dict, boxes: list[tuple]) -> int | None:
    """Which tower check 12 holds a tall file to: 0 the whole heavier tower, 1 the same on the
    file's own ribs, 2 the slower tower alone; None for a file it doesn't apply to."""
    tallest = max((b[2] - a[2] for _n, a, b in boxes if a[0] != float("inf")), default=0.0)
    if cfg.get("enable_prime_tower") != "1" or tallest <= TALL_PRINT_MM:
        return None
    return next((i for i, rules in enumerate((TALL_TOWER_MIN, TALL_TOWER_MIN_STOCK_RIBS))
                 if heavy_base_fits(cfg, boxes, rules)), 2)


def owed_step_of(f: Path) -> int | None:
    """owed_step() for a written U1 file: what the u1 engine asks before it keeps one."""
    with zipfile.ZipFile(f) as z:
        return owed_step(json.loads(z.read("Metadata/project_settings.config").decode()), plate_boxes(z))


def rgba(c: str) -> str:
    c = c.strip().upper()
    return c + "FF" if len(c) == 7 else c


def palette(z: zipfile.ZipFile) -> list[str]:
    cfg = json.loads(z.read("Metadata/project_settings.config").decode())
    return [c.upper() for c in cfg.get("filament_colour", [])]


def paint_codes(z: zipfile.ZipFile) -> Counter:
    """paint_color string -> number of faces carrying it, over every mesh part."""
    codes: Counter = Counter()
    for name in z.namelist():
        if not name.lower().endswith(".model"):
            continue
        with z.open(name) as f:
            tail = b""
            while True:
                chunk = f.read(8_000_000)
                if not chunk:
                    break
                buf = tail + chunk
                cut = buf.rfind(b"/>")  # only scan whole elements; the rest waits
                if cut < 0:
                    tail = buf
                    continue
                for m in PAINT.finditer(buf, 0, cut):
                    codes[m.group(1)] += 1
                tail = buf[cut:]
            for m in PAINT.finditer(tail):
                codes[m.group(1)] += 1
    return codes


def paint_leaves(code: bytes) -> Counter:
    """Count the leaf states of one TriangleSelector paint string.

    Bits are read from the END of the hex string, LSB first in each nibble --
    which is int(code, 16) read from bit 0 up:

        node := split:2 ( state:2 [ext:4 if state == 3 -> state = ext + 3]
                        | side:2 node * (split + 1) )
    """
    v = int(code, 16)
    nbits = 4 * len(code)
    pos, todo, out = 0, 1, Counter()
    while todo:
        todo -= 1
        if pos + 2 > nbits:
            raise ValueError(f"truncated paint string {code[:40]!r}")
        split = (v >> pos) & 3
        pos += 2
        if split == 0:
            state = (v >> pos) & 3
            pos += 2
            if state == 3:
                state = ((v >> pos) & 15) + 3
                pos += 4
            out[state] += 1
        else:
            pos += 2  # special side
            todo += split + 1
    if nbits - pos >= 4 and v >> pos:
        raise ValueError(f"data after the root node in paint string {code[:40]!r}")
    return out


def histogram(codes: Counter) -> Counter:
    hist: Counter = Counter()
    for code, n in codes.items():
        if code:
            for state, k in paint_leaves(code).items():
                hist[state] += k * n
    return hist


def part_filaments(ms: str) -> list[int]:
    """The filaments model_settings.config's objects and parts print in, 0 (the default) aside.

    A model can be multicolor without paint: a TPU band as its own part on filament 2,
    the rest on 1. Each such part counts, so two of them make it multicolor.
    """
    return sorted({int(n) for n in EXTRUDER.findall(ms) if n != "0"})


def model_settings(z: zipfile.ZipFile) -> str:
    return z.read("Metadata/model_settings.config").decode()


def plate_filaments(z: zipfile.ZipFile) -> dict[int, set[int]]:
    """{plate number: the filaments its own objects print in}.

    A project's filaments aren't each plate's: a painted mask on plate 1 and a plain part on
    plate 2 make a 3-filament project whose second plate prints in one, with no tool change to
    find in its G-code. A plate's filaments are each printed part's own (its object's where
    the part names none) wherever a face is unpainted, every filament painted onto a face, and
    a modifier part's where it names another: inside its volume the model prints in that.
    """
    def own(node, default: int) -> int:
        for m in node.findall("metadata"):
            if m.get("key") == "extruder" and (m.get("value") or "").isdigit() and int(m.get("value")):
                return int(m.get("value"))
        return default

    ms = ET.fromstring(model_settings(z))
    objects = {}
    for o in ms.findall("object"):
        base = own(o, 1)
        objects[o.get("id")] = (base, {p.get("id"): (p.get("subtype", "normal_part"), own(p, base))
                                       for p in o.findall("part")})
    root = ET.fromstring(z.read("3D/3dmodel.model"))
    comps = {}
    for o in root.iter(CORE + "object"):
        cs = [(c.get(P_PATH, "/3D/3dmodel.model").lstrip("/"), c.get("objectid")) for c in o.iter(CORE + "component")]
        if o.find(CORE + "mesh") is not None:
            cs.append(("3D/3dmodel.model", o.get("id")))
        comps[o.get("id")] = cs

    out: dict[int, set[int]] = {}
    want: dict = {}  # (model file, mesh id) -> [(plate number, the filament of its unpainted faces)]
    for count, p in enumerate(ms.findall("plate"), start=1):
        meta = {m.get("key"): m.get("value") for m in p.findall("metadata")}
        number = int(meta.get("plater_id", count))
        out[number] = set()
        for oid in (m.get("value") for inst in p.findall("model_instance")
                    for m in inst.findall("metadata") if m.get("key") == "object_id"):
            base, parts = objects.get(oid, (1, {}))
            for path, mesh_id in comps.get(oid, []):
                subtype, filament = parts.get(mesh_id, ("normal_part", base))
                if subtype == "normal_part":
                    want.setdefault((path, mesh_id), []).append((number, filament))
                elif subtype == "modifier_part" and filament != base:
                    out[number].add(filament)

    for path in sorted({p for p, _ in want}):
        meshes: dict = {}  # mesh id -> [faces, painted faces, {paint strings}]
        with z.open(path) as f:
            cur, tail = None, b""
            while True:
                chunk = f.read(8_000_000)
                buf = tail + chunk
                cut = buf.rfind(b"/>") if chunk else len(buf)  # whole elements only; the rest waits
                if cut < 0:
                    tail = buf
                    continue
                for m in OBJECT_TRIANGLE_OR_PAINT.finditer(buf, 0, cut):
                    if m.group(1) is not None:
                        mesh_id = m.group(1).decode()
                        cur = meshes.setdefault(mesh_id, [0, 0, set()]) if (path, mesh_id) in want else None
                    elif cur is None:
                        continue
                    elif m.group(2) is None:
                        cur[0] += 1
                    else:
                        cur[1] += 1
                        cur[2].add(m.group(2))
                tail = buf[cut:]
                if not chunk:
                    break
        for mesh_id, (faces, painted, codes) in meshes.items():
            states = {0} if faces > painted or not faces else set()
            for code in codes:
                states |= set(paint_leaves(code)) if code else {0}
            for number, filament in want[(path, mesh_id)]:
                out[number] |= {filament if s == 0 else s for s in states}
    return out


def _tf(text: str | None) -> tuple:
    vals = [float(v) for v in (text or "").split()]
    return tuple(vals) if len(vals) == 12 else (1, 0, 0, 0, 1, 0, 0, 0, 1, 0, 0, 0)


def _then(a: tuple, b: tuple) -> tuple:
    """Transform a, then b (3MF row-vector convention: p * A * B)."""
    out = []
    for r in range(4):
        row = a[3 * r: 3 * r + 3]
        for c in range(3):
            v = row[0] * b[c] + row[1] * b[3 + c] + row[2] * b[6 + c]
            out.append(v + (b[9 + c] if r == 3 else 0))
    return tuple(out)


def stamp(z: zipfile.ZipFile) -> tuple[str | None, str | None]:
    """(Application, X-BBL-Client-Version) a 3MF says it was saved by."""
    app = APPLICATION.search(z.read("3D/3dmodel.model")[:20_000].decode(errors="replace"))
    client = CLIENT_VERSION.search(z.read("Metadata/slice_info.config").decode(errors="replace"))
    return (app.group(1) if app else None), (client.group(1) if client else None)


def template_stamps() -> set | None:
    """Stamps of the U1 templates (Snapmaker Orca's own U1 projects)."""
    found = set()
    for name in ("u1_template.3mf", "u1_template_supports.3mf"):
        if (DATA / name).exists():
            with zipfile.ZipFile(DATA / name) as z:
                found.add(stamp(z))
    return found or None


def plate_area(index: int, count: int, area: tuple) -> tuple:
    """Bed rectangle (x0, y0, x1, y1) of plate `index` (0-based) of `count` in global coordinates."""
    x0, y0, x1, y1 = area
    v = count ** 0.5
    cols = round(v) + 1 if v > round(v) else round(v)
    row, col = divmod(index, cols)
    ox, oy = col * (x1 - x0) * PLATE_STRIDE, -row * (y1 - y0) * PLATE_STRIDE
    return x0 + ox, y0 + oy, x1 + ox, y1 + oy


def plate_boxes(z: zipfile.ZipFile) -> list[tuple]:
    """[(plate number, lo xyz, hi xyz)] of every plate's printed parts, as placed."""
    ms = ET.fromstring(model_settings(z))
    subtypes = {o.get("id"): {p.get("id"): p.get("subtype", "normal_part") for p in o.findall("part")}
                for o in ms.findall("object")}
    plates = []
    for p in ms.findall("plate"):
        meta = {m.get("key"): m.get("value") for m in p.findall("metadata")}
        objs = [m.get("value") for inst in p.findall("model_instance")
                for m in inst.findall("metadata") if m.get("key") == "object_id"]
        plates.append((int(meta.get("plater_id", len(plates) + 1)), objs))

    root = ET.fromstring(z.read("3D/3dmodel.model"))
    comps = {}
    for o in root.iter(CORE + "object"):
        cs = [(c.get(P_PATH, "/3D/3dmodel.model").lstrip("/"), c.get("objectid"), _tf(c.get("transform")))
              for c in o.iter(CORE + "component")]
        if o.find(CORE + "mesh") is not None:
            cs.append(("3D/3dmodel.model", o.get("id"), _tf(None)))
        comps[o.get("id")] = cs
    items = {i.get("objectid"): _tf(i.get("transform")) for i in root.iter(CORE + "item")}

    # Which mesh, under which full transform, lands on which plate. Printed parts only.
    want: dict = {}
    for idx, (number, objs) in enumerate(plates):
        for oid in objs:
            for path, mesh_id, ctf in comps.get(oid, []):
                if subtypes.get(oid, {}).get(mesh_id, "normal_part") != "normal_part":
                    continue
                want.setdefault((path, mesh_id), []).append((idx, _then(ctf, items.get(oid, _tf(None)))))

    lo = [[float("inf")] * 3 for _ in plates]
    hi = [[float("-inf")] * 3 for _ in plates]
    for path in sorted({p for p, _ in want}):
        with z.open(path) as f:
            cur, tail = None, b""
            while True:
                chunk = f.read(8_000_000)
                buf = tail + chunk
                cut = buf.rfind(b">") + 1 if chunk else len(buf)
                for m in VERTEX_OR_OBJECT.finditer(buf, 0, cut):
                    if m.group(1) is not None:
                        cur = want.get((path, m.group(1).decode()))
                    elif cur:
                        x, y, zz = float(m.group(2)), float(m.group(3)), float(m.group(4))
                        for idx, t in cur:
                            q = (x * t[0] + y * t[3] + zz * t[6] + t[9],
                                 x * t[1] + y * t[4] + zz * t[7] + t[10],
                                 x * t[2] + y * t[5] + zz * t[8] + t[11])
                            for k in range(3):
                                if q[k] < lo[idx][k]:
                                    lo[idx][k] = q[k]
                                if q[k] > hi[idx][k]:
                                    hi[idx][k] = q[k]
                tail = buf[cut:]
                if not chunk:
                    break
    return [(number, lo[idx], hi[idx]) for idx, (number, _objs) in enumerate(plates)]


def on_plates(z: zipfile.ZipFile, cfg: dict) -> tuple[list[str], list[str], list[str], list[tuple]]:
    """Check 9: (info lines, problems, warnings, plate boxes) about where every plate's print sits."""
    pts = [tuple(float(c) for c in p.split("x")) for p in cfg["printable_area"]]
    area = (min(p[0] for p in pts), min(p[1] for p in pts), max(p[0] for p in pts), max(p[1] for p in pts))
    height = float(cfg["printable_height"])
    boxes = plate_boxes(z)
    bw, bd = area[2] - area[0], area[3] - area[1]

    info, problems, warnings = [], [], []
    tower = cfg.get("enable_prime_tower") == "1"
    txs, tys = cfg.get("wipe_tower_x") or [], cfg.get("wipe_tower_y") or []
    for idx, (number, a, b) in enumerate(boxes):
        bx0, by0, bx1, by1 = plate_area(number - 1, len(boxes), area)
        label = f"plate {number}" if len(boxes) > 1 else "plate"
        if a[0] == float("inf"):
            problems.append(f"{label}: no printed part found to place")
            continue
        info.append(f"{label}: x {a[0] - bx0:.1f}..{b[0] - bx0:.1f} y {a[1] - by0:.1f}..{b[1] - by0:.1f} "
                    f"z {a[2]:.1f}..{b[2]:.1f} on its {bx1 - bx0:g} x {by1 - by0:g} x {height:g} bed")
        sx, sy, sz = (b[k] - a[k] for k in range(3))
        fits = sz <= height + EPS and ((sx <= bw + EPS and sy <= bd + EPS) or (sy <= bw + EPS and sx <= bd + EPS))
        if not fits:
            # Bigger than the bed: converted at full size on purpose -- scaling is
            # the call of whoever prints it. It only has to sit on its own plate.
            best = max(min(bw / sx, bd / sy), min(bw / sy, bd / sx))
            pct = math.floor(min(best, height / sz) * 1000) / 10
            warnings.append(f"{label} is bigger than the U1 bed ({sx:.1f} x {sy:.1f} x {sz:.1f} mm): "
                            f"converted at full size, fits at {pct:g}% or less -- scale it in Snapmaker Orca to print")
            if not (bx0 <= (a[0] + b[0]) / 2 <= bx1 and by0 <= (a[1] + b[1]) / 2 <= by1 and a[2] >= -0.05):
                problems.append(f"{label} isn't on its own U1 plate at all")
            continue
        if (a[0] < bx0 - EPS or a[1] < by0 - EPS or b[0] > bx1 + EPS or b[1] > by1 + EPS
                or b[2] > height + EPS or a[2] < -0.05):
            problems.append(f"{label} hangs off its U1 plate -- Snapmaker Orca won't slice it "
                            f"(x {a[0] - bx0:.1f}..{b[0] - bx0:.1f}, y {a[1] - by0:.1f}..{b[1] - by0:.1f}, "
                            f"z to {b[2]:.1f}; the bed is {bx1 - bx0:g} x {by1 - by0:g} x {height:g})")
        if tower and idx < len(txs) and idx < len(tys):
            t = tower_box(cfg, (float(txs[idx]) + bx0 - area[0], float(tys[idx]) + by0 - area[1]))
            if t[0] < b[0] and t[2] > a[0] and t[1] < b[1] and t[3] > a[1]:
                warnings.append(f"{label}: the prime tower at {float(txs[idx]):.0f},{float(tys[idx]):.0f} may touch "
                                f"the model's footprint -- slice it in Snapmaker Orca and look")
    return info, problems, warnings, boxes


# Check 3b: the kind a source type prints as on the U1, where it isn't its own name
# (Snapmaker's PETG HF is typed PETG, its TPUs TPU). Written out here, not imported from
# the engine. Every other type prints as itself or not at all: the u1 engine refuses a type
# it has no U1 preset for, where SlicerBridge 0.4 and older printed it as PLA.
U1_KIND = {"PETG-HF": "PETG", "TPU-AMS": "TPU"}


def source_facts(src: Path) -> dict:
    """What the u1 engine should have made of this source."""
    with zipfile.ZipFile(src) as z:
        pal = [rgba(c) for c in palette(z)]
        codes = paint_codes(z)
        ms = model_settings(z)
        cfg = json.loads(z.read("Metadata/project_settings.config").decode())
    hist = histogram(codes)
    exts = [int(e) for e in EXTRUDER.findall(ms) if e != "0"]
    used = sorted({s for s in hist if s} | set(exts))
    if not used and codes:
        used = [1]  # painted but unassigned: Bambu prints it on filament 1
    mapping = {old: new for new, old in enumerate(used, start=1)}
    u1 = str(cfg.get("printer_settings_id", "")).startswith("Snapmaker U1") or cfg.get("printer_model") == "Snapmaker U1"
    return {"palette": pal, "codes": codes, "hist": hist, "exts": exts,
            "used": used, "mapping": mapping, "types": list(cfg.get("filament_type") or []), "u1": u1}


def audit(f: Path, src: Path | None) -> tuple[list[str], list[str]]:
    """(info lines, problems) for one U1 file, against its source if given."""
    with zipfile.ZipFile(f) as z:
        cfg = json.loads(z.read("Metadata/project_settings.config").decode())
        pal = palette(z)
        printer = cfg.get("printer_settings_id", "")
        codes = paint_codes(z)
        ms = model_settings(z)
        si = ET.fromstring(z.read("Metadata/slice_info.config").decode())
        si_fils = si.findall(".//filament")
    painted = sum(codes.values())

    problems: list[str] = []
    info = [
        f"printer   : {printer}",
        f"palette   : {pal}",
        f"slice_info: {len(si_fils)} filament entries",
        f"paint_color attrs: {painted:,}",
    ]

    # 1. the white-blob bug
    real = [c for c in pal if c not in WHITE]
    if pal and not real:
        problems.append(
            "WHITE-BLOB: every filament is white. The ColorStacking is GONE. "
            "This is the u1convert.com unsliced-project bug. DO NOT PUBLISH."
        )

    # 2. printer identity
    if "U1" not in printer:
        problems.append(f"printer_settings_id is '{printer}' — not retargeted to the U1")

    # 3. extruder budget
    if len(pal) > TOOLS:
        problems.append(f"{len(pal)} filaments — the U1 only has {TOOLS} extruders")

    # 4. color painting survived, or the colors are the parts' own filaments
    parts = part_filaments(ms)
    if painted == 0 and len(parts) < 2:
        problems.append("no paint_color data, and its parts print in one filament — this model has no colors at all")
    elif painted == 0:
        info.append(f"colors    : by part, no paint (extruders {parts})")

    # Finder can see it: iCloud's Documents sync flags dot-named temp files as hidden,
    # and earlier dot-named temp files carried that flag onto the finished file.
    if getattr(f.stat(), "st_flags", 0) & 0x8000:  # UF_HIDDEN
        problems.append("hidden in Finder (macOS hidden flag) -- chflags nohidden, or re-convert")

    # 9. on the bed, every plate on its own U1 plate
    with zipfile.ZipFile(f) as z:
        bed_info, bed_problems, bed_warnings, boxes = on_plates(z, cfg)
        file_stamp = stamp(z)
    info += bed_info + [f"⚠ {w}" for w in bed_warnings]
    problems += bed_problems

    # 12. a tall print carries the heavier prime tower
    tallest = max((b[2] - a[2] for _n, a, b in boxes if a[0] != float("inf")), default=0.0)
    step = owed_step(cfg, boxes)
    if step is not None:
        owed = (TALL_TOWER_MIN, TALL_TOWER_MIN_STOCK_RIBS, ())[step]
        roomy = step == 0
        owed_keys = {key for key, _w, _c in owed}
        weak = []
        if roomy and cfg.get("wipe_tower_wall_type") != "rib":
            weak.append(f"wipe_tower_wall_type {cfg.get('wipe_tower_wall_type')!r} (want 'rib')")
        for key, want, ceiling in TALL_TOWER_MIN:
            if not (key in owed_keys or ceiling):
                continue  # no room for that part of the wider base: not owed
            got = _num(cfg.get(key))
            if got is None or (got > want if ceiling else got < want):
                weak.append(f"{key} {cfg.get(key)!r} (want {'<=' if ceiling else '>='} {want:g})")
        if weak:
            problems.append(f"{tallest:.0f} mm tall on the light prime tower: {', '.join(weak)} -- "
                            f"convert it again with slicerbridge")
        elif roomy:
            info.append(f"tower     : {tallest:.0f} mm tall, heavier prime tower set")
        elif owed:
            info.append(f"tower     : {tallest:.0f} mm tall, heavier prime tower on its own ribs set "
                        f"(no room for longer ones)")
        else:
            info.append(f"⚠ {tallest:.0f} mm tall, but the heavier tower base has no room at its spot: slower "
                        f"tower only -- slice it in Snapmaker Orca, and give the tower a bigger base if there's room")

    # 10. version stamp Snapmaker Orca will read
    wanted = template_stamps()
    info.append(f"stamp     : Application {file_stamp[0]!r}, client version {file_stamp[1]!r}")
    if wanted is None:
        info.append(f"⚠ no U1 template at {DATA} -- check 10 skipped")
    elif file_stamp not in wanted and not (file_stamp[0] or "").startswith("Snapmaker_Orca-"):
        problems.append(f"version stamp {file_stamp} isn't the U1 template's {sorted(wanted)[0]} -- "
                        f"Snapmaker Orca reads it as the file's version")

    try:
        hist = histogram(codes)
    except ValueError as e:
        problems.append(f"unreadable paint: {e}")
        hist = Counter()

    # 6a. tool numbers, whatever the source
    states = sorted(s for s in hist if s)
    numbers = sorted({int(n) for n in ANY_FILAMENT.findall(ms) if n != "0"})
    if [s for s in states if s > TOOLS] or [n for n in numbers if n > TOOLS]:
        problems.append(f"paint states {states} / extruder numbers {numbers} — the U1 has extruders 1-{TOOLS}")

    if src is None:
        info.append("source    : not given — checks 5-8 skipped")
        return info, problems

    # 11. size unchanged, plate by plate
    with zipfile.ZipFile(src) as z:
        src_boxes = {n: tuple(hi[k] - lo[k] for k in range(3)) for n, lo, hi in plate_boxes(z)}
    for n, lo, hi in boxes:
        got = tuple(hi[k] - lo[k] for k in range(3))
        want = src_boxes.get(n)
        label = f"plate {n}" if len(boxes) > 1 else "plate"
        if want is None:
            problems.append(f"{label} has no counterpart in the source")
        elif not any(all(abs(g - w) <= 0.01 for g, w in zip(got, cand))
                     for cand in (want, (want[1], want[0], want[2]))):
            problems.append(f"{label} is {got[0]:.2f} x {got[1]:.2f} x {got[2]:.2f} mm, the source is "
                            f"{want[0]:.2f} x {want[1]:.2f} x {want[2]:.2f} -- the model was resized")
        else:
            info.append(f"size      : {label} {got[0]:.1f} x {got[1]:.1f} x {got[2]:.1f} mm, as designed")

    sf = source_facts(src)
    mapping, used = sf["mapping"], sf["used"]
    info.append(f"source    : uses slots {used} -> extruders {[mapping[s] for s in used]}")
    shown = ", ".join(f"E{s}:{hist[s]:,}" for s in sorted(hist))
    info.append(f"paint leaves: {shown}")

    if len(used) > TOOLS:
        problems.append(f"the source uses {len(used)} slots {used} — more than the U1's {TOOLS} extruders")
        return info, problems

    # 5. palette: extruder k is the k-th used slot's color
    want = [sf["palette"][s - 1] for s in used]
    if [rgba(c) for c in pal[: len(want)]] != want:
        problems.append(f"palette differs from the source's used slots: want {want}, file has {pal[:len(want)]}")

    # 3b. extruder k prints the k-th used slot's kind of filament: a TPU stays a TPU, an ASA an ASA
    got_types = cfg.get("filament_type") or []
    for n, s in enumerate(used, start=1):
        src_type = sf["types"][s - 1] if s <= len(sf["types"]) else "PLA"
        got = got_types[n - 1] if n <= len(got_types) else None
        if got != (src_type if sf["u1"] else U1_KIND.get(src_type, src_type)):
            problems.append(f"extruder {n} is {got}, its source slot {s} {src_type}")

    # 6b. part/object extruders are the source's, mapped
    out_exts = Counter(int(e) for e in EXTRUDER.findall(ms) if e != "0")
    want_exts = Counter(mapping.get(e, e) for e in sf["exts"])
    if out_exts != want_exts:
        problems.append(f"part/object extruders {dict(out_exts)}, want the source's mapped {dict(want_exts)}")

    # 7. painted faces in == out
    src_painted = sum(sf["codes"].values())
    if painted != src_painted:
        problems.append(f"painted faces {painted:,}, source has {src_painted:,}")

    # 8. paint leaves per extruder in == out after the mapping
    want_hist: Counter = Counter()
    for s, n in sf["hist"].items():
        want_hist[mapping.get(s, s) if s else 0] += n
    if hist != want_hist:
        diff = {s: (want_hist.get(s, 0), hist.get(s, 0)) for s in set(want_hist) | set(hist)
                if want_hist.get(s, 0) != hist.get(s, 0)}
        problems.append(f"paint leaves per extruder don't match the source after mapping "
                        f"(extruder: want, got) {dict(sorted(diff.items()))} — colors are on the wrong extruders")
    return info, problems


