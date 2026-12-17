"""A file audit and a requested slice are separate evidence, shared by CLI and MCP."""
from __future__ import annotations

import hashlib
from dataclasses import asdict, dataclass, field
from pathlib import Path

from .printers import BRAND_SLICERS, PRINTERS, SLICERS, engine_of, printer_of, split_name


def digest(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


@dataclass
class Outcome:
    path: str
    audit: str
    slice: str
    sha256: str | None = None
    source_sha256: str | None = None
    info: list[str] = field(default_factory=list)
    problems: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)

    @property
    def status(self) -> str:
        if self.problems or self.audit == "failed" or self.slice == "failed":
            return "failed"
        if self.slice not in ("original", "not_requested"):
            return "incomplete"
        return "passed"

    def record_slice(self, result) -> None:
        self.slice = result.status
        info, problems, warnings = result.text()
        self.info.extend(info)
        self.problems.extend(problems)
        self.warnings.extend(warnings)


def _verify(row: Outcome, f: Path, src: Path | None, explicit: dict | None, slice_it: bool) -> None:
    from .checks import orca, u1
    key = split_name(f.name)[1]
    if not key:
        row.problems.append("not named for a printer SlicerBridge knows (see slicerbridge printers)")
        return
    engine = engine_of(key)
    if engine == "prusa":
        from .engines import prusa
        row.info, row.problems, row.warnings, row.audit, row.slice = prusa.audit_details(
            f, src, key, slice_it, explicit)
        return
    if engine == "u1":
        row.info, row.problems = u1.audit(f, src)
    else:
        row.info, row.problems, row.warnings = orca.audit(f, src, key)
    if row.problems:
        return
    row.audit = "passed"
    if not slice_it:
        return
    slicer = SLICERS["snapmaker" if engine == "u1" else PRINTERS[key].slicer]
    if not slicer.installed:
        row.warnings.append(f"not sliced: {slicer.name} isn't installed at {slicer.app}")
        return
    row.slice = "failed"
    if engine == "u1":
        from .engines import u1 as snapmaker
        row.record_slice(snapmaker.slice_check(f))
    else:
        row.record_slice(orca.slice_check(f, key))


def report(files: list[Path], *, src: Path | None = None, explicit: dict | None = None,
           slice_it: bool = False, exact: bool = False, brands: set[str] | None = None) -> dict:
    """An empty selection or an incomplete slice cannot count as a pass."""
    from . import brandcheck
    rows = []
    slice_it = slice_it or exact or brands is not None
    source_hash = None
    for f in files:
        row = Outcome(str(f), "failed", "skipped" if slice_it else "not_requested")
        if brands is not None:
            key = printer_of(f)
            if not key or key not in brands or PRINTERS[key].vendor not in BRAND_SLICERS:
                continue
            row.audit, row.slice = "not_requested", "failed"
        try:
            if exact:
                row.sha256 = digest(f)
                if src:
                    source_hash = source_hash or digest(src)
                    row.source_sha256 = source_hash
            if brands is None:
                _verify(row, f, src, explicit, slice_it)
            else:
                slicer = BRAND_SLICERS[PRINTERS[key].vendor]
                row.info.append(f"slicer    : {slicer.name}")
                row.record_slice(brandcheck.check(f, key, slicer))
            if exact and (digest(f) != row.sha256 or (src and digest(src) != source_hash)):
                row.problems.append("file or source changed during verification")
                row.slice = "failed"
        except Exception as e:  # finish checking the rest of the batch
            row.problems.append(f"the check itself failed: {type(e).__name__}: {e}")
        rows.append(dict(asdict(row), status=row.status))
    passed = sum(row["status"] == "passed" for row in rows)
    failed = sum(row["status"] == "failed" for row in rows)
    status = ("no_inputs" if not rows else "failed" if failed else
              "passed" if passed == len(rows) else "incomplete")
    return {"status": status, "exit_code": 1 if failed else 0 if status == "passed" else 2,
            "passed": passed, "failed": failed, "incomplete": len(rows) - failed - passed,
            "original_slices": sum(row["slice"] == "original" for row in rows), "files": rows}
