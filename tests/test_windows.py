"""What running on Windows needed: absolute paths, UTF-8, and one printer's failure staying its own."""
import json
import sys
from dataclasses import replace
from pathlib import Path

from slicerbridge import templates
from slicerbridge.checks import orca as check
from slicerbridge.cli import _abs
from slicerbridge.engines import orca as engine
from slicerbridge.printers import SLICERS, Slicer


def test_the_cli_hands_the_slicers_absolute_paths():
    """The slicers run in the temp folder: a relative path isn't found there (Bambu Studio exit -3)."""
    assert _abs("out/model.3mf").is_absolute()


def test_a_profile_with_non_ascii_bytes_is_indexed(tmp_path):
    """OrcaSlicer's Kobra X preset isn't ASCII; read in Windows' code page it was skipped as missing."""
    machine = tmp_path / "resources" / "profiles" / "Vendor" / "machine"
    machine.mkdir(parents=True)
    (machine / "p.json").write_bytes(json.dumps({"name": "Kobra X 0.4", "note": "Kōbra"}, ensure_ascii=False)
                                     .encode("utf-8"))
    slicer = Slicer("OrcaSlicer", tmp_path / "orca-slicer.exe")
    assert ("machine", "Kobra X 0.4") in templates.preset_index("Vendor", slicer)


def test_one_printers_failure_leaves_the_rest_their_files(monkeypatch, tmp_path):
    def write(m, key, slice_it, out, prefix="", suffix=""):
        if key == "k2plus":
            raise RuntimeError("the slicer hung")
        return True

    monkeypatch.setattr(engine, "load_model", lambda src, name: object())
    monkeypatch.setattr(engine, "write", write)
    assert engine.convert(Path("m.3mf"), "M", ["k2plus", "k2pro", "k2se"], tmp_path) == (2, 1)


def test_a_flush_tower_counts_a_change_per_three_filaments():
    """IronJaw's K2 Pro flush tower printed about 45 x 60 mm; every filament every layer said 40 x 211."""
    cfg = {"purge_in_prime_tower": "1", "flush_volumes_matrix": ["0", "270"], "filament_colour": ["#000000"] * 4,
           "layer_height": "0.16"}
    assert abs(check.tower_area(cfg) - 1.25 * (4 / 3) * 270 / 0.16) < 1e-6


def _install(tmp_path, exe_name, lib_name="", lib=b""):
    exe = tmp_path / exe_name
    exe.write_bytes(b"MZ")
    if lib_name:
        (tmp_path / lib_name).write_bytes(lib)
    return exe


# OrcaSlicer.dll's strings around its version, as in the 2.4.2 Windows release: an older
# version in a sentence comes first, the curl user agent with the real one after.
ORCA_DLL = (b"\0This project was created with an OrcaSlicer 2.3.1-alpha and uses infill rotation\0"
            b"GET\0\0\0Could not construct Curl object\0OrcaSlicer/2.4.2\0\0\0\0Expect:\0")


def test_orcaslicers_version_is_its_dlls_not_its_launchers(monkeypatch, tmp_path):
    """OrcaSlicer 2.4.2's orca-slicer.exe says 2.0.0.0: doctor warned it was older than tested (SB-10)."""
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(templates, "_exe_version", lambda exe: "2.0.0")
    orca = replace(SLICERS["orca"], app=_install(tmp_path, "orca-slicer.exe", "OrcaSlicer.dll", ORCA_DLL))
    assert templates.app_version(orca) == "2.4.2"


def test_orcaslicer_without_its_dlls_version_falls_back_to_the_exe(monkeypatch, tmp_path):
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(templates, "_exe_version", lambda exe: "2.3.1")
    (tmp_path / "a").mkdir()
    (tmp_path / "b").mkdir()
    no_dll = replace(SLICERS["orca"], app=_install(tmp_path / "a", "orca-slicer.exe"))
    assert templates.app_version(no_dll) == "2.3.1"
    no_agent = replace(SLICERS["orca"], app=_install(tmp_path / "b", "orca-slicer.exe", "OrcaSlicer.dll", b"\0" * 64))
    assert templates.app_version(no_agent) == "2.3.1"


def test_the_other_slicers_still_read_their_exe(monkeypatch, tmp_path):
    """Bambu Studio, PrusaSlicer and Snapmaker Orca say their version in their .exe."""
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(templates, "_exe_version", lambda exe: "9.9.9")
    for key, exe, lib in (("bambu", "bambu-studio.exe", "BambuStudio.dll"),
                          ("prusa", "prusa-slicer-console.exe", "PrusaSlicer.dll"),
                          ("snapmaker", "snapmaker-orca.exe", "Snapmaker_Orca.dll")):
        (tmp_path / key).mkdir()
        app = _install(tmp_path / key, exe, lib, lib.removesuffix(".dll").encode() + b"/1.2.3\0")
        assert templates.app_version(replace(SLICERS[key], app=app)) == "9.9.9", key
