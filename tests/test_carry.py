"""The designer's print settings reach every printer's file, whatever the project marks as changed."""
import json
import zipfile
from types import SimpleNamespace

import pytest
from builders import bambu_project
from slicerbridge.carry import carry_print_settings, print_keys, shapes_the_print, skipped_note
from slicerbridge.engines import prusa
from slicerbridge.engines import u1 as engine

# A detached process preset: Bambu Studio has no system parent to diff it against,
# so different_settings_to_system marks nothing, however far it is from the default.
DESIGNER = {"sparse_infill_density": "35%", "sparse_infill_pattern": "gyroid", "enable_support": "1",
            "support_type": "tree(auto)", "support_top_z_distance": "0.18", "brim_type": "outer_only",
            "brim_width": "6", "ironing_type": "top", "fuzzy_skin": "external", "wall_loops": "4"}


def test_what_shapes_the_print_is_carried_and_what_the_printer_tunes_is_not():
    for k in ("sparse_infill_density", "support_top_z_distance", "tree_support_branch_angle", "brim_width",
              "ironing_type", "fuzzy_skin", "top_surface_pattern", "seam_position", "raft_layers"):
        assert shapes_the_print(k), k
    for k in ("sparse_infill_speed", "support_interface_speed", "default_acceleration", "outer_wall_line_width",
              "support_filament", "nozzle_temperature", "printable_area"):
        assert not shapes_the_print(k), k


def test_nothing_marked_still_carries_the_designers_settings():
    src = {**DESIGNER, "outer_wall_speed": "300", "different_settings_to_system": ["", "", ""]}
    base = {k: "x" for k in src}
    carried, skipped = carry_print_settings(src, base)
    assert carried == DESIGNER and skipped == {}


def test_a_marked_speed_is_carried_and_an_unmarked_one_is_not():
    src = {"outer_wall_speed": "120", "inner_wall_speed": "200",
           "different_settings_to_system": ["outer_wall_speed", ""]}
    assert print_keys(src) == ["outer_wall_speed"]
    carried, _ = carry_print_settings(src, {"outer_wall_speed": "200", "inner_wall_speed": "300"})
    assert carried == {"outer_wall_speed": "120"}


def test_the_printers_own_settings_never_carry():
    src = {"prime_tower_width": "50", "support_filament": "2", "enable_prime_tower": "0",
           "different_settings_to_system": ["prime_tower_width;support_filament;enable_prime_tower", ""]}
    carried, _ = carry_print_settings(src, {k: "x" for k in src})
    assert carried == {}


def test_the_settings_not_carried_are_named_on_one_line_by_why():
    assert skipped_note({}) == ""
    assert skipped_note({"wall_direction": "not a setting of the printer's slicer",
                         "brim_width": "Bambu Studio keeps it per nozzle (['5', '6'])",
                         "seam_slope_type": "not a setting of the printer's slicer"}) == (
        "brim_width (kept per nozzle); seam_slope_type, wall_direction (not a setting of the printer's slicer)")


def test_the_u1_names_what_it_didnt_carry(tmp_path, capsys):
    _u1_settings(tmp_path, "Odd", {"seam_slope_made_up": "1", "brim_width": ["5", "6"]})
    assert ("not carried: brim_width (kept per nozzle); seam_slope_made_up (not a setting of the printer's slicer)"
            in capsys.readouterr().out)


def test_a_value_the_printer_already_has_or_keeps_per_nozzle_isnt_carried():
    carried, skipped = carry_print_settings({"wall_loops": "3", "brim_width": ["5", "5"]},
                                            {"wall_loops": "3", "brim_width": "5"})
    assert carried == {} and set(skipped) == {"brim_width"}


def test_prusa_takes_what_it_can_translate_and_reports_only_what_was_marked():
    src = {**DESIGNER, "wall_direction": "auto", "seam_slope_conditional": "1",
           "different_settings_to_system": ["seam_slope_conditional", ""]}
    keys = [k for k in print_keys(src) if k in prusa.marked_changed(src) or prusa.translatable(k)]
    assert {"sparse_infill_density", "support_top_z_distance", "brim_type", "ironing_type"} <= set(keys)
    assert "wall_direction" not in keys  # no PrusaSlicer setting, and the designer didn't mark it
    assert "seam_slope_conditional" in keys  # marked: carried, or reported if it can't be


def _u1_settings(tmp_path, name, extra):
    src = bambu_project(tmp_path / f"{name}.3mf", extra_settings=extra)
    assert engine.convert(src, name, ["u1"], tmp_path / "out") == (1, 0)
    f = tmp_path / "out" / name / f"{name} - Snapmaker U1.3mf"
    with zipfile.ZipFile(f) as z:
        return json.loads(z.read("Metadata/project_settings.config"))


def test_the_u1_file_prints_with_the_designers_settings(tmp_path):
    s = _u1_settings(tmp_path, "Relic", DESIGNER)
    for k, v in DESIGNER.items():
        assert s[k] == v, k
    assert {"sparse_infill_density", "brim_width"} <= set(s["different_settings_to_system"][0].split(";"))


def test_the_u1_prints_supports_when_they_are_on_but_not_marked(tmp_path):
    s = _u1_settings(tmp_path, "Propped", {"enable_support": "1"})
    assert s["enable_support"] == "1"
    assert "enable_support" in s["different_settings_to_system"][0].split(";")


def _prusa_config(print_settings, refused=None):
    prof = prusa.Profile("generated by PrusaSlicer", [("raft_first_layer_expansion", "3"), ("fill_density", "15%"),
                                                     ("filament_colour", "#FFFFFF"), ("extruder_colour", "#FFFFFF")],
                         {"raft_first_layer_expansion": "3", "fill_density": "15%",
                          "filament_colour": "#FFFFFF", "extruder_colour": "#FFFFFF"})
    src = SimpleNamespace(palette=["#161616"], print_settings=print_settings,
                          project=SimpleNamespace(nozzle_diameter=0.4, project_settings={}))
    return prusa.build_config(prof, src, {1: 1}, SimpleNamespace(preset="XL"), refused)


def test_a_value_prusaslicer_refuses_keeps_the_profiles_and_says_so():
    settings = {"raft_first_layer_expansion": "-1", "sparse_infill_density": "35%"}
    config, _, carried = _prusa_config(settings)
    assert carried == {"raft_first_layer_expansion", "fill_density"} and "raft_first_layer_expansion = -1" in config
    check = prusa.Check("9", "PrusaSlicer --info loads it", False,
                        "exit 1, facets 0  Error: The composite configation is not valid: Value out of range: "
                        "raft_first_layer_expansion")
    assert prusa.refused_key([check], carried) == "raft_first_layer_expansion"
    config, notes, carried = _prusa_config(settings, {"raft_first_layer_expansion": "PrusaSlicer won't load it"})
    assert "raft_first_layer_expansion = 3" in config and "fill_density = 35%" in config
    assert carried == {"fill_density"} and any("raft_first_layer_expansion = -1" in n for n in notes)
    assert prusa.refused_key([check], carried) is None  # refused once, never retried


def test_a_bambu_value_orcaslicer_names_differently_is_carried_under_its_name():
    from slicerbridge.engines import orca
    carried = {"ironing_pattern": "zig-zag", "support_ironing_pattern": "zig-zag", "wall_loops": "4"}
    assert orca.in_orcaslicer_terms(carried, {"ironing_pattern": "concentric", "support_ironing_pattern": "rectilinear"}) \
        == {"ironing_pattern": "rectilinear", "wall_loops": "4"}  # the support one is the printer's already


def test_a_value_orcaslicer_only_respaces_is_written_its_way(monkeypatch):
    from slicerbridge.engines import orca
    written = {"thumbnails": "48x48/PNG,300x300/PNG", "different_settings_to_system": ["", "", ""]}
    back = {"thumbnails": "48x48/PNG, 300x300/PNG", "different_settings_to_system": ["", "", ""]}
    monkeypatch.setattr(orca, "read_back", lambda key, settings: (dict(back), []))
    settings, dropped = orca.settle("zrultras", written, {}, {})
    assert settings["thumbnails"] == "48x48/PNG, 300x300/PNG" and dropped == {}


def test_the_refused_setting_is_found_in_all_of_prusaslicers_log():
    log = ("Error: The composite configation is not valid: Value out of range: raft_first_layer_expansion\n"
           "Loading of a model file failed.\n")  # the last line names nothing
    check = prusa.Check("9", "PrusaSlicer --info loads it", False, "exit 1  Loading of a model file failed.", log)
    assert prusa.refused_key([check], {"raft_first_layer_expansion"}) == "raft_first_layer_expansion"


def test_an_unmarked_value_prusaslicer_has_nothing_for_is_left_out_quietly():
    assert prusa.translates("sparse_infill_density", "35%")
    assert not prusa.translates("support_base_pattern", "default")


def test_a_setting_bambu_studio_and_orcaslicer_name_apart_is_carried_under_the_printers_name():
    src = {"sparse_infill_anchor": "400%", "sparse_infill_anchor_max": "5"}
    carried, skipped = carry_print_settings(src, {"infill_anchor": "400%", "infill_anchor_max": "20"})
    assert carried == {"infill_anchor_max": "5"} and skipped == {}
    # And back: an OrcaSlicer project's, on a Bambu printer.
    carried, skipped = carry_print_settings({"infill_anchor_max": "5"}, {"sparse_infill_anchor_max": "20"})
    assert carried == {"sparse_infill_anchor_max": "5"} and skipped == {}


def test_the_u1_file_keeps_the_designers_infill_anchor(tmp_path):
    s = _u1_settings(tmp_path, "Anchored", {"sparse_infill_anchor_max": "5"})
    assert s["infill_anchor_max"] == "5" and "sparse_infill_anchor_max" not in s
    assert "infill_anchor_max" in s["different_settings_to_system"][0].split(";")


def test_prusa_takes_the_infill_anchor_bambu_studio_names_apart(tmp_path):
    path = bambu_project(tmp_path / "anchored.3mf", extra_settings={"sparse_infill_anchor_max": "5"})
    settings = prusa.load_source("anchored", "Anchored", path).print_settings
    assert settings.get("infill_anchor_max") == "5" and "sparse_infill_anchor_max" not in settings


# OrcaSlicer 2.5.3 opens a project and saves two dozen settings its own template (saved from its
# presets) doesn't have, and no longer keeps one compose() writes for the slicers that do.

def _settled(monkeypatch, written, base, reads, carried=None):
    """settle(), with OrcaSlicer's read-backs given in turn: [(settings it reads back, load errors)]."""
    from slicerbridge.engines import orca
    turns = iter(reads)
    monkeypatch.setattr(orca, "read_back", lambda key, settings: next(turns))
    return orca.settle("k2plus", written, carried or {}, base)


def test_a_setting_the_slicer_adds_to_every_project_is_written_as_it_reads_it(monkeypatch):
    base = {"layer_height": "0.2", "different_settings_to_system": [""]}
    settings, dropped = _settled(monkeypatch, dict(base), base, [({**base, "bbl_use_printhost": "0"}, [])])
    assert settings["bbl_use_printhost"] == "0" and dropped == {}


def test_a_setting_the_slicer_added_follows_it_through_another_read(monkeypatch):
    """A carried value is refused, so the file is read again: what the slicer filled in as 10 it now reads as nil."""
    base = {"layer_height": "0.2", "wall_loops": "2", "different_settings_to_system": ["wall_loops"]}
    written = {**base, "wall_loops": "9"}
    first = {**base, "wall_loops": "2", "filament_retract_length_nc": ["10"]}     # 9 not taken; the key appears
    second = {**base, "wall_loops": "2", "filament_retract_length_nc": ["nil"]}
    settings, dropped = _settled(monkeypatch, written, base, [(first, []), (second, [])], carried={"wall_loops": "9"})
    assert settings["filament_retract_length_nc"] == ["nil"] and list(dropped) == ["wall_loops"]


def test_a_setting_the_template_has_that_reads_back_changed_is_still_refused(monkeypatch):
    from slicerbridge.errors import Refusal
    base = {"layer_height": "0.2", "different_settings_to_system": [""]}
    with pytest.raises(Refusal, match="reads layer_height back as '0.3', written '0.2'"):
        _settled(monkeypatch, dict(base), base, [({**base, "layer_height": "0.3"}, [])])
    with pytest.raises(Refusal, match="reads layer_height back as None"):
        _settled(monkeypatch, dict(base), base, [({"different_settings_to_system": [""]}, [])])


def test_nozzle_stats_new_is_left_out_for_a_slicer_that_doesnt_keep_it(monkeypatch):
    """Bambu Studio and OrcaSlicer 2.4.2 read it back; OrcaSlicer 2.5.3 saves extruder_nozzle_stats alone."""
    base = {"extruder_nozzle_stats": [], "different_settings_to_system": [""]}
    written = {**base, "extruder_nozzle_stats": ["Standard#1"], "extruder_nozzle_stats_new": ["Standard#1"]}
    kept, _ = _settled(monkeypatch, dict(written), base, [(dict(written), [])])
    assert kept["extruder_nozzle_stats_new"] == ["Standard#1"]
    left_out, _ = _settled(monkeypatch, dict(written), base, [({**base, "extruder_nozzle_stats": ["Standard#1"]}, [])])
    assert "extruder_nozzle_stats_new" not in left_out and left_out["extruder_nozzle_stats"] == ["Standard#1"]


def test_a_filaments_own_value_read_back_as_the_printers_is_written_so(monkeypatch):
    """OrcaSlicer 2.5.3 takes what a project doesn't mark as changed from its presets again: 10 comes back nil."""
    base = {"filament_retract_length_nc": ["10"], "different_settings_to_system": [""]}
    written = {**base, "filament_retract_length_nc": ["10", "10", "10"]}
    back = {**base, "filament_retract_length_nc": ["nil", "nil", "nil"]}
    settings, dropped = _settled(monkeypatch, dict(written), base, [(back, [])])
    assert settings["filament_retract_length_nc"] == ["nil", "nil", "nil"] and dropped == {}


def test_a_value_of_ours_read_back_as_another_number_is_not_the_nil_case(monkeypatch):
    """7 isn't the template's 10: compose() wrote it, and the slicer changing one of them is a refusal."""
    from slicerbridge.errors import Refusal
    base = {"filament_retract_length_nc": ["10"], "different_settings_to_system": [""]}
    written = {**base, "filament_retract_length_nc": ["7", "7"]}
    with pytest.raises(Refusal, match="reads filament_retract_length_nc back"):
        _settled(monkeypatch, dict(written), base, [({**base, "filament_retract_length_nc": ["nil", "4"]}, [])])


def test_a_list_of_text_the_slicer_only_respaces_is_written_its_way(monkeypatch):
    """OrcaSlicer 2.5.3 reads the Creator 5's filament_end_gcode, one per filament, back without a trailing space."""
    from slicerbridge.engines import orca
    from slicerbridge.errors import Refusal
    base = {"filament_end_gcode": ["; filament end gcode \n"], "different_settings_to_system": [""]}
    written = {**base, "filament_end_gcode": ["; filament end gcode \n"] * 2}
    settings, _ = _settled(monkeypatch, dict(written), base, [({**base, "filament_end_gcode": ["; filament end gcode\n"] * 2}, [])])
    assert settings["filament_end_gcode"] == ["; filament end gcode\n"] * 2
    assert not orca.respaced(["a b"], ["a c"]) and not orca.respaced(["a"], ["a", "a"]) and not orca.respaced("a", ["a"])
    other = {"post_process": ["a b"], "different_settings_to_system": [""]}  # not respaced: other words
    with pytest.raises(Refusal, match="reads post_process back"):
        _settled(monkeypatch, dict(other), other, [({**other, "post_process": ["a c"]}, [])])
