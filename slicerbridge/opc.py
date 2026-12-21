"""
opc.py -- read OrcaSlicer's packed profiles (profiles/<Vendor>.opc), 2.5 and newer.

Up to 2.4, OrcaSlicer shipped each vendor's presets as JSON: profiles/<Vendor>/machine,
process and filament, a file per preset. 2.5 ships one binary cache per vendor instead,
<Vendor>.opc, and no JSON. Everything here that reads a slicer's presets (templates.py's
preset_index and flatten) reads those JSON files, so unpacked() writes them back out, once per
slicer build, into SlicerBridge's cache: the same folders and the same text a JSON preset holds.

The layout is OrcaSlicer's (src/libslic3r/PresetCacheFormat.cpp, read at v2.5.3). Little-endian:

    header   "ZCRO", u32 format version (2), u64 body length, u32 CRC-32 of the body
    body     u32 format version, vendor name, vendor profile version
             the dictionary: setting names, their types (u16 each), enum value names
             the vendor map (its printer models: read past, not kept)
             process presets, filament presets, machine presets
             u64 parse error count

A string is a u64 length and its bytes; a list is a u64 count and its items. A preset is its
name, its path under the vendor's folder, its own settings (nothing inherited), `inherits`, its
`include` list, description, instantiation, setting_id, filament_id and renamed_from. A setting
is a u16 index into the dictionary and a value in the type the dictionary gives that name.

Only what a file says is trusted to move the read position: a length past the end of the file,
an index past the end of the dictionary, or a body the header's CRC doesn't match is a Refusal,
and nothing is written. Standard library only.
"""
from __future__ import annotations

import hashlib
import json
import math
import shutil
import struct
import zlib
from pathlib import Path

from .errors import Refusal

MAGIC = b"ZCRO"
VERSION = 2  # CACHE_VERSION: OrcaSlicer bumps it when this layout changes
KINDS = ("process", "filament", "machine")  # the order they're written in

# ConfigOptionType (src/libslic3r/Config.hpp). A list type is its scalar's number + VECTOR.
VECTOR = 0x4000
FLOAT, INT, STRING, PERCENT, FLOAT_OR_PERCENT, POINT, POINT3, BOOL, ENUM = range(1, 10)
POINT_GROUPS, INT_GROUPS = 10 + VECTOR, 11 + VECTOR
INT_NIL = 2**31 - 1  # a nullable int's "nil" (and a nullable enum's)
BOOL_NIL = 255
UNNAMED = 0  # enum table index 0: no name, the raw int follows

LAYOUT = 1  # how unpacked() writes: a cache written otherwise is unpacked again


class _Reader:
    """A cursor over a cache body. Every read is checked against the end of the body first."""

    def __init__(self, data: bytes, name: str):
        self.data, self.at, self.name = data, 0, name

    def take(self, n: int) -> bytes:
        if n < 0 or self.at + n > len(self.data):
            raise Refusal(f"{self.name} is cut short or damaged: it asks for {n} byte(s) at {self.at} of {len(self.data)}")
        self.at += n
        return self.data[self.at - n:self.at]

    def unpack(self, fmt: str):
        return struct.unpack("<" + fmt, self.take(struct.calcsize("<" + fmt)))

    def u8(self) -> int: return self.take(1)[0]
    def u16(self) -> int: return self.unpack("H")[0]
    def u32(self) -> int: return self.unpack("I")[0]
    def i32(self) -> int: return self.unpack("i")[0]
    def u64(self) -> int: return self.unpack("Q")[0]
    def f64(self) -> float: return self.unpack("d")[0]

    def count(self, each: int = 1) -> int:
        """A list's length: refused when the items it promises can't fit in what's left."""
        n = self.u64()
        if n * each > len(self.data) - self.at:
            raise Refusal(f"{self.name} is cut short or damaged: a list of {n} at {self.at} runs past its end")
        return n

    def string(self) -> str:
        return self.take(self.count()).decode("utf-8", errors="replace")

    def strings(self) -> list[str]:
        return [self.string() for _ in range(self.count(8))]

    def many(self, fmt: str) -> tuple:
        n = self.count(struct.calcsize("<" + fmt))
        return self.unpack(f"{n}{fmt}") if n else ()


def _number(v: float) -> str:
    """A float as a JSON preset writes it: 0.2, 220, not 220.0. Exact: the slicer reads back the same double."""
    if math.isnan(v):
        return "nil"
    return str(int(v)) if v == int(v) and abs(v) < 1e15 else repr(v)


def _float_or_percent(r: _Reader) -> str:
    v, percent = r.f64(), r.u8()
    return "nil" if math.isnan(v) else _number(v) + ("%" if percent else "")


def _point(xy, sep: str = "x") -> str:
    """A point in a list is 350x0. One on its own is 0,0: OrcaSlicer reads "0x0" there as a hex number and refuses it."""
    return sep.join(_number(c) for c in xy)


def _enum(r: _Reader, enums: list[str], scalar: bool):
    n = r.u32()
    if scalar and n != 1:
        raise Refusal(f"{r.name} is damaged: a single choice holding {n} values")
    out = []
    for _ in range(n):
        i = r.u16()
        if i >= len(enums):
            raise Refusal(f"{r.name} is damaged: choice {i} of {len(enums)}")
        if i == UNNAMED:
            raw = r.i32()
            out.append("nil" if raw == INT_NIL else str(raw))
        else:
            out.append(enums[i])
    return out[0] if scalar else out


def _value(r: _Reader, kind: int, enums: list[str]):
    """One setting's value, as the text (or list of texts) a JSON preset holds for it."""
    if kind == FLOAT:
        return _number(r.f64())
    if kind == FLOAT + VECTOR:
        return [_number(v) for v in r.many("d")]
    if kind == INT:
        return str(r.i32())
    if kind == INT + VECTOR:
        return ["nil" if v == INT_NIL else str(v) for v in r.many("i")]
    if kind == STRING:
        # OrcaSlicer un-escapes a JSON preset's single string as it loads it (\n, \\): a backslash goes
        # back doubled, as the JSON had it. A list's strings are taken as they are.
        return r.string().replace("\\", "\\\\")
    if kind == STRING + VECTOR:
        return r.strings()
    if kind == PERCENT:
        return _number(r.f64()) + "%"
    if kind == PERCENT + VECTOR:
        return ["nil" if math.isnan(v) else _number(v) + "%" for v in r.many("d")]
    if kind == FLOAT_OR_PERCENT:
        return _float_or_percent(r)
    if kind == FLOAT_OR_PERCENT + VECTOR:
        return [_float_or_percent(r) for _ in range(r.count(9))]
    if kind == POINT:
        return _point(r.unpack("2d"), ",")
    if kind == POINT + VECTOR:
        n = r.count(16)
        flat = r.unpack(f"{2 * n}d") if n else ()
        return [_point(flat[i:i + 2]) for i in range(0, len(flat), 2)]
    if kind == POINT3:
        return _point(r.unpack("3d"), ",")
    if kind == BOOL:
        return "1" if r.u8() else "0"
    if kind == BOOL + VECTOR:
        return ["nil" if b == BOOL_NIL else "1" if b else "0" for b in r.take(r.count())]
    if kind == ENUM:
        return _enum(r, enums, scalar=True)
    if kind == ENUM + VECTOR:
        return _enum(r, enums, scalar=False)
    if kind == POINT_GROUPS:  # groups joined with "#", a group's points with ","
        return ["#".join(",".join(_point(r.unpack("2d")) for _ in range(r.count(16))) for _ in range(r.count(8)))]
    if kind == INT_GROUPS:
        return ["#".join(",".join(str(v) for v in r.many("i")) for _ in range(r.count(8)))]
    raise Refusal(f"{r.name} holds a setting of a type SlicerBridge doesn't know ({kind}): it's from a newer OrcaSlicer")


def _skip_vendors(r: _Reader) -> None:
    """Past the vendor map: each vendor's name, version, links, printer models and default filaments."""
    for _ in range(r.count(8)):
        r.string()                                   # the map's key
        for _ in range(5):                           # name, id, version, update link, changelog link
            r.string()
        for _ in range(r.count(8)):                  # printer models
            for _ in range(3):                       # id, name, model id
                r.string()
            r.u8()                                   # technology: an unsigned char (FFF, SLA)
            r.string()                               # family
            for _ in range(3):                       # variants (a name each), default materials, unsupported beds
                r.strings()
            for _ in range(9):                       # bed model and textures, hotend model
                r.string()
        r.strings()                                  # default filaments
        r.strings()                                  # default SLA materials


def _preset(r: _Reader, kind: str, keys: list[str], types: tuple, enums: list[str]) -> tuple[str, dict]:
    """(path under the vendor's folder, the preset as its JSON file had it)."""
    name, sub_path = r.string(), r.string()
    settings = {}
    for _ in range(r.u32()):
        i = r.u16()
        if i >= len(keys):
            raise Refusal(f"{r.name} is damaged: setting {i} of {len(keys)}")
        settings[keys[i]] = _value(r, types[i], enums)
    inherits, includes, description = r.string(), r.strings(), r.string()
    instantiation, setting_id, filament_id, renamed_from = r.string(), r.string(), r.string(), r.strings()
    d = {"type": kind, "name": name, "from": "system"}
    for key, v in (("inherits", inherits), ("include", includes), ("description", description),
                   ("instantiation", instantiation), ("setting_id", setting_id), ("filament_id", filament_id),
                   ("renamed_from", ";".join(renamed_from))):
        if v:
            d[key] = v
    return sub_path, {**d, **settings}


def read(path: Path) -> dict:
    """{"vendor", "version", "process": [(path, preset)], "filament": [...], "machine": [...]} for one <Vendor>.opc."""
    raw, name = path.read_bytes(), path.name
    if len(raw) < 20 or raw[:4] != MAGIC:
        raise Refusal(f"{name} isn't an OrcaSlicer profile cache")
    version, size, crc = struct.unpack("<IQI", raw[4:20])
    if version != VERSION:
        raise Refusal(f"{name} is profile cache format {version}; SlicerBridge reads format {VERSION}. "
                      f"It's from an OrcaSlicer SlicerBridge hasn't been taught yet")
    body = raw[20:]
    if size != len(body) or zlib.crc32(body) != crc:
        raise Refusal(f"{name} is cut short or damaged: its checksum doesn't match")
    r = _Reader(body, name)
    if r.u32() != VERSION:
        raise Refusal(f"{name} is damaged: its header and body name different formats")
    out = {"vendor": r.string(), "version": r.string()}
    keys, types, enums = r.strings(), r.many("H"), r.strings()
    if len(keys) != len(types) or not enums or enums[0]:
        raise Refusal(f"{name} is damaged: its table of setting names doesn't line up")
    _skip_vendors(r)
    for kind in KINDS:
        out[kind] = [_preset(r, kind, keys, types, enums) for _ in range(r.u32())]
    r.u64()  # how many errors OrcaSlicer counted parsing the JSON this was packed from
    if r.at != len(body):
        raise Refusal(f"{name} is damaged or a layout SlicerBridge doesn't know: {len(body) - r.at} byte(s) left unread")
    return out


def packed(profiles: Path) -> bool:
    """Whether a slicer's profiles folder holds packed caches (OrcaSlicer 2.5+) rather than JSON presets."""
    return profiles.is_dir() and any(profiles.glob("*.opc"))


def _stamp(profiles: Path) -> str:
    """Names this build's caches: changes when any of them does."""
    h = hashlib.sha256(f"{LAYOUT}".encode())
    for f in sorted(profiles.glob("*.opc")):
        st = f.stat()
        h.update(f"{f.name}\0{st.st_size}\0{st.st_mtime_ns}\0".encode())
    return h.hexdigest()[:16]


def _inside(root: Path, sub_path: str) -> Path:
    """root/sub_path, refused if a cache names a path that leaves its vendor's folder.

    Judged on the text, the same on every system: "/etc/x" isn't absolute to Windows (it has no
    drive) and joining it to a folder there lands at the drive's root, and "C:\\x" is a file
    name to anything else. So: no empty, "." or ".." part, which also rules out a leading
    slash and a UNC "//server"; and no ":" anywhere, which rules out a drive.
    """
    parts = sub_path.replace("\\", "/").split("/")
    if any(part in ("", ".", "..") or ":" in part for part in parts):
        raise Refusal(f"a profile cache names a preset file outside its folder: {sub_path!r}")
    return root.joinpath(*parts)


_UNPACKED: dict[Path, tuple[str, Path]] = {}


def unpacked(profiles: Path, cache: Path) -> Path:
    """A folder holding `profiles`' packed presets as the JSON files OrcaSlicer 2.4 shipped.

    <cache>/profiles/<stamp>/<Vendor>/<machine|process|filament>/<preset>.json. Written once per
    slicer build (the caches' names, sizes and times), whole or not at all: unpacked beside its
    place and moved in, so a run that's stopped leaves nothing half-made. Older builds' folders
    are removed, so an updated slicer doesn't leave its last one behind.
    """
    stamp = _stamp(profiles)
    known = _UNPACKED.get(profiles)
    if known and known[0] == stamp and known[1].is_dir():
        return known[1]
    home = cache / "profiles"
    dest = home / stamp
    if not (dest / "complete").exists():
        tmp = home / f"{stamp}.partial"
        shutil.rmtree(tmp, ignore_errors=True)
        for f in sorted(profiles.glob("*.opc")):
            data = read(f)
            for kind in KINDS:
                for sub_path, preset in data[kind]:
                    out = _inside(tmp / f.stem, sub_path)
                    out.parent.mkdir(parents=True, exist_ok=True)
                    out.write_text(json.dumps(preset, indent=1, ensure_ascii=False), encoding="utf-8")
        (tmp / "complete").write_text(str(profiles), encoding="utf-8")
        shutil.rmtree(dest, ignore_errors=True)
        tmp.replace(dest)
    for old in home.iterdir():
        if old != dest and old.is_dir() and (old / "complete").exists() \
                and (old / "complete").read_text(encoding="utf-8") == str(profiles):
            shutil.rmtree(old, ignore_errors=True)
    _UNPACKED[profiles] = (stamp, dest)
    return dest
