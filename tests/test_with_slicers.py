"""End to end with real slicers: run with SLICERBRIDGE_SLICER_TESTS=1 (minutes; builds templates).

Skipped in CI. Before a release, run them on a Mac with OrcaSlicer 2.4.2,
Bambu Studio and PrusaSlicer installed (docs/install.md).
"""
import os

import pytest

from slicerbridge import printers

pytestmark = [pytest.mark.slicer, pytest.mark.skipif(os.environ.get("SLICERBRIDGE_SLICER_TESTS") != "1",
                                                     reason="set SLICERBRIDGE_SLICER_TESTS=1 to run")]


def need(slicer: str):
    if not printers.SLICERS[slicer].installed:
        pytest.skip(f"{printers.SLICERS[slicer].name} isn't installed")


@pytest.fixture(autouse=True)
def real_cache(monkeypatch):
    """Templates take minutes to build: keep them between runs in the user's cache (or SLICERBRIDGE_CACHE)."""
    monkeypatch.delenv("SLICERBRIDGE_CACHE", raising=False)
    if os.environ.get("SLICERBRIDGE_TEST_CACHE"):
        monkeypatch.setenv("SLICERBRIDGE_CACHE", os.environ["SLICERBRIDGE_TEST_CACHE"])


# One printer per fix in docs/brand-slicers.md, and one plain one.
@pytest.mark.parametrize("key", ["k2plus", "q2", "kobra3", "kobrax"])
def test_orca_family_converts_and_slices(project, tmp_path, key):
    need("orca")
    from slicerbridge.engines import orca
    assert orca.convert(project, "Cube", [key], tmp_path / "out", slice_it=True) == (1, 0)


# One AMS printer, and one with two nozzles, one of which reaches only part of the bed.
@pytest.mark.parametrize("key", ["a1", "x2d"])
def test_bambu_converts_and_slices(project, tmp_path, key):
    need("bambu")
    from slicerbridge.engines import orca
    assert orca.convert(project, "Cube", [key], tmp_path / "out", slice_it=True) == (1, 0)


def _tpu_band(tmp_path):
    """A PLA part and a TPU part beside it, each on its own filament: no paint."""
    from builders import bambu_project
    return bambu_project(tmp_path / "band.3mf", palette=("#FFFFFF", "#3FBF6F"), types=["PLA", "TPU"], plates=1,
                         size=20.0, parts=[(1, {}), (2, {"sparse_infill_density": "100%"})])


# Two filaments on the H3C's rack, and plain TPU on the one H2D nozzle its preset allows.
@pytest.mark.parametrize("key", ["h3c", "h2d", "k2plus"])
def test_a_tpu_part_converts_and_slices(tmp_path, key):
    need(printers.PRINTERS[key].slicer)
    from slicerbridge.engines import orca
    assert orca.convert(_tpu_band(tmp_path), "Band", [key], tmp_path / "out", slice_it=True) == (1, 0)


def test_a_tpu_part_converts_and_slices_on_the_u1(tmp_path):
    need("snapmaker")
    from slicerbridge.engines import u1
    assert u1.convert(_tpu_band(tmp_path), "Band", ["u1"], tmp_path / "out", slice_it=True) == (1, 0)


def test_the_u1s_bundled_filament_values_are_snapmaker_orcas_own():
    """data/u1/filaments.json, as Snapmaker Orca's profiles flatten here: if not, run scripts/u1_filaments.py."""
    need("snapmaker")
    from slicerbridge import templates
    from slicerbridge.engines import u1
    data = u1.u1_filaments()
    if templates.app_version(printers.SLICERS["snapmaker"]) != data["snapmaker_orca"]:
        pytest.skip(f"made from Snapmaker Orca {data['snapmaker_orca']}: run scripts/u1_filaments.py for this one")
    assert u1.filament_data() == data


def test_prusa_printers_in_one_run(project, tmp_path):
    """Placing a plate moves the source's build items: every printer must start from the source."""
    need("prusa")
    from slicerbridge.engines import prusa
    made, failed = prusa.convert(project, "Cube", ["mmu3", "xl"], tmp_path / "out")
    assert (made, failed) == (4, 0)  # 2 plates x 2 printers


def _own_composition(prusa, key, types, dest):
    """What PrusaSlicer saves with each tool's preset given once per tool (--material-profile in tool order)."""
    import subprocess
    p = prusa.PRINTERS[key]
    cmd = [prusa.find_prusaslicer(), "--datadir", str(prusa.ensure_datadir()), "--printer-profile", p.preset,
           "--print-profile", p.print_preset]
    for t in types:
        cmd += ["--material-profile", p.filaments[t]]
    r = subprocess.run([*cmd, "--save", str(dest)], capture_output=True, text=True, timeout=300)
    assert r.returncode == 0, r.stderr
    return prusa.read_profile(dest, key).values


# The MMU3's one nozzle, the XL, and the INDX (whose presets need the downloaded Prusa bundle, 2.5.0 or newer).
@pytest.mark.parametrize("key", ["mmu3", "xl", "indx4"])
def test_prusa_printers_print_each_type_on_its_own_preset(tmp_path, key):
    """PLA beside each other type the printer takes, one part each: every tool gets its type's preset, with the
    settings PrusaSlicer itself gives a tool with that preset, and the file loads and slices."""
    need("prusa")
    from builders import bambu_project
    from slicerbridge.engines import prusa
    from slicerbridge.errors import Refusal
    p = prusa.PRINTERS[key]
    try:
        prusa.load_profile(key)
    except Refusal as e:
        pytest.skip(f"no {key} profile: {e}")
    others = [t for t in p.filaments if t != "PLA"]
    room = p.tools - 1
    for n, i in enumerate(range(0, len(others), room)):
        types = ["PLA", *others[i:i + room]]
        name = f"Types{n}"
        src = bambu_project(tmp_path / f"{name}.3mf", palette=("#FFFFFF", "#3FBF6F", "#DE4343", "#5B6579",
                                                                "#161616")[:len(types)],
                            types=types, plates=1, size=20.0, parts=[(k, {}) for k in range(1, len(types) + 1)])
        assert prusa.convert(src, name, [key], tmp_path / "out", slice_it=True) == (1, 0), types
        tools = types + ["PLA"] * (p.tools - len(types))
        own = _own_composition(prusa, key, tools, tmp_path / f"{name}-own.ini")
        mine = prusa.composed_profile(key, tools).values
        assert {k for k in set(own) | set(mine) if own.get(k) != mine.get(k)} == set(), types


def test_h2c_directional_matrix_round_trip(tmp_path):
    """Bambu Studio must read both asymmetric blocks back after palette compaction."""
    need("bambu")
    from builders import bambu_project
    from slicerbridge import templates
    from slicerbridge.checks import orca as check
    from slicerbridge.engines import orca
    base = templates.load("h2c")[1]["PLA"]
    settings = {k: base[k] for k in ("printer_settings_id", "nozzle_diameter", "nozzle_volume_type")}
    settings["flush_volumes_matrix"] = [
        str(0 if i == j else 100 * b + 10 * i + j) for b in (1, 2) for i in range(5) for j in range(5)]
    project = bambu_project(tmp_path / "tri.3mf", plates=1, extra_settings=settings)
    assert orca.convert(project, "Tri", ["h2c"], tmp_path / "out", slice_it=True) == (1, 0)
    output = next((tmp_path / "out" / "Tri").glob("*.3mf"))
    assert not check.audit(output, project, "h2c")[1]


def test_u1_reslices_a_project_with_obsolete_plate_data(tmp_path):
    need("snapmaker")
    from builders import _rezip, bambu_project
    from slicerbridge.engines import u1
    from slicerbridge import slice_data
    import zipfile
    src = bambu_project(tmp_path / "old.3mf")
    _rezip(src, {"Metadata/plate_1.gcode": b"obsolete", "Metadata/plate_2.gcode.md5": b"obsolete"})
    before = src.read_bytes()
    assert u1.convert(src, "Test", ["u1"], tmp_path / "out", slice_it=True) == (1, 0)
    with zipfile.ZipFile(next((tmp_path / "out" / "Test").glob("*.3mf"))) as z:
        assert not slice_data.leftovers(z)
    assert src.read_bytes() == before
