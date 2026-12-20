"""Make a fresh, one-plate H2D or H3C package with installed Bambu Studio presets."""
from __future__ import annotations

import base64
import hashlib
import json
import math
import tempfile
import zipfile
from pathlib import Path

from lxml import etree

from .. import printers, templates
from ..checks.orca import gcode_facts
from .model import require

MODEL_IDS = {"h2d": "O1D", "h3c": "N10"}
BED = "Textured PEI Plate"
PROFILES = ("standard", "fit")


def preset(key, profile):
    require(key in MODEL_IDS and profile in PROFILES)
    if profile == "standard":
        return printers.PRINTERS[key].process, {}
    return f"0.20mm Standard @BBL {key.upper()}", {
        "wall_loops": "4", "sparse_infill_density": "30%", "brim_type": "outer_only",
        "brim_width": "5", "enable_support": "1", "support_type": "normal(auto)",
    }


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _verify(root, package, profile, key):
    printer = printers.PRINTERS[key]
    result = json.loads((root / "result.json").read_bytes())
    plate, = result["sliced_plates"]
    require(result["return_code"] == 0 and plate["id"] == 1 and not plate.get("warning_message"))
    require(len(plate["filaments"]) == 1 and not plate["filament_change_times"])
    gcode = root / "plate_1.gcode"
    process, settings = preset(key, profile)
    with zipfile.ZipFile(package) as z:
        require([n for n in z.namelist() if n.endswith(".gcode")] == ["Metadata/plate_1.gcode"])
        code = z.read("Metadata/plate_1.gcode")
        require(code and code == gcode.read_bytes())
        require(hashlib.md5(code, usedforsecurity=False).hexdigest() ==
                z.read("Metadata/plate_1.gcode.md5").decode().strip().lower())
        cfg = json.loads(z.read("Metadata/project_settings.config"))
        expected = dict(settings, printer_settings_id=printer.machine, print_settings_id=process,
                        filament_settings_id=[printer.filaments["PLA"]], filament_type=["PLA"], curr_bed_type=BED,
                        nozzle_diameter=["0.4"] * (2 if key == "h2d" else 1))
        require(all(cfg.get(k) == v for k, v in expected.items()))
        info, = etree.fromstring(z.read("Metadata/slice_info.config")).findall("plate")
        meta = {m.get("key"): m.get("value") for m in info.findall("metadata")}
        require(meta["outside"] == "false" and meta["index"] == "1")
        filament, = info.findall("filament")
        require(filament.get("type") == "PLA" and filament.get("used_for_object") == "true")
        require(float(filament.get("nozzle_diameter")) == 0.4 and meta.get("pause_count") == "0")
        obj, = info.findall("object")
        require(obj.get("skipped") == "false")
        # Some Studio builds omit machine_full and leave this field blank. Never
        # patch vendor metadata or treat a profile name as a physical printer ID.
        model_id = meta.get("printer_model_id")
        require(model_id in ("", None, MODEL_IDS[key]))
        png = z.read("Metadata/plate_1.png")
        require(png.startswith(b"\x89PNG\r\n\x1a\n") and len(png) <= 512 * 1024)
    facts = gcode_facts(gcode)
    require(set(facts["layers"]) == {0} and not facts["manual"] and facts["time"])
    require(facts["grams"] and math.isfinite(facts["grams"]) and facts["grams"] > 0)
    # Studio can renumber COOLING_NODE comments between otherwise identical runs.
    # Compare commands for reproducibility, but approve the untouched package.
    commands = hashlib.sha256()
    with gcode.open("rb") as f:
        for line in f:
            if command := line.partition(b";")[0].strip():
                commands.update(command + b"\n")
    return dict(commands_sha256=commands.hexdigest(), preview=base64.b64encode(png).decode(), time=facts["time"], grams=facts["grams"],
                layers=len(facts["layers"][0]), model_id=model_id or "", gcode_sha256=sha(code))


def prepare(stl: bytes, profile: str, key: str = "h2d") -> tuple[bytes, dict]:
    # The conversion check may scale, retype or retry. A print must keep the
    # selected geometry and material and only use this invocation's artifacts.
    name, overrides = preset(key, profile)
    printer = printers.PRINTERS[key]
    slicer = printers.SLICERS[printer.slicer]
    index = templates.preset_index(printer.vendor, slicer)
    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory)
        source = root / "model.stl"
        source.write_bytes(stl)
        machine_path = templates._for_cli("machine", printer.machine, index, root)
        process = templates._for_cli("process", name, index, root, printer.machine)
        filament = templates._for_cli("filament", printer.filaments["PLA"], index, root)
        cfg = json.loads(process.read_bytes())
        cfg.update(overrides, curr_bed_type=BED)
        process.write_text(json.dumps(cfg), encoding="utf-8")
        package = root / "plate.gcode.3mf"
        cmd = [slicer.binary, "--outputdir", root, "--load-settings", f"{machine_path};{process}",
               "--load-filaments", filament, "--arrange", "1", "--slice", "0", "--export-3mf",
               package.name, "--min-save", source]
        run = printers.run_slicer(cmd, timeout=600, cwd=root)
        require(run.returncode == 0 and not printers.refused_settings(run.stdout + run.stderr))
        summary = _verify(root, package, profile, key)
        data = package.read_bytes()
        summary.update(package_sha256=sha(data), studio=templates.app_version(slicer))
        return data, summary
