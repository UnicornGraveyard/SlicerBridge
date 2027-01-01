"""
output.py -- how every engine lands a file in the output folder, and takes one back.

A file is written as `partial - <name>` beside its final name, checked there, and
only then swapped in. A file SlicerBridge didn't write is never overwritten: it's
moved to _previous/ first. When a model or printer no longer passes, the partial
file and SlicerBridge's own earlier file for it are removed, so an old file never
stands in for this run.

Standard library only.
"""
from __future__ import annotations

import os
import re
import shutil
import stat
import zipfile
from pathlib import Path

from .errors import Refusal
from .printers import LEGACY_STAMPS, PRUSA_PRINTERS, STAMP, label_of, name_suffix, out_path


def partial(final: Path) -> Path:
    """Where `final` is written before it's checked: not dot-named, which macOS would flag hidden,
    and still ending in .3mf, which PrusaSlicer goes by."""
    return final.with_name(f"partial - {final.name}")


def printer_files(folder: Path, name: str, key: str, prefix: str = "", suffix: str = "") -> list[Path]:
    """The files out_name() names for `name` on printer `key` in `folder`, one per plate or one for
    a single plate, finished or partial: what a refusal takes back, whatever the plates were."""
    own = re.compile(re.escape(f"{prefix}{name} - {label_of(key)}") + r"( - Plate \d+)?"
                     + re.escape(f"{name_suffix(suffix)}.3mf"))
    names = {f.name.removeprefix("partial - ") for f in folder.glob("*.3mf")} if folder.is_dir() else set()
    return [folder / n for n in sorted(names) if own.fullmatch(n)]


def protect_source(src: Path, final: Path) -> None:
    """Refuse before opening a partial for writing or deleting a previous output on failure."""
    for candidate in (final, partial(final)):
        try:
            if src.samefile(candidate):  # also hard links and paths through symlinks
                raise Refusal(f"{src.name} would be written over: choose a different output folder or name")
        except FileNotFoundError:
            continue
        except OSError as exc:
            raise Refusal(f"cannot check whether {candidate} would overwrite the input: {exc}") from exc


def preflight(src: Path, out: Path, name: str, keys: list[str], prefix: str, suffix: str) -> None:
    """Check the whole selection before dispatch, and direct calls to an individual engine."""
    for key in keys:
        protect_source(src, out_path(out, name, key, prefix, suffix))
        if key in PRUSA_PRINTERS:
            # Even a failed conversion can withdraw numbered plates from an earlier run.
            for final in printer_files(out / name, name, key, prefix, suffix):
                protect_source(src, final)


def ours(path: Path) -> bool:
    """Whether SlicerBridge wrote this file (its zip comment), so it may be replaced."""
    try:
        with zipfile.ZipFile(path) as z:
            return z.comment.startswith((STAMP, *LEGACY_STAMPS))
    except zipfile.BadZipFile:
        return False


def unhide(path: Path) -> None:
    """Clear macOS's hidden flag on a finished file.

    iCloud's Documents sync flags any dot-named file or folder under ~/Documents as
    hidden within about 2 seconds, and the flag survives a rename. Temp files aren't
    dot-named; this is the guard in case anything else sets it.
    """
    flags = getattr(os.stat(path), "st_flags", 0)
    if flags & stat.UF_HIDDEN:
        os.chflags(path, flags & ~stat.UF_HIDDEN)


def land(tmp: Path, final: Path) -> None:
    """Swap the checked file `tmp` in as `final`; a file there that SlicerBridge didn't write goes
    to _previous/ first, never over an earlier backup."""
    if final.exists() and not ours(final):
        prev = final.parent / "_previous"
        prev.mkdir(exist_ok=True)
        dest, n = prev / final.name, 2
        while dest.exists():
            dest = prev / f"{final.stem} ({n}){final.suffix}"
            n += 1
        shutil.move(str(final), str(dest))
        print(f"       moved the existing {final.name} (not made by SlicerBridge) to _previous/{dest.name}")
    tmp.replace(final)
    unhide(final)


def withdraw(final: Path, why: str, *, stale: bool = False) -> None:
    """After a refusal or failure: no partial file left behind, and no earlier file of ours standing in."""
    tmp = partial(final)
    # A previous plate set can have a similarly named file we didn't stage.
    if not stale or (tmp.is_file() and ours(tmp)):
        tmp.unlink(missing_ok=True)
    if final.exists() and ours(final):
        final.unlink()
        print(f"       removed the earlier {final.name}: {why}")

