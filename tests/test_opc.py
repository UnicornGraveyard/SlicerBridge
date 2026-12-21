"""OrcaSlicer 2.5's packed profiles (<Vendor>.opc): read, refused when damaged, and unpacked to the JSON 2.4 shipped."""
import json
import struct
import subprocess
import zipfile
import zlib
from dataclasses import replace
from pathlib import Path

import pytest

from slicerbridge import opc, printers, templates
from slicerbridge.errors import Refusal

V = opc.VECTOR


def s(text: str) -> bytes:
    raw = text.encode("utf-8")
    return struct.pack("<Q", len(raw)) + raw


def strs(items) -> bytes:
    return struct.pack("<Q", len(items)) + b"".join(s(i) for i in items)


def enum(*indexes) -> bytes:
    """Choices by enum-table index; (0, raw) for one the writer couldn't name."""
    out = struct.pack("<I", len(indexes))
    for i in indexes:
        out += struct.pack("<Hi", 0, i[1]) if isinstance(i, tuple) else struct.pack("<H", i)
    return out


# Every type OrcaSlicer writes: (setting, type, its bytes, the text a JSON preset holds for it).
NAN = float("nan")
SETTINGS = [
    ("layer_height", opc.FLOAT, struct.pack("<d", 0.2), "0.2"),
    ("nozzle_temperature", opc.INT + V, struct.pack("<Q2i", 2, 220, opc.INT_NIL), ["220", "nil"]),
    ("filament_max_volumetric_speed", opc.FLOAT + V, struct.pack("<Q2d", 2, 18.0, NAN), ["18", "nil"]),
    ("wall_loops", opc.INT, struct.pack("<i", -3), "-3"),
    ("machine_start_gcode", opc.STRING, s("G28\nM117 a\\b"), "G28\nM117 a\\\\b"),  # its backslash doubled
    ("compatible_printers", opc.STRING + V, strs(["Test Printer 0.4 nozzle", "a\\b"]), ["Test Printer 0.4 nozzle", "a\\b"]),
    ("sparse_infill_density", opc.PERCENT, struct.pack("<d", 15.0), "15%"),
    ("filament_shrink", opc.PERCENT + V, struct.pack("<Q2d", 2, 99.5, NAN), ["99.5%", "nil"]),
    ("line_width", opc.FLOAT_OR_PERCENT, struct.pack("<dB", 0.42, 0), "0.42"),
    ("support_line_width", opc.FLOAT_OR_PERCENT, struct.pack("<dB", 110.0, 1), "110%"),
    ("retraction_minimum_travel", opc.FLOAT_OR_PERCENT + V, struct.pack("<QdBdBdB", 3, 1.0, 0, 50.0, 1, NAN, 0),
     ["1", "50%", "nil"]),
    ("bed_mesh_min", opc.POINT, struct.pack("<2d", 0.0, 0.0), "0,0"),  # not 0x0: OrcaSlicer reads that as hex
    ("printable_area", opc.POINT + V, struct.pack("<Q8d", 4, 0, 0, 350, 0, 350, 350.5, 0, 350.5),
     ["0x0", "350x0", "350x350.5", "0x350.5"]),
    ("extruder_offset3", opc.POINT3, struct.pack("<3d", 1.0, 2.0, 3.5), "1,2,3.5"),
    ("enable_prime_tower", opc.BOOL, b"\x01", "1"),
    ("retract_when_changing_layer", opc.BOOL + V, struct.pack("<Q3B", 3, 1, 0, opc.BOOL_NIL), ["1", "0", "nil"]),
    ("seam_position", opc.ENUM, enum(1), "aligned"),
    ("nozzle_type", opc.ENUM + V, enum(2, (0, 7), (0, opc.INT_NIL)), ["hardened_steel", "7", "nil"]),
    ("extruder_printable_area", opc.POINT_GROUPS,
     struct.pack("<Q", 2) + struct.pack("<Q4d", 2, 0, 0, 10, 0) + struct.pack("<Q2d", 1, 5, 5), ["0x0,10x0#5x5"]),
    ("filament_map_groups", opc.INT_GROUPS, struct.pack("<Q", 2) + struct.pack("<Q2i", 2, 1, 2) + struct.pack("<Qi", 1, 3),
     ["1,2#3"]),
]
ENUMS = ["", "aligned", "hardened_steel"]


def preset(name: str, sub_path: str, settings=(), inherits="", includes=(), instantiation="true",
           setting_id="", filament_id="", renamed_from=(), description="") -> bytes:
    """One preset as the cache holds it. `settings` are indexes into SETTINGS."""
    cfg = struct.pack("<I", len(settings)) + b"".join(struct.pack("<H", i) + SETTINGS[i][2] for i in settings)
    return (s(name) + s(sub_path) + cfg + s(inherits) + strs(includes) + s(description) + s(instantiation)
            + s(setting_id) + s(filament_id) + strs(renamed_from))


def vendor_map(vendor: str) -> bytes:
    model = (s("Test Printer") + s("Test Printer") + s("test_01") + b"\x00" + s("Test")
             + strs(["0.4", "0.6"]) + strs(["Test PLA"]) + strs([]) + b"".join(s(x) for x in ["bed.stl", "bed.png"] + [""] * 7))
    profile = s(vendor) + s(vendor) + s("2.5.0") + s("") + s("") + struct.pack("<Q", 1) + model + strs(["Test PLA"]) + strs([])
    return struct.pack("<Q", 1) + s(vendor) + profile


def cache(vendor="Test", process=(), filament=(), machine=(), version=opc.VERSION, body_version=None, extra=b"") -> bytes:
    """A whole <Vendor>.opc, as OrcaSlicer 2.5.3 writes one."""
    body = struct.pack("<I", opc.VERSION if body_version is None else body_version) + s(vendor) + s("2.5.0.1")
    body += strs([k for k, *_ in SETTINGS]) + struct.pack(f"<Q{len(SETTINGS)}H", len(SETTINGS), *(t for _k, t, *_ in SETTINGS))
    body += strs(ENUMS) + vendor_map(vendor)
    for entries in (process, filament, machine):
        body += struct.pack("<I", len(entries)) + b"".join(entries)
    body += struct.pack("<Q", 0) + extra
    return opc.MAGIC + struct.pack("<IQI", version, len(body), zlib.crc32(body)) + body


EVERYTHING = preset("Test Printer 0.4 nozzle", "machine/Test Printer 0.4 nozzle.json", range(len(SETTINGS)),
                    inherits="fdm_test_common", includes=["Test template"], setting_id="GM001", filament_id="GFL99",
                    renamed_from=["Old Printer", "Older Printer"], description="A printer")


def write(tmp_path: Path, data: bytes, name="Test.opc") -> Path:
    tmp_path.mkdir(parents=True, exist_ok=True)
    (tmp_path / name).write_bytes(data)
    return tmp_path / name


def test_every_type_reads_as_a_json_presets_text(tmp_path):
    data = opc.read(write(tmp_path, cache(machine=[EVERYTHING])))
    assert (data["vendor"], data["version"], data["process"], data["filament"]) == ("Test", "2.5.0.1", [], [])
    (sub_path, p), = data["machine"]
    assert sub_path == "machine/Test Printer 0.4 nozzle.json"
    for key, _type, _raw, text in SETTINGS:
        assert p[key] == text, key
    assert {k: p[k] for k in ("type", "name", "from", "inherits", "include", "instantiation", "setting_id",
                              "filament_id", "renamed_from", "description")} == {
        "type": "machine", "name": "Test Printer 0.4 nozzle", "from": "system", "inherits": "fdm_test_common",
        "include": ["Test template"], "instantiation": "true", "setting_id": "GM001", "filament_id": "GFL99",
        "renamed_from": "Old Printer;Older Printer", "description": "A printer"}


def test_the_three_kinds_come_in_the_order_theyre_written(tmp_path):
    data = opc.read(write(tmp_path, cache(
        process=[preset("0.2mm", "process/0.2mm.json", [0])],
        filament=[preset("Test PLA", "filament/Test PLA.json", [1]), preset("base", "filament/base.json", instantiation="false")],
        machine=[preset("Test Printer 0.4 nozzle", "machine/Test Printer 0.4 nozzle.json")])))
    assert [[p["name"] for _s, p in data[k]] for k in opc.KINDS] == [["0.2mm"], ["Test PLA", "base"], ["Test Printer 0.4 nozzle"]]
    assert data["filament"][1][1] == {"type": "filament", "name": "base", "from": "system", "instantiation": "false"}


@pytest.mark.parametrize("damage, says", [
    (lambda d: b"NOPE" + d[4:], "isn't an OrcaSlicer profile cache"),
    (lambda d: d[:10], "isn't an OrcaSlicer profile cache"),
    (lambda d: d[:-9], "checksum doesn't match"),                              # cut short
    (lambda d: d[:40] + bytes([d[40] ^ 1]) + d[41:], "checksum doesn't match"),  # one bit of the body
])
def test_a_damaged_cache_is_refused(tmp_path, damage, says):
    with pytest.raises(Refusal, match=says):
        opc.read(write(tmp_path, damage(cache(machine=[EVERYTHING]))))


def test_a_newer_format_is_refused_by_name(tmp_path):
    with pytest.raises(Refusal, match="profile cache format 3; SlicerBridge reads format 2"):
        opc.read(write(tmp_path, cache(version=3)))
    with pytest.raises(Refusal, match="header and body name different formats"):
        opc.read(write(tmp_path, cache(body_version=3)))


def test_a_cache_that_doesnt_end_where_its_presets_do_is_refused(tmp_path):
    """A layout that moved under the same format number: the checksum holds, the bytes don't add up."""
    with pytest.raises(Refusal, match="4 byte.s. left unread"):
        opc.read(write(tmp_path, cache(machine=[EVERYTHING], extra=b"\0\0\0\0")))


def test_a_length_or_index_past_the_end_is_refused_not_followed(tmp_path):
    huge = s("x")[:0] + struct.pack("<Q", 2**40) + b"x"  # a name claiming a terabyte
    with pytest.raises(Refusal, match="runs past its end"):
        opc.read(write(tmp_path, cache(machine=[huge])))
    off_table = s("p") + s("machine/p.json") + struct.pack("<IH", 1, 999)
    with pytest.raises(Refusal, match="setting 999 of"):
        opc.read(write(tmp_path, cache(machine=[off_table])))


@pytest.mark.parametrize("sub_path", [
    "../../evil.json", "/etc/evil.json", "machine/../../evil.json", "C:\\evil.json", "", "\\etc\\evil.json",
    "machine\\..\\..\\evil.json", "//server/share/evil.json", "\\\\server\\share\\evil.json", "c:evil.json",
    "machine//evil.json", "./evil.json"])
def test_a_preset_path_that_leaves_its_folder_is_refused_and_nothing_is_written(tmp_path, sub_path):
    write(tmp_path / "profiles", cache(machine=[preset("p", sub_path)]))
    with pytest.raises(Refusal, match="outside its folder"):
        opc.unpacked(tmp_path / "profiles", tmp_path / "cache")
    assert not list(tmp_path.rglob("evil.json")) and not list((tmp_path / "cache").rglob("complete"))


def test_unpacked_is_the_folder_orcaslicer_2_4_shipped(tmp_path):
    profiles = tmp_path / "profiles"
    write(profiles, cache(machine=[EVERYTHING], filament=[preset("Test PLA", "filament/PLA/Test PLA.json", [1])]))
    write(profiles, cache(vendor="Other", process=[preset("0.2mm", "process/0.2mm.json", [0])]), "Other.opc")
    out = opc.unpacked(profiles, tmp_path / "cache")
    assert sorted(str(f.relative_to(out)) for f in out.rglob("*.json")) == [
        str(Path("Other/process/0.2mm.json")), str(Path("Test/filament/PLA/Test PLA.json")),
        str(Path("Test/machine/Test Printer 0.4 nozzle.json"))]
    saved = json.loads((out / "Test" / "machine" / "Test Printer 0.4 nozzle.json").read_text(encoding="utf-8"))
    assert saved["printable_area"] == ["0x0", "350x0", "350x350.5", "0x350.5"] and saved["name"] == "Test Printer 0.4 nozzle"


def test_unpacking_happens_once_per_slicer_build(tmp_path):
    profiles, home = tmp_path / "profiles", tmp_path / "cache"
    f = write(profiles, cache(machine=[EVERYTHING]))
    first = opc.unpacked(profiles, home)
    marker = first / "Test" / "machine" / "Test Printer 0.4 nozzle.json"
    marker.write_text("{}", encoding="utf-8")          # would be rewritten by a second unpack
    opc._UNPACKED.clear()                              # a new process: only the folder remembers
    assert opc.unpacked(profiles, home) == first and marker.read_text(encoding="utf-8") == "{}"
    f.write_bytes(cache(machine=[preset("Newer Printer", "machine/Newer Printer.json")]))  # the slicer was updated
    second = opc.unpacked(profiles, home)
    assert second != first and not first.exists()      # the last build's folder goes
    assert [p.name for p in second.rglob("*.json")] == ["Newer Printer.json"]


def test_a_failed_unpack_leaves_no_folder_that_looks_whole(tmp_path):
    profiles, home = tmp_path / "profiles", tmp_path / "cache"
    write(profiles, cache(machine=[EVERYTHING]))
    write(profiles, cache()[:-3], "Zed.opc")           # the last one read is damaged
    with pytest.raises(Refusal):
        opc.unpacked(profiles, home)
    assert not list(home.rglob("complete"))


def _slicer(tmp_path) -> printers.Slicer:
    app = tmp_path / "Orca" / "orca-slicer"
    (app.parent / "resources" / "profiles").mkdir(parents=True)
    return replace(printers.SLICERS["orca"], app=app, library="")


def test_a_slicer_with_json_presets_is_read_where_it_is(tmp_path):
    slicer = _slicer(tmp_path)
    folder = slicer.bundled_profiles / "Test" / "machine"
    folder.mkdir(parents=True)
    (folder / "p.json").write_text(json.dumps({"name": "Test Printer 0.4 nozzle"}), encoding="utf-8")
    assert slicer.profiles == slicer.bundled_profiles
    assert templates.preset_index("Test", slicer) == {("machine", "Test Printer 0.4 nozzle"): folder / "p.json"}


def test_a_slicer_with_packed_presets_is_read_through_the_cache(tmp_path, monkeypatch):
    """OrcaSlicer 2.5.3: profiles/<Vendor>.opc and no JSON. preset_index and flatten find the presets as before."""
    monkeypatch.setenv("SLICERBRIDGE_CACHE", str(tmp_path / "cache"))
    slicer = _slicer(tmp_path)
    write(slicer.bundled_profiles, cache(machine=[
        preset("fdm_test_common", "machine/fdm_test_common.json", [0, 14], instantiation="false"),
        preset("Test Printer 0.4 nozzle", "machine/Test Printer 0.4 nozzle.json", [14], inherits="fdm_test_common")]))
    assert slicer.profiles.is_relative_to(tmp_path / "cache" / "profiles")
    index = templates.preset_index("Test", slicer)
    assert set(index) == {("machine", "fdm_test_common"), ("machine", "Test Printer 0.4 nozzle")}
    flat = templates.flatten("machine", "Test Printer 0.4 nozzle", index)
    assert (flat["layer_height"], flat["enable_prime_tower"], flat["instantiation"]) == ("0.2", "1", "true")


# ------------------------------------------------- presets the slicer renamed ----

def _json_presets(tmp_path, presets: dict) -> printers.Slicer:
    slicer = _slicer(tmp_path)
    for (kind, file), d in presets.items():
        folder = slicer.bundled_profiles / "Test" / kind
        folder.mkdir(parents=True, exist_ok=True)
        (folder / file).write_text(json.dumps(d), encoding="utf-8")
    return slicer


def test_a_renamed_preset_is_found_under_its_old_names(tmp_path):
    """OrcaSlicer 2.5: "Creality Generic PLA @K2-all" is "Generic PLA @Creality K2-all", renamed_from the old one."""
    slicer = _json_presets(tmp_path, {
        ("filament", "new.json"): {"name": "Generic PLA @Test", "renamed_from": "Test Generic PLA; Test PLA (old)"},
        ("filament", "petg.json"): {"name": "Generic PETG @Test"}})
    index = templates.preset_index("Test", slicer)
    new = slicer.bundled_profiles / "Test" / "filament" / "new.json"
    assert index[("filament", "Test Generic PLA")] == index[("filament", "Test PLA (old)")] == new
    assert templates.current_name("filament", "Test Generic PLA", index) == "Generic PLA @Test"
    assert templates.current_name("filament", "Generic PETG @Test", index) == "Generic PETG @Test"
    assert templates.current_name("filament", "no such preset", index) == "no such preset"


def test_a_preset_still_called_that_wins_over_one_renamed_from_it(tmp_path):
    slicer = _json_presets(tmp_path, {
        ("filament", "a.json"): {"name": "Generic PLA"},
        ("filament", "b.json"): {"name": "Generic PLA v2", "renamed_from": "Generic PLA"}})
    index = templates.preset_index("Test", slicer)
    assert index[("filament", "Generic PLA")].name == "a.json"


def test_a_printers_names_are_the_tables_until_its_template_says_otherwise(tmp_path, monkeypatch):
    monkeypatch.setattr(templates, "TEMPLATES", tmp_path)
    p = printers.PRINTERS["k2plus"]
    assert templates.names("k2plus") == {"machine": p.machine, "process": p.process, "filaments": dict(p.filaments)}
    now = {"machine": p.machine, "process": p.process, "filaments": {"PLA": "Generic PLA @Creality K2-all"}}
    (tmp_path / "k2plus").mkdir()
    (tmp_path / "k2plus" / "meta.json").write_text(json.dumps({"names": now}), encoding="utf-8")
    assert templates.names("k2plus") == now
    (tmp_path / "k2plus" / "meta.json").write_text(json.dumps({"format": 2}), encoding="utf-8")  # built by 0.6.0
    assert templates.names("k2plus")["filaments"] == dict(p.filaments)


def test_range_fixed_names_what_the_template_holds_off_its_preset(tmp_path):
    slicer = _json_presets(tmp_path, {
        ("machine", "x.json"): {"name": "Kobra X", "retraction_distances_when_cut": ["0"], "enable_long_retraction_when_cut": "0"},
        ("machine", "ok.json"): {"name": "K2 Plus", "retraction_distances_when_cut": ["18"], "enable_long_retraction_when_cut": "0"},
        ("machine", "on.json"): {"name": "Long", "retraction_distances_when_cut": ["0"], "enable_long_retraction_when_cut": "1"}})
    index = templates.preset_index("Test", slicer)
    assert templates.range_fixed("machine", "Kobra X", index) == ["retraction_distances_when_cut"]
    assert templates.range_fixed("machine", "K2 Plus", index) == templates.range_fixed("machine", "Long", index) == []


# ------------------------------- a template as the slicer opens it, from 2.5 ----

def test_only_orcaslicer_from_2_5_takes_its_templates_as_it_reopens_them(monkeypatch):
    for version, want in (("2.4.2", False), ("2.5.0", True), ("2.5.3", True), ("3.0.1", True), ("unknown", False)):
        monkeypatch.setattr(templates, "app_version", lambda slicer, v=version: v)
        assert templates.reopens_from_presets(printers.SLICERS["orca"]) is want, version
    monkeypatch.setattr(templates, "app_version", lambda slicer: "02.09.02.62")
    assert templates.reopens_from_presets(printers.SLICERS["bambu"]) is False


def _template(path: Path, settings: dict) -> Path:
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("Metadata/project_settings.config", json.dumps(settings))
        z.writestr("3D/3dmodel.model", "<model/>")
    return path


SAVED = {"skirt_loops": "1", "filament_flow_ratio": ["1"], "hot_plate_temp": ["60"], "retraction_distances_when_cut": ["10"],
         "different_settings_to_system": ["", "", ""], "printer_settings_id": "Test Printer 0.4 nozzle",
         "print_settings_id": "0.2mm", "filament_settings_id": ["Test PLA"]}


def test_a_template_is_the_settings_as_the_slicer_opens_them(tmp_path, monkeypatch):
    """The Creator 5 on OrcaSlicer 2.5.3: saved with flow 1 and a 60 C plate, opened with 0.98 and 55 C."""
    seen = {}

    def run(cmd, timeout, cwd=None):
        cmd = [str(c) for c in cmd]
        seen["marks"] = templates._settings_of(Path(cmd[-1]))["different_settings_to_system"]
        opened = {**SAVED, "filament_flow_ratio": ["0.98"], "hot_plate_temp": ["55"], "bbl_use_printhost": "0",
                  "different_settings_to_system": ["", "", "", ""], "filament_settings_id": ["Test PLA", "Test PLA"]}
        _template(Path(cmd[cmd.index("--outputdir") + 1]) / cmd[cmd.index("--export-3mf") + 1], opened)
        return subprocess.CompletedProcess(cmd, 0, "", "")

    monkeypatch.setattr(templates, "run_slicer", run)
    saved = _template(tmp_path / "PLA.3mf", SAVED)
    why, s = templates._as_reopened(printers.SLICERS["orca"], saved, dict(SAVED), ["retraction_distances_when_cut", "absent"], tmp_path)
    assert why == ""
    # one print setting marked, so the slicer works the rest out; the range fix marked, so it's kept
    assert seen["marks"] == ["skirt_loops", "", "retraction_distances_when_cut"]
    assert (s["filament_flow_ratio"], s["hot_plate_temp"], s["bbl_use_printhost"]) == (["0.98"], ["55"], "0")
    # the marks and the preset names are the template's, not what the probe came back with
    assert s["different_settings_to_system"] == ["", "", ""] and s["filament_settings_id"] == ["Test PLA"]
    assert templates._settings_of(saved) == SAVED  # the saved file itself is the caller's to rewrite


def test_a_template_the_slicer_wont_open_again_says_why(tmp_path, monkeypatch):
    monkeypatch.setattr(templates, "run_slicer", lambda cmd, timeout, cwd=None: subprocess.CompletedProcess(
        cmd, 251, "", "retraction_distances_when_cut: 0 not in range [10, 18]\nrun found error, exit"))
    why, s = templates._as_reopened(printers.SLICERS["orca"], _template(tmp_path / "PLA.3mf", SAVED), dict(SAVED), [], tmp_path)
    assert "couldn't open its own template again (exit 251)" in why and "not in range" in why and s == {}


def test_a_template_with_no_marks_to_make_is_left_as_saved(tmp_path, monkeypatch):
    def run(cmd, timeout, cwd=None):
        raise AssertionError("the slicer isn't run")
    monkeypatch.setattr(templates, "run_slicer", run)
    odd = {**SAVED, "different_settings_to_system": [""]}
    assert templates._as_reopened(printers.SLICERS["orca"], _template(tmp_path / "PLA.3mf", odd), odd, [], tmp_path) == ("", odd)
