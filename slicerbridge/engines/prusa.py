"""
engines/prusa.py -- a multicolor project (Bambu Studio, OrcaSlicer or a fork) -> PrusaSlicer projects for Prusa's
multi-material printers.

Wraps Panda2Prusa (https://github.com/liutang/Panda2Prusa, MIT), pinned to one
commit, and checks every output before it is kept.

Colors: only the filament slots a model actually PAINTS or ASSIGNS count, never
the palette size. Used slots that fit the printer's tools are compacted to
1..K in slot order -- no color decisions. More used slots than tools is a
refusal: merging two colors is a design decision, not a conversion.

Size: never changed, and never a reason to skip a model. Every model is
converted at the size it was designed, and check 11 proves it. Many are bigger
than the MMU3 and INDX beds: those are centered as they are, with a warning and
the scale that would fit -- scaling it is the call of whoever prints it, in
PrusaSlicer. A plate that fits is turned 90 degrees only if that is what makes
it fit, and on printers with a wipe tower (MMU3, XL) the model goes to one edge
and the tower into the space left; slicing proves it clears.

PrusaSlicer has no plates, so each plate of the Bambu project becomes its own
file. PrusaSlicer builds the printer profiles once (into SlicerBridge's cache)
and load-checks every output.
"""
from __future__ import annotations

import functools
import gc
import json
import math
import os
import posixpath
import re
import shutil
import subprocess
import sys
import tempfile
import zipfile
from array import array
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

import lxml.etree as ET

from .._vendor.panda2prusa import ns
from .._vendor.panda2prusa.convert import describe, used_filaments
from .._vendor.panda2prusa.settings import ENUMS, PATTERNS, RENAMED, Warnings, translate
from .._vendor.panda2prusa.transform import Transform
from .._vendor.panda2prusa.writer import write_prusa_3mf

from .. import tall
from ..carry import ORCA_NAME, marked_changed, print_keys
from ..errors import Refusal
from ..output import land, partial, withdraw
from ..printers import (BAMBU_TYPES, PRUSA_PRINTERS as PRINTERS, SLICERS, STAMP, PrusaPrinter as Printer, cache_dir,
                        label_of, name_suffix, out_name, refused_settings, run_slicer)

PROFILES = cache_dir() / "prusa-profiles"
# PrusaSlicer runs against this private settings folder, never your own, so
# installing printer models for the profiles can't touch your PrusaSlicer setup.
DATADIR = cache_dir() / "prusaslicer"
# Where an installed PrusaSlicer keeps its downloaded vendor bundles.
USER_DATADIR = {"darwin": Path("~/Library/Application Support/PrusaSlicer"),
                "win32": Path(os.environ.get("APPDATA", "~")) / "PrusaSlicer"}.get(
    sys.platform, Path("~/.config/PrusaSlicer")).expanduser()

# Each SlicerBridge filament type (printers.MAIN_TYPES) as PrusaSlicer's presets say it: their
# filament_type, and whether they're filament_abrasive. PrusaSlicer types a fibre-filled filament
# as its base, so PLA-CF is an abrasive PLA. Bambu's TPU for AMS (about 68D) has none: PrusaSlicer's
# flex presets are 95A TPUs, a softer filament.
PRUSA_KINDS = {"PLA": ("PLA", False), "PETG": ("PETG", False), "PCTG": ("PCTG", False), "ABS": ("ABS", False),
               "ASA": ("ASA", False), "PC": ("PC", False), "PA": ("PA", False), "PLA-CF": ("PLA", True),
               "PETG-CF": ("PETG", True), "PA-CF": ("PA", True), "HIPS": ("HIPS", False), "PVA": ("PVA", False),
               "BVOH": ("BVOH", False), "TPU": ("FLEX", False)}

# Print settings carried over from the Bambu project onto the Prusa print profile
# (carry.py): every one Panda2Prusa's translator has a PrusaSlicer setting for, and
# whatever the project marks as changed from its preset, which is reported when it
# can't be translated.
TRANSLATED_APART = {"support_type", "support_style", "ironing_type", "brim_type",
                    "support_bottom_z_distance", "seam_slope_start_height"}


def translatable(key: str) -> bool:
    return key in RENAMED or key in PATTERNS or key in ENUMS or key in TRANSLATED_APART


def translates(key: str, value: str) -> bool:
    """Whether an unmarked setting's value becomes a PrusaSlicer one, or at least says why not.

    A value with nothing to become (Bambu's support_base_pattern "default", a scarf
    start height in mm) is left out, not reported: the designer didn't mark it.
    """
    w = Warnings()
    try:
        return bool(translate({key: value}, "project", w, True)) or not w.lines()
    except ValueError:  # a number translate() can't read, e.g. support_bottom_z_distance "nil"
        return False

# Bambu part subtypes -> PrusaSlicer volume types (the 3MF names on both sides).
VOLUME_TYPES = {
    "normal_part": "ModelPart",
    "modifier_part": "ParameterModifier",
    "negative_part": "NegativeVolume",
    "support_enforcer": "SupportEnforcer",
    "support_blocker": "SupportBlocker",
}
EPS = 1e-4  # mm of tolerance on bed edges -- no looser than PrusaSlicer's own bed check

ROOT_MODEL = "3D/3dmodel.model"
CORE_OBJECT = ns.q(ns.CORE, "object")
CORE_MESH = ns.q(ns.CORE, "mesh")
CORE_VERTICES = ns.q(ns.CORE, "vertices")
CORE_VERTEX = ns.q(ns.CORE, "vertex")
CORE_TRIANGLES = ns.q(ns.CORE, "triangles")
CORE_TRIANGLE = ns.q(ns.CORE, "triangle")
CORE_COMPONENTS = ns.q(ns.CORE, "components")
CORE_COMPONENT = ns.q(ns.CORE, "component")
CORE_ITEM = ns.q(ns.CORE, "item")
P_PATH = ns.q(ns.PRODUCTION, "path")
MMU = ns.q(ns.SLIC3RPE, "mmu_segmentation")


# ---------------------------------------------------------------- paint ----

def paint_leaves(code: str) -> Counter:
    """Count the leaf states of one TriangleSelector paint string.

    Written from the format rather than borrowed from Panda2Prusa, so the
    verification doesn't ask the engine to check its own work. The bits are
    read from the END of the hex string, LSB first in each nibble -- which is
    just int(code, 16) read from bit 0 up:

        node := split:2 ( state:2 [ext:4 if state == 3 -> state = ext + 3]
                        | side:2 node * (split + 1) )
    """
    v = int(code, 16)
    nbits = 4 * len(code)
    pos, todo, out = 0, 1, Counter()
    while todo:
        todo -= 1
        if pos + 2 > nbits:
            raise ValueError(f"truncated paint string {code[:40]}")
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
        raise ValueError(f"data after the root node in paint string {code[:40]}")
    return out


def histogram(codes: Counter) -> Counter:
    """Leaves per paint state over every painted triangle (codes: string -> triangles)."""
    hist: Counter = Counter()
    for code, n in codes.items():
        if code:
            for state, k in paint_leaves(code).items():
                hist[state] += k * n
    return hist


def remap_histogram(hist: Counter, mapping: dict) -> Counter:
    """State 0 is 'the part's own filament' and never moves."""
    out: Counter = Counter()
    for state, n in hist.items():
        out[mapping.get(state, state) if state else 0] += n
    return out


# --------------------------------------------------------------- source ----

def norm_color(c: str) -> str:
    c = c.strip().upper()
    return c[:7] if len(c) == 9 else c


@dataclass
class Plate:
    number: Optional[int]
    items: list = field(default_factory=list)      # panda2prusa BuildItems on this plate
    objects: list = field(default_factory=list)    # root object ids, first-seen order
    triangles: int = 0
    painted: int = 0
    codes: Counter = field(default_factory=Counter)
    special: Counter = field(default_factory=Counter)  # non-ModelPart volume types
    model_parts: int = 0
    lo: list = field(default_factory=lambda: [math.inf] * 3)
    hi: list = field(default_factory=lambda: [-math.inf] * 3)

    @property
    def size(self) -> tuple:
        return tuple(self.hi[i] - self.lo[i] for i in range(3))


@dataclass
class Source:
    slug: str
    display: str
    path: Path
    project: object
    palette: list          # normalized "#RRGGBB" per Bambu slot
    types: list
    used: list             # 1-based slots the model paints or assigns
    plates: list           # [Plate]
    print_settings: dict   # Bambu keys to translate onto the Prusa print profile


def _norm_path(target: str) -> str:
    if target.startswith("/"):
        return target.lstrip("/")
    return posixpath.normpath(posixpath.join("3D", target))


def _objects(project) -> dict:
    out = {}
    for path, tree in [(ROOT_MODEL, project.root_tree), *project.object_trees.items()]:
        for o in tree.getroot().iter(CORE_OBJECT):
            out[(path, o.get("id"))] = o
    return out


def _leaves(objs: dict, key, xf, depth: int = 0):
    """(leaf key, cumulative transform) for every mesh under a root object."""
    o = objs.get(key)
    if o is None or depth > 16:
        return
    if o.find(CORE_MESH) is not None:
        yield key, xf
    comps = o.find(CORE_COMPONENTS)
    if comps is not None:
        for c in comps.findall(CORE_COMPONENT):
            child = (_norm_path(c.get(P_PATH)) if c.get(P_PATH) else key[0], c.get("objectid"))
            yield from _leaves(objs, child, Transform.parse(c.get("transform")).compose(xf), depth + 1)


def _leaf_subtypes(so, keys: list) -> list:
    """Bambu part subtype per mesh leaf: by part id, else by order (as Bambu numbers them)."""
    parts = so.parts if so else []
    by_id = {p.id: p.subtype for p in parts}
    out = []
    for i, (_path, oid) in enumerate(keys):
        if oid in by_id:
            out.append(by_id[oid])
        elif len(parts) == len(keys):
            out.append(parts[i].subtype)
        else:
            out.append("normal_part")
    return out


def load_source(slug: str, display: str, path: Path) -> Source:
    if not path.exists():
        raise Refusal(f"no such file: {path}")
    project = describe(str(path))
    if project.source != "bambu":
        raise Refusal(f"{path.name} is already a PrusaSlicer project, not a Bambu one")

    ps = project.project_settings
    palette = [norm_color(c) for c in project.filament_colors]
    types = list(project.filament_types)
    used = used_filaments(project)

    # Plates. Bambu files place every plate side by side in one coordinate space,
    # so plate 2 sits ~350 mm to the right of plate 1 -- off any Prusa bed.
    numbers = project.plate_ids or [None]
    plates = {n: Plate(n) for n in numbers}
    for bi in project.build_items:
        n = project.plate_of_object.get(bi.objectid) if project.plate_ids else None
        if n not in plates:
            raise Refusal(f"{slug}: build item for object {bi.objectid} is on no plate")
        plates[n].items.append(bi)

    objs = _objects(project)
    for plate in plates.values():
        for bi in plate.items:
            first = bi.objectid not in plate.objects
            if first:
                plate.objects.append(bi.objectid)
            so = project.settings_objects.get(bi.objectid)
            if first and so:
                for p in so.parts:
                    vt = VOLUME_TYPES.get(p.subtype, "ParameterModifier")
                    if vt == "ModelPart":
                        plate.model_parts += 1
                    else:
                        plate.special[vt] += 1
            leaves = list(_leaves(objs, (ROOT_MODEL, bi.objectid), Transform.parse(bi.transform)))
            subtypes = _leaf_subtypes(so, [k for k, _ in leaves])
            for (key, xf), subtype in zip(leaves, subtypes):
                mesh = objs[key].find(CORE_MESH)
                if first:  # one mesh per object, however many instances it has
                    tris = mesh.find(CORE_TRIANGLES)
                    for t in (tris.iterchildren(CORE_TRIANGLE) if tris is not None else ()):
                        plate.triangles += 1
                        code = t.get("paint_color")
                        if code is not None:
                            plate.painted += 1
                            plate.codes[code] += 1
                if subtype != "normal_part":
                    continue  # only printed parts sit on the bed
                m = xf.m
                lo, hi = plate.lo, plate.hi
                verts = mesh.find(CORE_VERTICES)
                for v in (verts.iterchildren(CORE_VERTEX) if verts is not None else ()):
                    x, y, z = float(v.get("x")), float(v.get("y")), float(v.get("z"))
                    p = (x * m[0] + y * m[3] + z * m[6] + m[9],
                         x * m[1] + y * m[4] + z * m[7] + m[10],
                         x * m[2] + y * m[5] + z * m[8] + m[11])
                    for i in range(3):
                        if p[i] < lo[i]:
                            lo[i] = p[i]
                        if p[i] > hi[i]:
                            hi[i] = p[i]

    marked = marked_changed(ps)
    print_settings = {}
    for k in print_keys(ps):
        name = ORCA_NAME.get(k, k)  # Panda2Prusa translates OrcaSlicer's name for it
        if k not in marked and not translatable(name):
            continue
        v = ps.get(k)
        if isinstance(v, list):
            v = v[0] if v else None
        if v is None:
            continue
        v = str(v)
        if k in marked or translates(name, v):
            print_settings[name] = v

    # Bambu Studio's automatic brim is worked out per object (OrcaSlicer's Brim.cpp), and brim_width
    # goes unused. PrusaSlicer has no automatic brim; Panda2Prusa works one out per object, but only for
    # an object whose own settings ask for it. So a project-wide one goes to every object that has no brim
    # type of its own, and its unused width isn't carried: carried, it was a fixed brim on every object
    # (5 mm on Shamus, where OrcaSlicer prints 6.6 mm; on a squat model that gets none, 5 mm all the same).
    if print_settings.get("brim_type") == "auto_brim":
        print_settings.pop("brim_width", None)
        for so in project.settings_objects.values():
            so.settings.setdefault("brim_type", "auto_brim")

    return Source(slug, display, path, project, palette, types, used,
                  [plates[n] for n in numbers], print_settings)


def slot_label(src: Source, slot: int) -> str:
    t = src.types[slot - 1] if slot <= len(src.types) else "?"
    c = src.palette[slot - 1] if slot <= len(src.palette) else "?"
    return f"{slot:>2} {t:5} {c}"


# -------------------------------------------------------------- mapping ----

def parse_map(text: str) -> dict:
    mapping = {}
    for pair in text.replace("->", "=").replace(":", "=").split(","):
        pair = pair.strip()
        if not pair:
            continue
        try:
            old, new = pair.split("=")
            mapping[int(old)] = int(new)
        except ValueError:
            raise Refusal(f"bad --map entry {pair!r}; expected e.g. --map 10=2,11=3")
    return mapping


def decide_mapping(src: Source, printer: Printer, explicit: Optional[dict]) -> dict:
    used = src.used
    if not used:
        raise Refusal(f"{src.slug}: no filament is used -- nothing printable found")

    if explicit is None and len(used) > printer.tools:
        lines = "\n".join(f"       {slot_label(src, s)}" for s in used)
        raise Refusal(
            f"REFUSING {src.slug}: it uses {len(used)} filament slots, the {printer.label} has "
            f"{printer.tools} tools.\n\n"
            f"{lines}\n\n"
            f"   Fitting these onto {printer.tools} tools means painting two colors with one filament.\n"
            f"   That is a design decision -- which colors merge changes the piece -- so it\n"
            f"   is never made here. Decide it, then pass --map old=new for every slot above.\n"
            f"   Note: the pinned Panda2Prusa refuses to map two filaments to one extruder,\n"
            f"   so today the merge has to be done in the designer's slicer (re-paint, save again)."
        )

    if explicit is None:
        return {old: i for i, old in enumerate(used, start=1)}

    missing = [s for s in used if s not in explicit]
    extra = [s for s in explicit if s not in used]
    over = {s: t for s, t in explicit.items() if not 1 <= t <= printer.tools}
    if missing or extra or over:
        bits = []
        if missing:
            bits.append(f"used slots not mapped: {missing}")
        if extra:
            bits.append(f"slots in --map the model doesn't use: {extra}")
        if over:
            bits.append(f"targets outside tools 1..{printer.tools}: {over}")
        raise Refusal(f"REFUSING {src.slug} --map: " + "; ".join(bits))
    return dict(explicit)


def slot_type(src: Source, slot: int) -> Optional[str]:
    """The type a source slot prints as (printers.BAMBU_TYPES), or None for one SlicerBridge doesn't convert."""
    return BAMBU_TYPES.get(src.types[slot - 1] if slot <= len(src.types) else "?")


def no_preset(t: str, printer: Printer) -> str:
    """Why `printer` has no preset for type `t`."""
    if t == "TPU-AMS":
        return ("Bambu's TPU for AMS (TPU-AMS, about 68D), and PrusaSlicer has no preset for it here: its flex "
                "presets are for 95A TPUs, a softer filament")
    if t == "TPU" and not any(PRUSA_KINDS[k][0] == "FLEX" for k in printer.filaments):
        return f"TPU, and PrusaSlicer has no flexible filament preset for the {printer.label} at all"
    return f"{t}, and PrusaSlicer has no Prusament or Generic {t} preset for the {printer.label}"


def typed_tools(src: Source, mapping: dict, printer: Printer) -> tuple[list[str], list[str]]:
    """(the filament type of each of the printer's tools, unused ones PLA; why each filament the printer
    has no preset for can't be printed). A type never prints as another."""
    types = ["PLA"] * printer.tools
    on: dict = {}
    gaps = []
    for old, tool in sorted(mapping.items()):
        t = slot_type(src, old)
        raw = src.types[old - 1] if old <= len(src.types) else "?"
        if t is None:
            gaps.append(f"slot {old} (T{tool}) is {raw}, a type SlicerBridge doesn't convert (printers.BAMBU_TYPES)")
        elif t not in printer.filaments:
            gaps.append(f"slot {old} (T{tool}) is {no_preset(t, printer)}")
        elif on.setdefault(tool, t) != t:
            gaps.append(f"slots of two types ({on[tool]} and {t}) are mapped to T{tool}")
        else:
            types[tool - 1] = t
    return types, gaps


def tool_types(src: Source, mapping: dict, printer: Printer) -> list[str]:
    """typed_tools()'s types, or a refusal naming each filament the printer has no preset for, and why."""
    types, gaps = typed_tools(src, mapping, printer)
    if gaps:
        raise Refusal(f"REFUSING {src.slug} for the {printer.label}: " + "; ".join(gaps)
                      + ". Pick another filament in the designer's slicer, or leave this printer out.")
    return types


def file_types(values: dict, printer: Printer) -> list[Optional[str]]:
    """Each tool's filament type in a written file's config, by its preset (None: not one of the printer's)."""
    by_preset = {v: k for k, v in printer.filaments.items()}
    return [by_preset.get(tool_entry(values, "filament_settings_id", n, printer.tools) or "")
            for n in range(1, printer.tools + 1)]


# ------------------------------------------------------------- profiles ----

@dataclass
class Profile:
    header: str
    items: list          # [(key, value)] in PrusaSlicer's order
    values: dict

    @property
    def tools(self) -> int:
        return len(self.values["nozzle_diameter"].split(","))

    @property
    def bed(self) -> tuple:
        pts = [tuple(float(c) for c in p.split("x")) for p in self.values["bed_shape"].split(",")]
        xs, ys = [p[0] for p in pts], [p[1] for p in pts]
        return min(xs), min(ys), max(xs), max(ys), float(self.values["max_print_height"])

    @property
    def tower_width(self) -> Optional[float]:
        """Wipe tower width if this printer prints one (MMU3, XL; not the INDX)."""
        if self.values.get("wipe_tower") != "1":
            return None
        return float(self.values.get("wipe_tower_width") or 60)


def find_prusaslicer() -> Optional[str]:
    """The PrusaSlicer binary, if installed (SLICERBRIDGE_PRUSASLICER points elsewhere)."""
    s = SLICERS["prusa"]
    return str(s.binary) if s.installed else None


def ensure_datadir() -> Path:
    """Private PrusaSlicer settings folder with the Prusa bundle and our printers installed."""
    vendor = DATADIR / "vendor"
    vendor.mkdir(parents=True, exist_ok=True)
    if not (vendor / "PrusaResearch.ini").exists():
        sources = [USER_DATADIR / "vendor"]
        if find_prusaslicer():
            sources.append(SLICERS["prusa"].profiles)
        for d in sources:
            if (d / "PrusaResearch.ini").exists():
                for name in ("PrusaResearch.ini", "PrusaResearch.idx"):
                    if (d / name).exists():
                        shutil.copy2(d / name, vendor / name)
                break
        else:
            raise Refusal("no PrusaResearch.ini vendor bundle found (install PrusaSlicer)")
    models = "\n".join(f"model:{p.model} = {p.variant}" for p in PRINTERS.values())
    (DATADIR / "PrusaSlicer.ini").write_text(f"[vendor:PrusaResearch]\n{models}\n", encoding="utf-8")
    return DATADIR


# The profiles: one per printer and filament type, PrusaSlicer's own --save of the printer, print
# and that type's filament presets, in <cache>/prusa-profiles/<printer>/<TYPE>.ini. 1 was one per
# printer, PLA's, in <printer>.ini; a change in what's kept or checked bumps it, and they're rebuilt.
FORMAT = 2


def profile_dir(key: str) -> Path:
    return PROFILES / key


def _meta(key: str) -> Optional[dict]:
    try:
        return json.loads((profile_dir(key) / "meta.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def prusaslicer_version() -> Optional[str]:
    """The installed PrusaSlicer's version, or None without one. Profiles another version saved are
    rebuilt, as the orca engine's templates are: PrusaSlicer 2.9.7 added used_filament_compensation,
    which profiles 2.9.6 saved don't have, so a file composed from them left it out."""
    if not find_prusaslicer():
        return None
    s = SLICERS["prusa"]
    try:
        stamp = s.binary.stat().st_mtime_ns
    except OSError:
        stamp = 0
    return _prusaslicer_version(str(s.app), stamp)


@functools.lru_cache(maxsize=4)
def _prusaslicer_version(_app: str, _stamp: int) -> str:
    from .. import templates  # the one way to read a slicer's version, for every engine
    return templates.app_version(SLICERS["prusa"])


def profiles_built(key: str) -> bool:
    """Whether printer `key`'s profiles are built, for every type of its table as it stands, by the
    PrusaSlicer installed (without one, those already built are used)."""
    meta = _meta(key)
    if not meta or meta.get("format") != FORMAT or meta.get("presets") != PRINTERS[key].filaments:
        return False
    version = prusaslicer_version()
    if version is not None and meta.get("prusaslicer") != version:
        return False
    missing = meta.get("missing", {})
    return all((profile_dir(key) / f"{t}.ini").exists() for t in PRINTERS[key].filaments if t not in missing)


def entries(value: str, sep: str) -> list[str]:
    """A PrusaSlicer vector value's entries, as written: numbers apart at ",", strings at ";" outside "..."."""
    if sep == ",":
        return value.split(",")
    out, cur, quoted, i = [], [], False, 0
    while i < len(value):
        c = value[i]
        cur.append(c)
        if quoted and c == "\\" and i + 1 < len(value):
            cur.append(value[i + 1])
            i += 1
        elif c == '"':
            quoted = not quoted
        elif c == ";" and not quoted:
            cur.pop()
            out.append("".join(cur))
            cur = []
        i += 1
    out.append("".join(cur))
    return out


# PrusaSlicer's record of each preset's condition and parent (PresetBundle::full_fff_config): (entries
# before the tools', after them). Before, the print preset's; after, the printer's. It saves one only
# where an entry isn't empty, so a profile without it has them all empty.
CUMULATIVE = {"compatible_printers_condition_cummulative": (1, 0), "compatible_prints_condition_cummulative": (0, 0),
              "inherits_cummulative": (1, 1)}


def per_tool(key: str, value: str, tools: int) -> Optional[tuple[str, list, str, list]]:
    """(separator, the entries before the tools', the entry every tool has, the entries after) of a value a
    profile with one filament preset on every tool holds per tool; None for a value that isn't held per tool."""
    head, tail = CUMULATIVE.get(key, (0, 0))
    for sep in (";", ","):
        e = entries(value, sep)
        if len(e) == head + tools + tail and len(set(e[head:head + tools])) == 1:
            return sep, e[:head], e[head], e[head + tools:]
    return None


def kind_of(prof: Profile) -> tuple[str, Optional[bool], str]:
    """(filament_type, filament_abrasive or None where PrusaSlicer has no such setting, preset) of a
    profile with one filament preset on every tool."""
    def one(k):
        v = prof.values.get(k)
        got = per_tool(k, v, prof.tools) if v is not None else None
        return got[2].strip('"') if got else v
    abrasive = one("filament_abrasive")
    return one("filament_type"), None if abrasive is None else abrasive == "1", one("filament_settings_id")


def build_profile(key: str, ftype: str, ps: str, datadir: Path) -> Path:
    """Printer `key`'s profile for filament type `ftype`, saved by PrusaSlicer and checked: the printer's
    preset, its tools, and the type's preset on every tool, of that kind (PRUSA_KINDS). A refusal says why not."""
    p = PRINTERS[key]
    preset = p.filaments[ftype]
    dest = profile_dir(key) / f"{ftype}.ini"
    dest.unlink(missing_ok=True)
    r = run_slicer([ps, "--datadir", datadir, "--printer-profile", p.preset,
                    "--print-profile", p.print_preset, "--material-profile", preset, "--save", dest], timeout=300)
    if r.returncode or not dest.exists():
        said = (r.stderr.strip() or r.stdout.strip()).splitlines()
        raise Refusal(f"PrusaSlicer won't load {preset!r} for it: {said[-1] if said else f'exit {r.returncode}'}")
    try:
        prof = read_profile(dest, key)
        want_type, want_abrasive = PRUSA_KINDS[ftype]
        got_type, got_abrasive, got_preset = kind_of(prof)
        if got_preset != preset:
            raise Refusal(f"PrusaSlicer saved {got_preset!r} on its tools, not {preset!r}")
        if got_type != want_type:
            raise Refusal(f"{preset!r} is typed {got_type} in this Prusa bundle, not {want_type}")
        if got_abrasive is None and want_abrasive:
            raise Refusal("this PrusaSlicer doesn't mark abrasive filaments (filament_abrasive)")
        if got_abrasive is not None and got_abrasive != want_abrasive:
            raise Refusal(f"{preset!r} is {'' if got_abrasive else 'not '}marked abrasive, and {ftype} "
                          f"{'is' if want_abrasive else 'is not'} a fibre-filled filament")
    except Refusal:
        dest.unlink(missing_ok=True)
        raise
    return dest


def refresh_profile(key: str) -> dict:
    """Build printer `key`'s profile for each filament type of its table; returns {type: why} for those
    that couldn't be, which are refused for it. Only PLA failing fails the printer (a Refusal)."""
    ps = find_prusaslicer()
    if not ps:
        raise Refusal(f"the {key} profiles aren't built yet and PrusaSlicer isn't installed to build them")
    p = PRINTERS[key]
    folder = profile_dir(key)
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "meta.json").unlink(missing_ok=True)
    (PROFILES / f"{key}.ini").unlink(missing_ok=True)  # format 1's, PLA only
    datadir = ensure_datadir()
    missing = {}
    for ftype in p.filaments:
        try:
            build_profile(key, ftype, ps, datadir)
        except Refusal as e:
            if ftype == "PLA":
                raise Refusal(f"PrusaSlicer could not build the {key} profile: {e}")
            missing[ftype] = str(e)
    bundle = datadir / "vendor" / "PrusaResearch.ini"
    ver = re.search(r"^config_version = (\S+)", bundle.read_text(encoding="utf-8", errors="replace"), re.M)
    ver = ver.group(1) if ver else "?"
    (folder / "meta.json").write_text(json.dumps({"format": FORMAT, "bundle": ver, "prusaslicer": prusaslicer_version(),
                                                  "presets": p.filaments, "missing": missing}, indent=1),
                                      encoding="utf-8")
    print(f"  profiles {key:6} <- {p.preset} / {p.print_preset} / {len(p.filaments) - len(missing)} filament "
          f"types  (Prusa bundle {ver})" + "".join(f"\n       !  no {t} for it: {why}" for t, why in missing.items()))
    return missing


def read_profile(path: Path, key: str) -> Profile:
    lines = path.read_text(encoding="utf-8").splitlines()
    header = lines[0].lstrip("#").strip()
    items = []
    for line in lines[1:]:
        if not line.strip():
            continue
        k, sep, v = line.partition(" = ")
        if not sep:
            raise Refusal(f"unreadable line in {path}: {line[:80]}")
        items.append((k, v))
    prof = Profile(header, items, dict(items))
    p = PRINTERS[key]
    if prof.values.get("printer_settings_id") != p.preset or prof.tools != p.tools:
        raise Refusal(f"{path} is not the {p.preset} ({p.tools} tools) profile -- run slicerbridge templates --refresh")
    return prof


def load_profile(key: str, ftype: str = "PLA") -> Profile:
    """Printer `key`'s profile for filament type `ftype`, built first if it isn't; a refusal for a type
    whose profile couldn't be built, saying why."""
    if not profiles_built(key):
        refresh_profile(key)
    why = (_meta(key) or {}).get("missing", {}).get(ftype)
    if why:
        raise Refusal(f"its {ftype} profile couldn't be built: {why}")
    return read_profile(profile_dir(key) / f"{ftype}.ini", key)


def compose(base: Profile, by_type: dict, types: list[str]) -> Profile:
    """The profile with tool n's filament settings from its type's profile (types[n - 1] names it): what
    PrusaSlicer saves with each tool's own filament preset (--material-profile once per tool), entry by
    entry, as its PresetBundle::full_fff_config() puts them together. The printer's and print's settings
    are the same in every type's profile. A filament setting held once, not per tool (filament_vendor),
    is the first tool's, as PrusaSlicer takes it."""
    tools = base.tools
    profiles = [base, *by_type.values()]
    keys = [k for k, _ in base.items]
    keys += sorted({k for prof in profiles for k in prof.values} - set(keys))
    if [k for k, _ in base.items] == sorted(k for k, _ in base.items):
        keys.sort()  # as PrusaSlicer saves them
    items = []
    for k in keys:
        def value(prof):
            v = prof.values.get(k)
            if v is None and k in CUMULATIVE:
                v = ";".join([""] * (sum(CUMULATIVE[k]) + tools))
            return v
        v, vals = value(base), [value(by_type[t]) for t in types]
        if all(x == v for x in vals):
            if v is not None and not (k in CUMULATIVE and not v.replace(";", "")):
                items.append((k, v))
            continue
        have = per_tool(k, v, tools) if v is not None else None
        cols = [per_tool(k, x, tools) if x is not None else None for x in vals]
        if have is None and all(c is None for c in cols) and all(x is not None for x in vals):
            items.append((k, vals[0]))  # held once: the first tool's
            continue
        if have is None or any(c is None or c[0] != have[0] for c in cols):
            raise Refusal(f"the {base.values.get('printer_settings_id')} profiles differ in {k}, held per tool in "
                          f"some and not others -- run slicerbridge templates --refresh")
        heads = [c[1] for c in cols if any(c[1])] or [have[1]]
        tails = [c[3] for c in cols if any(c[3])] or [have[3]]
        joined = have[0].join([*heads[0], *(c[2] for c in cols), *tails[0]])
        if not (k in CUMULATIVE and not joined.replace(";", "")):
            items.append((k, joined))
    return Profile(base.header, items, dict(items))


def composed_profile(key: str, types: list[str]) -> Profile:
    """Printer `key`'s profile with tool n's filament preset that of types[n - 1]."""
    base = load_profile(key)
    return compose(base, {t: base if t == "PLA" else load_profile(key, t) for t in set(types)}, types)


# What makes a tool's filament its type, as check 9 compares it in PrusaSlicer's reading and check 12 in the file.
TOOL_KEYS = ("filament_settings_id", "filament_type", "temperature", "first_layer_temperature")


def tool_entry(values: dict, key: str, tool: int, tools: int) -> Optional[str]:
    """Tool `tool`'s entry (1-based, its quotes off) of a setting held per tool, in a config of `tools` tools."""
    v = values.get(key)
    if v is None:
        return None
    head, tail = CUMULATIVE.get(key, (0, 0))
    for sep in (";", ","):
        e = entries(v, sep)
        if len(e) == head + tools + tail:
            return e[head + tool - 1].strip('"')
    return None


def number(text: str) -> float:
    try:
        return float(text)
    except ValueError:
        return 0.0


def temperature_notes(prof: Profile, types: list[str], used: list[int]) -> list[str]:
    """What the output says about the used tools' filaments together: one nozzle (the MMU3), and one bed.

    PrusaSlicer 2.9.6 slices any of them together (Print::validate has no check on it). Through one
    nozzle it sets each filament's temperature at its change, M104, and goes on without waiting. The bed
    heats for the first filament each layer prints (bed_temperature_extruder 0); its app warns where two
    used filaments' bed temperatures differ by more than 15 C (_BED_TEMPS_DIFFER), and the command line
    doesn't.
    """
    notes = []

    def temps(k):
        return {t: number(tool_entry(prof.values, k, t, prof.tools) or "") for t in used}
    nozzle = temps("temperature")
    if prof.values.get("single_extruder_multi_material") == "1" and len(set(nozzle.values())) > 1:
        notes.append(f"one nozzle for {', '.join(f'T{t} {types[t - 1]} at {c:g} C' for t, c in nozzle.items())}: "
                     f"PrusaSlicer slices them together, without a warning, and at each filament change sets the "
                     f"next one's temperature and goes on without waiting for it")
    bed, first = temps("bed_temperature"), temps("first_layer_bed_temperature")
    apart = max(bed.values()) - min(bed.values()) > 15 or max(first.values()) - min(first.values()) > 15
    if apart and prof.values.get("bed_temperature_extruder", "0") == "0":
        notes.append(f"one bed for {', '.join(f'T{t} {types[t - 1]} at {bed[t]:g} C (first layer {first[t]:g})' for t in used)}: "
                     f"PrusaSlicer heats it for the first filament each layer prints. To pick one, set Print "
                     f"Settings > Multiple Extruders > Bed temperature by extruder")
    return notes


def build_config(prof: Profile, src: Source, mapping: dict, printer: Printer,
                 refused: Optional[dict] = None, tower: Optional[dict] = None) -> tuple[str, list, set]:
    """(Slic3r_PE.config text, notes, the keys carried from the source): the Prusa profile, the
    model's colors, and its print settings, less the `refused` ones ({key: why}), which keep the profile's,
    and the wipe tower settings `tower` (tall.py) last."""
    refused = refused or {}
    values = dict(prof.values)
    notes = []

    for k in ("filament_colour", "extruder_colour"):
        cols = values[k].split(";")
        for old, tool in mapping.items():
            cols[tool - 1] = src.palette[old - 1]
        values[k] = ";".join(cols)

    warnings = Warnings()
    nozzle = src.project.nozzle_diameter
    translated = translate(src.print_settings, "project", warnings, True, nozzle,
                           lambda f: mapping.get(f, f))
    first = src.project.project_settings.get("initial_layer_print_height")
    if first:
        translated["first_layer_height"] = str(first)
    carried = set()
    for k, v in translated.items():
        if k not in values:
            notes.append(f"{k} = {v} is not a {printer.preset} setting, left out")
            continue
        if k in refused:
            notes.append(f"not carried over: {k} = {v}: {refused[k]}, the profile's {values[k]} kept")
            continue
        values[k] = v
        carried.add(k)
    notes += [f"not carried over: {w}" for w in warnings.lines()]
    values.update(tower or {})

    body = "".join(f"; {k} = {values[k]}\n" for k, _ in prof.items if k != "compatible_printers")
    return f"; {prof.header}\n\n{body}", notes, carried


def refused_key(checks: list, carried: set) -> Optional[str]:
    """The carried setting PrusaSlicer refused to load, if that is why check 9 failed (its log, check 9's value)."""
    for c in checks:
        if c.n == "9" and not c.ok:
            log = c.value if isinstance(c.value, str) else c.detail
            return next((k for k in refused_settings(log) if k in carried), None)
    return None


# ------------------------------------------------------------ placement ----

ROT90 = Transform((0.0, 1.0, 0.0, -1.0, 0.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0))


@dataclass
class Placement:
    rotated: bool
    spare: tuple   # mm left over in x, y (negative: it overhangs)
    size: tuple
    fits: bool = True
    max_scale: float = 1.0  # largest scale that would fit, when it doesn't -- for the warning only


RECORD_VERSION = 1


def record(plate: Plate, mapping: dict, placement: Placement) -> bytes:
    """The zip comment of a Prusa file: the SlicerBridge stamp, then how the file was made, so verify can
    re-check it: the source plate, the slot-to-tool mapping (--map can change it) and the placement.
    PrusaSlicer never reads a zip comment; output.ours() checks only how it starts."""
    made = {"v": RECORD_VERSION, "plate": plate.number, "map": {str(k): v for k, v in sorted(mapping.items())},
            "fits": placement.fits, "turned": placement.rotated}
    return STAMP + b" " + json.dumps(made, separators=(",", ":")).encode()


def read_record(path: Path) -> Optional[dict]:
    """How a Prusa file was made, from its zip comment ({"plate", "map", "fits", "turned"}), or None for
    a file that doesn't say: one written before files recorded it, or not by SlicerBridge."""
    with zipfile.ZipFile(path) as z:
        comment = z.comment
    if not comment.startswith(STAMP + b" {"):
        return None
    try:
        made = json.loads(comment[len(STAMP) + 1:])
        return {"plate": made["plate"], "map": {int(k): int(v) for k, v in made["map"].items()},
                "fits": bool(made["fits"]), "turned": bool(made["turned"])}
    except (ValueError, KeyError, TypeError, AttributeError):
        return None


def fit_scale(size: tuple, bed: tuple) -> tuple[float, bool]:
    """Largest uniform scale that fits, and whether it needs the 90 degree turn."""
    bw, bd, bh = bed[2] - bed[0], bed[3] - bed[1], bed[4]
    plain = min(bw / size[0], bd / size[1], bh / size[2])
    turned = min(bw / size[1], bd / size[0], bh / size[2])
    return (turned, True) if turned > plain else (plain, False)


def plan_placement(src: Source, plate: Plate, bed: tuple) -> Placement:
    if not all(math.isfinite(d) and d > 0 for d in plate.size):
        raise Refusal(f"{src.slug}: plate {plate.number} has no printed part to place")
    sx, sy, sz = plate.size
    bw, bd, bh = bed[2] - bed[0], bed[3] - bed[1], bed[4]
    for rotated, w, d in ((False, sx, sy), (True, sy, sx)):
        if w <= bw + EPS and d <= bd + EPS and sz <= bh + EPS:
            return Placement(rotated, (bw - w, bd - d), (w, d, sz))
    # Bigger than the bed: converted anyway, at full size, as Bambu had it.
    # Scaling it down is the call of whoever prints it, in PrusaSlicer.
    best, _turn = fit_scale(plate.size, bed)
    return Placement(False, (bw - sx, bd - sy), (sx, sy, sz), fits=False, max_scale=best)


TOWER_DEPTH_GUESS = 40.0  # mm; PrusaSlicer sizes the tower from the purges, so only slicing knows


TOWER_BRIM = 2.0  # PrusaSlicer's wipe_tower_brim_width default


_OUTLINES: dict = {}


def outlines(path: Path) -> dict:
    """{plate number: the source's outline cells from above}, read once per source."""
    if path not in _OUTLINES:
        from . import orca as orca_engine
        _used, plates = orca_engine.analyze(path.stem, path)
        _OUTLINES.clear()  # one source at a time: they're big
        _OUTLINES[path] = {p.number: p.cells for p in plates}
    return _OUTLINES[path]


def layout(pl: Placement, bed: tuple, tower_width: Optional[float], plate: Optional[Plate] = None,
           outline: Optional[set] = None, brim: float = TOWER_BRIM) -> tuple:
    """Where the model's center goes, the wipe tower's front-left corner (or None), and
    whether the tower with a `brim` mm brim was found a spot clear of the model and on the bed.

    Without a wipe tower the model is centered. With one, PrusaSlicer would put the
    tower at its default spot -- inside a big model, where PrusaSlicer 2.9.6 logs a
    path conflict and crashes writing the G-code. So the model moves to one edge and
    the tower goes in the middle of the strip that's left -- or, when that strip is
    too small for it, where the model's `outline` (the plate's cells from above)
    leaves room. Slicing (check 10) is what proves it clears: the tower's depth and
    its stabilizing cone grow with the print.
    """
    center, tower = _strip_layout(pl, bed, tower_width)
    if tower is None:
        return center, tower, False
    bx0, by0, bx1, by1 = bed[:4]
    w, d = pl.size[:2]
    model = (center[0] - w / 2, center[1] - d / 2, center[0] + w / 2, center[1] + d / 2)
    body = (tower[0] - brim, tower[1] - brim, tower[0] + tower_width + brim, tower[1] + TOWER_DEPTH_GUESS + brim)
    on_bed = bx0 <= body[0] and by0 <= body[1] and body[2] <= bx1 and body[3] <= by1
    if not (body[0] < model[2] and model[0] < body[2] and body[1] < model[3] and model[1] < body[3]):
        return center, tower, on_bed  # the strip holds it
    if plate is None or not outline:
        return center, tower, False
    from . import orca as orca_engine
    from ..checks import orca as check
    move = placement_move(plate, pl, center)
    cells = check.map_cells(outline, lambda x, y: move.apply_point(x, y, 0.0)[:2])
    spot = orca_engine.tower_spot(cells, orca_engine.Bed(bx0, by0, bx1, by1, bed[4], tower_width, brim),
                                  tower_width, TOWER_DEPTH_GUESS, center)
    return center, spot or tower, spot is not None


def _strip_layout(pl: Placement, bed: tuple, tower_width: Optional[float]) -> tuple:
    """The model at one edge and the tower in the middle of the strip left, as layout() starts."""
    bx0, by0, bx1, by1 = bed[:4]
    w, d = pl.size[:2]
    mid = ((bx0 + bx1) / 2, (by0 + by1) / 2)
    if tower_width is None or not pl.fits:  # an overhanging model has no free strip to give
        return mid, None
    sx, sy = (bx1 - bx0) - w, (by1 - by0) - d
    # The tower is tower_width wide in X, so a strip at the side only works if that fits across.
    side = (by1 - by0) if sx >= tower_width + 10 else 0.0
    if side > sy:
        m = min(5.0, sx / 4)
        center = (bx0 + m + w / 2, mid[1])
        strip = (bx0 + m + w, by0, bx1, by1)
    else:
        m = min(5.0, sy / 4)
        center = (mid[0], by0 + m + d / 2)
        strip = (bx0, by0 + m + d, bx1, by1)
    tx = (strip[0] + strip[2]) / 2 - tower_width / 2
    ty = (strip[1] + strip[3]) / 2 - TOWER_DEPTH_GUESS / 2
    tx = min(max(tx, bx0), bx1 - tower_width)
    ty = min(max(ty, by0), by1 - TOWER_DEPTH_GUESS)
    return center, (tx, ty)


def placement_move(plate: Plate, pl: Placement, center: tuple) -> Transform:
    """The turn (if planned) and move that put the plate's center at `center` on the bed."""
    pre = ROT90 if pl.rotated else Transform.identity()
    corners = [pre.apply_point(x, y, z) for x in (plate.lo[0], plate.hi[0])
               for y in (plate.lo[1], plate.hi[1]) for z in (plate.lo[2], plate.hi[2])]
    lo = [min(c[i] for c in corners) for i in range(3)]
    hi = [max(c[i] for c in corners) for i in range(3)]
    dx = center[0] - (lo[0] + hi[0]) / 2
    dy = center[1] - (lo[1] + hi[1]) / 2
    dz = plate.lo[2] - lo[2]  # the bottom stays where Bambu had it: on the bed
    return pre.compose(Transform((1.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 1.0, dx, dy, dz)))


def apply_placement(plate: Plate, pl: Placement, bed: tuple, center: tuple) -> None:
    """Rewrite the plate's build transforms: turn if planned, then move to `center` on the bed.

    Only ever a rotation about Z and a move -- never a scale (check 11)."""
    move = placement_move(plate, pl, center)
    for bi in plate.items:
        bi.transform = Transform.parse(bi.transform).compose(move).to_string()


# --------------------------------------------------------- verification ----

@dataclass
class Check:
    n: str
    name: str
    ok: bool
    detail: str
    value: object = None
    warn: bool = False     # passed, but with something worth a look in the slicer
    skipped: bool = False


class _Sniff:
    """File wrapper that looks for byte strings as the data streams past."""

    def __init__(self, fh, needles: list):
        self.fh, self.needles = fh, needles
        self.found = Counter()
        self.tail = b""
        self.keep = max(len(n) for n in needles) - 1

    def read(self, n: int = -1) -> bytes:
        data = self.fh.read(n)
        if data:
            buf = self.tail + data
            for nd in self.needles:
                # count only matches that end inside the new data
                self.found[nd] += buf.count(nd) - self.tail.count(nd)
            self.tail = buf[-self.keep:]
        return data


def read_3mf_config(text: str) -> tuple[dict, int, int]:
    """Parse Slic3r_PE.config exactly as PrusaSlicer's 3MF reader does.

    ConfigBase::load_from_gcode_string_legacy walks the lines from the END and
    stops at the first one that isn't '; key = value' -- so one malformed line
    silently drops every setting above it. Returns (values, lines read, key lines).
    """
    lines = text.split("\n")
    key_lines = sum(1 for ln in lines[1:] if ln.startswith("; ") and " = " in ln)
    values, read = {}, 0
    pat = re.compile(r"; ([a-z][A-Za-z0-9_]{2,}) = (.*)")
    for line in reversed(lines[1:]):  # PrusaSlicer never reads the first line
        line = line.rstrip("\r")
        if not line:
            continue
        m = pat.fullmatch(line)
        if not m or len(line) < 10:
            break
        values[m.group(1)] = m.group(2)
        read += 1
    return values, read, key_lines


def verify(out: Path, src: Optional[Source], plate: Optional[Plate], mapping: dict, printer: Printer,
           prof: Profile, ps: Optional[str], slice_it: bool = False,
           placement: Optional[Placement] = None) -> list:
    """The checks on a written file. Without the source and its plate (verify with no --source), the
    ones that compare the file with them are left out: the object extruders (3), paint (4, 5),
    modifiers (6), the colors (7, 9) and the size (11)."""
    checks = []
    tools = printer.tools

    with zipfile.ZipFile(out) as z:
        names = z.namelist()
        models = [n for n in names if n.lower().endswith(".model")]
        rels = z.read("_rels/.rels") if "_rels/.rels" in names else b""
        cfg_text = z.read("Metadata/Slic3r_PE.config").decode() if "Metadata/Slic3r_PE.config" in names else ""
        mcfg = ET.fromstring(z.read("Metadata/Slic3r_PE_model.config"))

        # volume ranges from the PrusaSlicer model config, per output object id
        vols, obj_ext = {}, {}
        for o in mcfg.findall("object"):
            meta = {m.get("key"): m.get("value") for m in o.findall("metadata")}
            obj_ext[o.get("id")] = meta.get("extruder")
            vols[o.get("id")] = [
                (int(v.get("firstid")), int(v.get("lastid")),
                 {m.get("key"): m.get("value") for m in v.findall("metadata")})
                for v in o.findall("volume")
            ]

        # one streaming pass over the merged model
        needles = [b"p:path", b"3D/Objects", b"paint_color", b"3dmanufacturing/production"]
        objects, items, codes = [], [], Counter()
        painted = triangles = components = 0
        cur = None
        with z.open(ROOT_MODEL) as raw:
            sniff = _Sniff(raw, needles)
            for event, el in ET.iterparse(sniff, events=("start", "end"), huge_tree=True,
                                          tag=(CORE_OBJECT, CORE_VERTEX, CORE_TRIANGLE, CORE_ITEM, CORE_COMPONENT)):
                tag = el.tag
                if event == "start":
                    if tag == CORE_OBJECT:
                        oid = el.get("id")
                        vs = vols.get(oid, [])
                        part = bytearray(max([b + 1 for _, b, _ in vs], default=0))
                        for a, b, md in vs:
                            if md.get("volume_type", "ModelPart") == "ModelPart":
                                part[a:b + 1] = b"\x01" * (b + 1 - a)
                        cur = {"id": oid, "verts": array("d"), "mask": None, "ntri": 0, "part": part}
                        objects.append(cur)
                    continue
                if tag == CORE_VERTEX:
                    cur["verts"].extend((float(el.get("x")), float(el.get("y")), float(el.get("z"))))
                elif tag == CORE_TRIANGLE:
                    a = el.attrib
                    idx = cur["ntri"]
                    cur["ntri"] += 1
                    triangles += 1
                    if cur["mask"] is None:
                        cur["mask"] = bytearray(len(cur["verts"]) // 3)
                    if idx < len(cur["part"]) and cur["part"][idx]:
                        mask = cur["mask"]
                        mask[int(a["v1"])] = mask[int(a["v2"])] = mask[int(a["v3"])] = 1
                    code = a.get(MMU)
                    if code is not None:
                        painted += 1
                        codes[code] += 1
                elif tag == CORE_ITEM:
                    items.append((el.get("objectid"), el.get("transform")))
                elif tag == CORE_COMPONENT:
                    components += 1
                else:
                    continue
                el.clear()
                while el.getprevious() is not None:
                    del el.getparent()[0]

    # 1. one flat model
    bad = {n.decode(): c for n, c in sniff.found.items() if c and n != b"paint_color"}
    one = models == [ROOT_MODEL] and not bad and components == 0 and b"/3D/3dmodel.model" in rels
    checks.append(Check("1", "single flat 3D/3dmodel.model", one,
                        f"model parts {models}, components {components}, refs {bad or 'none'}"))

    # 2. no Bambu paint left
    left = sniff.found[b"paint_color"]
    checks.append(Check("2", "paint is all mmu_segmentation", left == 0,
                        f"paint_color {left}, mmu_segmentation {painted:,}"))

    # 3. every tool number in range, object extruders mapped
    try:
        hist_out, paint_err = histogram(codes), ""
    except ValueError as e:
        hist_out, paint_err = Counter(), f"  UNREADABLE PAINT: {e}"
    states = sorted(s for s in hist_out if s)
    vol_ext = sorted({int(md["extruder"]) for vs in vols.values() for _, _, md in vs if md.get("extruder")})
    out_obj = [obj_ext.get(o["id"]) for o in objects]
    want_obj = None
    if plate is not None:
        want_obj = []
        for oid in plate.objects:
            so = src.project.settings_objects.get(oid)
            if so and so.extruder:
                e = so.extruder
                want_obj.append(str(mapping.get(int(e), int(e))) if e.isdigit() else e)
            else:
                want_obj.append(None)
    tops = max([0, *states, *vol_ext, *[int(e) for e in out_obj if e]])
    checks.append(Check("3", f"tools <= {tools}",
                        tops <= tools and (want_obj is None or out_obj == want_obj) and not paint_err,
                        f"paint states {states}, volume extruders {vol_ext}, object extruders "
                        f"{out_obj}" + (f" (want {want_obj})" if want_obj is not None else "") + paint_err))

    if plate is not None:
        # 4. painted triangles in == out
        checks.append(Check("4", "painted faces in == out", painted == plate.painted and triangles == plate.triangles,
                            f"painted {plate.painted:,} -> {painted:,}, faces {plate.triangles:,} -> {triangles:,}",
                            painted))

        # 5. per-slot leaf histogram survives the mapping
        try:
            want = remap_histogram(histogram(plate.codes), mapping)
        except ValueError as e:
            want, paint_err = Counter(), paint_err + f"  UNREADABLE SOURCE PAINT: {e}"
        diff = {s: (want.get(s, 0), hist_out.get(s, 0)) for s in set(want) | set(hist_out)
                if want.get(s, 0) != hist_out.get(s, 0)}
        shown = ", ".join(f"T{s}:{hist_out[s]:,}" for s in sorted(hist_out))
        checks.append(Check("5", "paint leaves per tool in == out", not diff and not paint_err,
                            f"{shown}" + (f"  MISMATCH {diff}" if diff else "") + paint_err))

        # 6. modifiers / negative parts / support volumes
        got = Counter(md.get("volume_type", "ModelPart") for vs in vols.values() for _, _, md in vs)
        special = Counter({k: v for k, v in got.items() if k != "ModelPart"})
        checks.append(Check("6", "modifier/negative parts match", special == plate.special,
                            f"source {dict(plate.special) or 'none'}, output {dict(special) or 'none'}, "
                            f"parts {got.get('ModelPart', 0)}"))

    # 7. colors in the embedded config, read the way PrusaSlicer reads it
    values, read, key_lines = read_3mf_config(cfg_text)
    fc = values.get("filament_colour", "").split(";")
    ec = values.get("extruder_colour", "").split(";")
    wrong = []
    for old, tool in sorted(mapping.items()) if src is not None else ():
        want_c = src.palette[old - 1]
        f_c = fc[tool - 1].upper() if tool <= len(fc) else None
        e_c = ec[tool - 1].upper() if tool <= len(ec) else None
        if f_c != want_c or e_c != want_c:
            wrong.append(f"T{tool} {f_c}/{e_c} want {want_c}")
    nt = len(values.get("nozzle_diameter", "").split(",")) if values.get("nozzle_diameter") else 0
    ok7 = (bool(cfg_text) and read == key_lines and not wrong and nt == tools
           and values.get("printer_settings_id") == printer.preset)
    pal = (" ".join(f"T{t}={src.palette[o - 1]}" for o, t in sorted(mapping.items(), key=lambda x: x[1]))
           if src is not None else "colors not compared (no source)")
    checks.append(Check("7", "config colors == mapped palette" if src is not None else "config readable", ok7,
                        f"{pal}; {read}/{key_lines} config lines readable, {nt} tools, "
                        f"{values.get('printer_settings_id')}" + (f"  WRONG {wrong}" if wrong else "")))

    # 8. on the bed, exactly: every printed vertex through its build transform
    by_id = {o["id"]: o for o in objects}
    lo, hi = [math.inf] * 3, [-math.inf] * 3
    for oid, tr in items:
        o = by_id[oid]
        m = Transform.parse(tr).m
        verts, mask = o["verts"], o["mask"] or bytearray(len(o["verts"]) // 3)
        for i in range(len(mask)):
            if mask[i]:
                x, y, z = verts[3 * i], verts[3 * i + 1], verts[3 * i + 2]
                p = (x * m[0] + y * m[3] + z * m[6] + m[9],
                     x * m[1] + y * m[4] + z * m[7] + m[10],
                     x * m[2] + y * m[5] + z * m[8] + m[11])
                for k in range(3):
                    if p[k] < lo[k]:
                        lo[k] = p[k]
                    if p[k] > hi[k]:
                        hi[k] = p[k]
    bx0, by0, bx1, by1, bh = prof.bed
    on_bed = (lo[0] >= bx0 - EPS and lo[1] >= by0 - EPS and hi[0] <= bx1 + EPS
              and hi[1] <= by1 + EPS and hi[2] <= bh + EPS and lo[2] >= -0.05)
    where = (f"x {lo[0]:.1f}..{hi[0]:.1f} y {lo[1]:.1f}..{hi[1]:.1f} z {lo[2]:.2f}..{hi[2]:.1f}"
             f" on {bx1 - bx0:g} x {by1 - by0:g} x {bh:g}")
    if placement is not None and not placement.fits:
        # Known to be bigger than the bed: placed centered at full size, and that's fine.
        fit = (f"fits at {math.floor(placement.max_scale * 1000) / 10:g}% or less, " if placement.max_scale < 1
               else "")
        checks.append(Check("8", "on the bed", lo[2] >= -0.05,
                            f"bigger than the bed, centered at full size ({where}) -- "
                            f"{fit}scale it in PrusaSlicer before printing", warn=True))
    else:  # it fits, so ending up off the bed would be a placement bug
        checks.append(Check("8", "on the bed", on_bed, where))

    # 11. the model is the size it was designed: printed parts' dimensions in == out
    # (width and depth swap places if it was turned 90 degrees to fit)
    size_check = None
    if plate is not None:
        got = tuple(hi[k] - lo[k] for k in range(3))
        want = tuple(plate.size)
        if placement is not None and placement.rotated:
            want = (want[1], want[0], want[2])
        same = all(abs(g - w) <= 0.01 for g, w in zip(got, want))
        size_check = Check("11", "size unchanged", same,
                           f"{got[0]:.2f} x {got[1]:.2f} x {got[2]:.2f} mm, source {want[0]:.2f} x {want[1]:.2f} x "
                           f"{want[2]:.2f}" + (" (turned 90)" if placement is not None and placement.rotated else ""))

    # the tools the plate prints with, and the type each should be
    used = sorted(set(mapping.values())) or sorted({*states, *vol_ext, *(int(e) for e in out_obj if e)} or {1})
    if src is not None:
        want_types, gaps = typed_tools(src, mapping, printer)
    else:
        want_types, gaps = file_types(values, printer), []

    # 9. PrusaSlicer itself opens it and reads the same config
    if ps:
        model_tris = sum(b - a + 1 for vs in vols.values() for a, b, md in vs
                         if md.get("volume_type", "ModelPart") == "ModelPart")
        checks.append(prusaslicer_check(out, ps, model_tris, mapping, src, tools, values, used))
    # 10. PrusaSlicer slices it and writes the G-code (only with --slice; a plate
    # bigger than the bed can't be sliced at full size, so it isn't tried)
    if ps and slice_it:
        if placement is not None and not placement.fits:
            checks.append(Check("10", "PrusaSlicer slices it", True,
                                "not sliced: bigger than the bed", warn=True, skipped=True))
        else:
            checks.append(slice_check(out, ps))
    if size_check is not None:
        checks.append(size_check)
    checks.append(type_check(values, prof, printer, used, want_types, gaps, src is not None))
    return checks


def type_check(values: dict, prof: Profile, printer: Printer, used: list[int], want: list, gaps: list,
               from_source: bool) -> Check:
    """12. Each tool's filament is its type's preset, of that type's kind (PRUSA_KINDS): a type never
    prints as another. With the source, the type is its slot's; without, the one its preset stands for.
    Its temperatures are shown, and one that isn't its preset's own here (the profile in the cache,
    which a newer Prusa bundle can change) is a warning."""
    tools = printer.tools
    wrong, drift, shown = list(gaps), [], []
    for t in used:
        got = {k: tool_entry(values, k, t, tools) for k in (*TOOL_KEYS, "filament_abrasive")}
        ftype = want[t - 1] if t <= len(want) else None
        if ftype is None:
            wrong.append(f"T{t}'s {got['filament_settings_id']!r} isn't a preset SlicerBridge uses for the {printer.label}")
            continue
        preset = printer.filaments.get(ftype)
        kind, abrasive = PRUSA_KINDS.get(ftype, (None, None))
        shown.append(f"T{t} {ftype} {got['filament_settings_id']} {got['temperature']}/{got['first_layer_temperature']} C")
        if got["filament_settings_id"] != preset:
            wrong.append(f"T{t} is {ftype}, and its preset is {got['filament_settings_id']!r}, not {preset!r}")
        elif got["filament_type"] != kind or (got["filament_abrasive"] is not None
                                               and (got["filament_abrasive"] == "1") != abrasive):
            wrong.append(f"T{t} is {ftype}, and its filament is typed {got['filament_type']}"
                         + (", abrasive" if got["filament_abrasive"] == "1" else ""))
        else:
            mine = {k: tool_entry(prof.values, k, t, tools) for k in ("temperature", "first_layer_temperature")}
            if any(got[k] != v for k, v in mine.items()):
                drift.append(f"T{t} prints at {got['temperature']}/{got['first_layer_temperature']} C, its preset "
                             f"here at {mine['temperature']}/{mine['first_layer_temperature']} C")
    detail = ", ".join(shown) or "no tool"
    if not from_source:
        detail += " (types by preset: no source)"
    if wrong:
        detail += "  WRONG: " + "; ".join(wrong)
    elif drift:
        detail += "  " + "; ".join(drift) + " (converted with another Prusa bundle? convert it again)"
    return Check("12", "each tool's filament is its type's preset", not wrong, detail, warn=bool(drift) and not wrong)


def prusaslicer_check(out: Path, ps: str, model_tris: int, mapping: dict, src: Optional[Source], tools: int,
                      written: Optional[dict] = None, used: Optional[list] = None) -> Check:
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        saved = Path(tmp) / "loaded.ini"
        try:
            r = run_slicer([ps, "--datadir", ensure_datadir(), "--info", out, "--save", saved], timeout=600)
        except subprocess.TimeoutExpired:
            return Check("9", "PrusaSlicer --info", False, "timed out after 600 s")
        facets = sum(int(m) for m in re.findall(r"^number_of_facets = (\d+)", r.stdout, re.M))
        manifold = re.findall(r"^manifold = (\w+)", r.stdout, re.M)
        loaded = {}
        if saved.exists():
            for line in saved.read_text(encoding="utf-8").splitlines():
                k, sep, v = line.partition(" = ")
                if sep:
                    loaded[k] = v
    fc = loaded.get("filament_colour", "").split(";")
    colors_ok = bool(loaded) and (src is None or all(  # without the source, there's no palette to compare
        tool <= len(fc) and fc[tool - 1].upper() == src.palette[old - 1] for old, tool in mapping.items()))
    nt = len(loaded.get("nozzle_diameter", "").split(",")) if loaded.get("nozzle_diameter") else 0
    # each tool's filament, as PrusaSlicer reads it, is the one written
    odd = [f"T{t} {k}" for t in (used or []) for k in TOOL_KEYS
           if tool_entry(loaded, k, t, tools) != tool_entry(written or {}, k, t, tools)] if written is not None else []
    ok = r.returncode == 0 and facets == model_tris and colors_ok and nt == tools and bool(loaded) and not odd
    err = (r.stderr.strip().splitlines() or [""])[-1][:120]
    return Check("9", "PrusaSlicer --info loads it", ok,
                 f"exit {r.returncode}, facets {facets:,} (want {model_tris:,}), manifold {','.join(manifold)}, "
                 f"reloaded {nt} tools, colors {('ok' if colors_ok else 'WRONG') if src is not None else 'not compared'}"
                 + (f", filaments {'WRONG: ' + ', '.join(odd) if odd else 'ok'}" if written is not None else "")
                 + (f"  {err}" if r.returncode else ""),
                 r.stderr)  # all of it: refused_key looks for the setting PrusaSlicer names


def slice_check(out: Path, ps: str) -> Check:
    """Slice the file as it stands and write the G-code to a temp dir, then throw it away.

    This is the only check that sees the wipe tower: its size comes from the purges
    and its cone grows with the print's height, and PrusaSlicer 2.9.6 logs 'gcode
    path conflicts' and then crashes writing the G-code when it hits the model.
    """
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        try:
            r = run_slicer([ps, "--datadir", ensure_datadir(), "--dont-arrange",
                            "--export-gcode", "--output", Path(tmp) / "check.bgcode", out], timeout=1800)
        except subprocess.TimeoutExpired:
            return Check("10", "PrusaSlicer slices it", False, "timed out after 30 min")
        gcode = Path(tmp) / "check.bgcode"
        wrote = gcode.is_file() and gcode.stat().st_size > 0 and "Slicing result exported" in r.stdout
    log = r.stdout + r.stderr
    errors = list(dict.fromkeys(ln.split("]")[-1].strip() for ln in log.splitlines() if "[error]" in ln))
    conflicts = [e for e in errors if "conflict" in e]
    # A crash, no G-code or a wipe tower/object path conflict fails. Anything else PrusaSlicer
    # logs as an error while still writing the G-code -- Arachne giving up on a Voronoi
    # diagram for one island, say -- is passed with a warning to look at that layer.
    ok = r.returncode == 0 and wrote and not conflicts
    shown = conflicts or errors
    why = "; ".join(shown[:2]) or ("" if ok else (log.strip().splitlines() or ["no output"])[-1][:120])
    if conflicts:
        why += (" -- the wipe tower doesn't fit beside the model. Moving the tower or lowering"
                " its cone angle in PrusaSlicer is your call")
    return Check("10", "PrusaSlicer slices it", ok,
                 f"exit {r.returncode}, G-code {'written' if wrote else 'NOT written'}"
                 + (f"  {'PrusaSlicer logged: ' if ok else ''}{why}" if why else ""),
                 warn=ok and bool(errors))


# -------------------------------------------------------------- convert ----

@dataclass
class Row:
    model: str
    mapped: str
    plates: str
    painted: str
    checks: str
    output: str
    ok: bool


def mapping_text(mapping: dict) -> str:
    olds = ",".join(str(o) for o in sorted(mapping))
    news = ",".join(str(mapping[o]) for o in sorted(mapping))
    return f"[{olds}] -> [{news}]"


def convert_one(src: Source, printer_key: str, explicit: Optional[dict], slice_it: bool, out: Path,
                prefix: str = "", suffix: str = "") -> list:
    """Write `src`'s file(s) for one Prusa printer, one per plate; returns its table rows."""
    printer = PRINTERS[printer_key]
    ps = find_prusaslicer()
    OUT = out / src.display

    multi = len(src.plates) > 1
    names = [out_name(src.display, printer_key, prefix, f" - Plate {plate.number}" if multi else "", suffix)
             for plate in src.plates]

    # Every decision first: nothing is written for a model that would be refused (and
    # convert() takes back an older file for it, so it doesn't stand in for this run).
    mapping = decide_mapping(src, printer, explicit)
    types = tool_types(src, mapping, printer)
    # Each tool gets its own type's preset: the printer's profile, its filament columns from each type's.
    try:
        prof = composed_profile(printer_key, types)
    except Refusal as e:
        raise Refusal(f"REFUSING {src.slug} for the {printer.label}: {e}")
    bed = prof.bed
    used = sorted(set(mapping.values()))
    filaments = ", ".join(f"T{t} {types[t - 1]} ({tool_entry(prof.values, 'filament_settings_id', t, prof.tools)}, "
                          f"{tool_entry(prof.values, 'temperature', t, prof.tools)} C)" for t in used)
    mixed = temperature_notes(prof, types, used)
    placements = [plan_placement(src, plate, bed) for plate in src.plates]
    # A tall print gets the heavier wipe tower (tall.py) if every plate's tower finds a
    # spot for its wider brim. PrusaSlicer's tower has no speed of its own to slow, so
    # where there's no room it keeps the profile's, with a warning.
    tallest = max(p.size[2] for p in src.plates)
    tower_extra, brim, tall_note = {}, TOWER_BRIM, ""
    if prof.tower_width is not None and tallest > tall.TALL_PRINT_MM:
        heavy = tall.settings(prof.values, tall.TOWER["prusa"])
        heavy_brim = max(TOWER_BRIM, float(heavy.get("wipe_tower_brim_width") or 0))
        roomy = all(layout(pl, bed, prof.tower_width, plate, outlines(src.path).get(plate.number or 1), heavy_brim)[2]
                    for plate, pl in zip(src.plates, placements))
        if roomy:
            tower_extra, brim = heavy, heavy_brim
            tall_note = (f"{tallest:.0f} mm tall, over {tall.TALL_PRINT_MM:g}: heavier wipe tower"
                         + (f" ({tall.describe(heavy)})" if heavy else " (the profile's own already is)"))
        else:
            tall_note = (f"⚠ {tallest:.0f} mm tall, over {tall.TALL_PRINT_MM:g}, but there's no room for the heavier "
                         f"wipe tower's brim: the profile's tower. Slice it, and give the tower a bigger brim if "
                         f"the model leaves room")
    # A carried value PrusaSlicer won't load (Bambu's -1 for "auto", say) keeps the profile's.
    refused: dict = {}
    config, notes, carried = build_config(prof, src, mapping, printer, refused, tower_extra)

    OUT.mkdir(parents=True, exist_ok=True)
    rows = []
    for plate, pl, name in zip(src.plates, placements, names):
        final = OUT / name
        tmp = partial(final)
        center, tower, clear = layout(pl, bed, prof.tower_width, plate, outlines(src.path).get(plate.number or 1), brim)
        apply_placement(plate, pl, bed, center)
        while True:
            try:
                stats = write_prusa_3mf(src.project, str(tmp),
                                        plates=[plate.number] if plate.number is not None else None,
                                        extruder_map=mapping)
            except ValueError as e:  # Panda2Prusa refusing the --map (e.g. two filaments on one tool)
                tmp.unlink(missing_ok=True)
                raise Refusal(f"REFUSING {src.slug}: Panda2Prusa rejected the mapping: {e}")
            if stats.objects_written == 0:
                tmp.unlink(missing_ok=True)
                raise Refusal(f"{src.slug}: Panda2Prusa wrote no objects for plate {plate.number}")
            with zipfile.ZipFile(tmp, "a", compression=zipfile.ZIP_DEFLATED) as z:
                z.comment = record(plate, mapping, pl)
                z.writestr("Metadata/Slic3r_PE.config", config)
                if tower:
                    z.writestr("Metadata/Prusa_Slicer_wipe_tower_information.xml",
                               '<?xml version="1.0" encoding="utf-8"?>\n<wipe_tower_information bed_idx="0" '
                               f'position_x="{tower[0]:.2f}" position_y="{tower[1]:.2f}" rotation_deg="0"/>\n')

            checks = verify(tmp, src, plate, mapping, printer, prof, ps, slice_it, pl)
            k = refused_key(checks, carried)
            if k is None:
                break
            refused[k] = "PrusaSlicer won't load it"
            config, notes, carried = build_config(prof, src, mapping, printer, refused, tower_extra)
            tmp.unlink(missing_ok=True)
        ok = all(c.ok for c in checks)
        where = f"plate {plate.number}" if multi else ""
        turned = ", turned 90 deg" if pl.rotated else ""
        if pl.fits:
            tight = f", spare {pl.spare[0]:.1f} x {pl.spare[1]:.1f} mm"
        else:
            tight = f", ⚠ bigger than the bed (fits at {math.floor(pl.max_scale * 1000) / 10:g}% or less)"
        tight += f", wipe tower at {tower[0]:.0f},{tower[1]:.0f}" if tower else ""
        # No spot clear of the model for the tower: PrusaSlicer 2.9.6 stops slicing it with a wipe
        # tower/model path conflict (Gatefang on the MMU3). A model bigger than the bed says so above.
        crowded = bool(tower) and not clear and pl.fits
        print(f"\n  {'ok ' if ok else 'FAIL'} {src.slug} {where} -> {name}")
        print(f"       slots {mapping_text(mapping)}{turned}{tight}")
        if crowded:
            print("       ⚠ no spot for the wipe tower clear of the model: PrusaSlicer stops slicing it with a wipe "
                  "tower/model path conflict. Move the tower, or scale the model down, in PrusaSlicer")
        for c in checks:
            print(f"       {('⚠' if c.warn else '✓') if c.ok else '✗'} {c.n}. {c.name}: {c.detail}")
        for w in stats.warnings:
            print(f"       panda2prusa: {w}")
        if plate is src.plates[0]:
            print(f"       filaments: {filaments}")
            for n in mixed:
                print(f"       ⚠ {n}")
            if tall_note:
                print(f"       {tall_note}")
            for n in notes:
                print(f"       settings: {n}")

        if ok:
            land(tmp, final)
            mb = final.stat().st_size / 1e6
            print(f"       saved {mb:.0f} MB")
        else:
            withdraw(final, "it no longer passes")
            print("       !! verification failed -- output deleted, nothing shipped for this plate")
        passed = sum(c.ok for c in checks)
        rows.append(Row(
            f"{src.slug}" + (f" p{plate.number}" if multi else ""),
            mapping_text(mapping),
            f"{plate.number or 1} of {len(src.plates)}",
            f"{plate.painted:,} / {next(c.value for c in checks if c.n == '4'):,}",
            f"{passed}/{len(checks)} {'✓' if ok else '✗ FAIL'}"
            + (f" ⚠ bed ≤{math.floor(pl.max_scale * 1000) / 10:g}%" if not pl.fits else "")
            + (" ⚠ slicer log" if any(c.warn and c.n == "10" and pl.fits for c in checks) else "")
            + (" ⚠ tower" if crowded else ""),
            name if ok else "(deleted)",
            ok,
        ))
    return rows


PLATE_IN_NAME = re.compile(r" - Plate (\d+)(?: - |\.3mf$)")


@functools.lru_cache(maxsize=2)
def _audit_source(path: Path, _stamp: tuple) -> Source:
    """A source read once for every file verify re-checks (re-checking never moves its plates)."""
    return load_source(path.stem, path.stem, path)


def audit(f: Path, src_path: Optional[Path], key: str, slice_it: bool = False,
          explicit: Optional[dict] = None) -> tuple[list[str], list[str], list[str]]:
    return audit_details(f, src_path, key, slice_it, explicit)[:3]


def audit_details(f: Path, src_path: Optional[Path], key: str, slice_it: bool, explicit: Optional[dict]):
    """Audit messages plus the separate audit and slice outcomes.

    The checks are verify()'s, run as the conversion ran them: the plate, the slot-to-tool mapping
    and the placement come from the file's record (read_record()), and the comparisons need
    `src_path`. A file that predates the record uses `explicit` (verify --map), or else the mapping
    a conversion without --map would have used, and says so.
    """
    printer = PRINTERS[key]
    ps = find_prusaslicer()
    made = read_record(f)
    info, problems, warnings = [], [], []
    src = plate = placement = None
    mapping: dict = {}
    if made is not None:
        mapping = made["map"]
        placement = Placement(made["turned"], (0.0, 0.0), (0.0, 0.0, 0.0), made["fits"])
    elif explicit is not None:
        mapping = dict(explicit)
    if src_path is not None:
        st = src_path.stat()
        src = _audit_source(src_path, (st.st_mtime_ns, st.st_size))
        if made is None and explicit is None:
            mapping = decide_mapping(src, printer, None)
            warnings.append(f"this file doesn't record its slot-to-tool mapping (written before SlicerBridge "
                            f"0.4.3): checked with {mapping_text(mapping)}; if it was converted with --map, "
                            f"verify it with the same --map")
        number = made["plate"] if made is not None else None
        if number is None:
            found = PLATE_IN_NAME.search(f.name)
            number = int(found.group(1)) if found else None
        plates = {p.number: p for p in src.plates}
        if number is None and len(src.plates) == 1:
            plate = src.plates[0]
        else:
            plate = plates.get(number)
        if plate is None:
            return info, [f"the source has no plate {number} (plates {sorted(plates)}): is it the project this "
                          f"file was made from?"], warnings, "failed", "skipped" if slice_it else "not_requested"
        types = typed_tools(src, mapping, printer)[0]
    else:
        info.append("no --source: the paint, colors, modifiers and size aren't compared, and each tool's "
                    "filament type is the one its preset stands for")
        with zipfile.ZipFile(f) as z:
            cfg = z.read("Metadata/Slic3r_PE.config").decode() if "Metadata/Slic3r_PE.config" in z.namelist() else ""
        types = [t or "PLA" for t in file_types(read_3mf_config(cfg)[0], printer)]
    # The profile the conversion composed: each tool's filament its type's (a type with none: PLA's,
    # and check 12 says so).
    prof = composed_profile(key, [t if t in printer.filaments else "PLA" for t in types])
    if plate is not None:
        placement = plan_placement(src, plate, prof.bed)
    if ps is None:
        warnings.append("PrusaSlicer isn't installed: it doesn't load the file (check 9)"
                        + (" or slice it (10)" if slice_it else ""))
    audit_status = "passed"
    slice_status = "skipped" if slice_it else "not_requested"
    for c in verify(f, src, plate, mapping, printer, prof, ps, slice_it, placement):
        line = f"{c.n}. {c.name}: {c.detail}"
        if c.n == "8" and not c.ok and placement is None:
            # Off the bed, and nothing says whether it was known to be bigger than the bed: a model
            # that is, is written at full size, and the conversion's own check 8 passed it with a warning.
            warnings.append(line + " -- the file doesn't say whether the model is bigger than the bed: "
                                   "verify with --source to know")
            continue
        if c.n == "10":
            slice_status = "skipped" if c.skipped else "original" if c.ok else "failed"
        elif not c.ok:
            audit_status = "failed"
        (problems if not c.ok else warnings if c.warn else info).append(line)
    return info, problems, warnings, audit_status, slice_status


def print_table(rows: list, refused: list) -> None:
    print("\n| model | used slots -> mapped | plates | painted faces in/out | checks | output file |")
    print("|---|---|---|---|---|---|")
    for r in rows:
        print(f"| {r.model} | {r.mapped} | {r.plates} | {r.painted} | {r.checks} | {r.output} |")
    for slug, why in refused:
        first = why.splitlines()[0].replace("REFUSING ", "")
        print(f"| {slug} | — | — | — | refused | {first} |")


def inspect(path: Path, keys: list[str]) -> list[str]:
    """Lines describing how a source fits each Prusa printer: tools, and each plate on its bed."""
    src = load_source(path.stem, path.stem, path)
    lines = []
    for key in keys:
        pr = PRINTERS[key]
        try:
            bed = load_profile(key).bed  # every type's profile has the printer's bed
        except Refusal as e:
            lines.append(f"    {pr.label}: no profile ({str(e).splitlines()[0]})")
            continue
        bits = []
        for p in src.plates:
            pl = plan_placement(src, p, bed)
            if pl.fits:
                bits.append("fits" + (" turned 90" if pl.rotated else ""))
            else:
                bits.append(f"bigger than the bed (fits <= {math.floor(pl.max_scale * 1000) / 10:g}%)")
        tools = "ok" if len(src.used) <= pr.tools else "NO"
        gaps = [s for s in src.used if slot_type(src, s) not in pr.filaments]
        kinds = "ok" if not gaps else "NO (" + ", ".join(f"slot {s} {src.types[s - 1] if s <= len(src.types) else '?'}"
                                                         for s in gaps) + ")"
        lines.append(f"    {pr.label}: tools {tools} ({len(src.used)}/{pr.tools}), filament types {kinds}, "
                     f"bed {' | '.join(bits)}")
    return lines


def printer_files(folder: Path, name: str, key: str, prefix: str = "", suffix: str = "") -> list[Path]:
    """The files out_name() names for `name` on printer `key` in `folder`, one per plate or one for
    a single plate, finished or partial: what a refusal takes back, whatever the plates were."""
    own = re.compile(re.escape(f"{prefix}{name} - {label_of(key)}") + r"( - Plate \d+)?"
                     + re.escape(f"{name_suffix(suffix)}.3mf"))
    names = {f.name.removeprefix("partial - ") for f in folder.glob("*.3mf")} if folder.is_dir() else set()
    return [folder / n for n in sorted(names) if own.fullmatch(n)]


def convert(path: Path, name: str, keys: list[str], out: Path, prefix: str = "", slice_it: bool = False,
            explicit: Optional[dict] = None, suffix: str = "") -> tuple[int, int]:
    """Write `name`'s files for each Prusa printer key into out/<name>/; returns (written, refused or failed)."""
    rows, refused = [], []
    for key in keys:
        # Read afresh for every printer: placing a plate moves the source's own build items.
        try:
            src = load_source(path.stem, name, path)
            rows += convert_one(src, key, explicit, slice_it, out, prefix, suffix)
        except Refusal as e:  # a refused printer writes nothing, and takes back what it wrote before
            print(f"\n  SKIP {name} {PRINTERS[key].label}\n!! {e}")
            refused.append((f"{name} {PRINTERS[key].label}", str(e)))
            for f in printer_files(out / name, name, key, prefix, suffix):
                withdraw(f, "it was refused")
        except Exception as e:  # a bug or a slicer gone wrong: this printer fails, the rest still get theirs
            print(f"\n  FAIL {name} {PRINTERS[key].label}\n!! {type(e).__name__}: {e}")
            refused.append((f"{name} {PRINTERS[key].label}", f"{type(e).__name__}: {e}"))
            for f in printer_files(out / name, name, key, prefix, suffix):
                withdraw(f, "it failed")
        src = None
        gc.collect()
    print_table(rows, refused)
    made = sum(1 for r in rows if r.ok)
    return made, len(rows) - made + len(refused)
