"""The Snapmaker U1's file sliced in Snapmaker Orca, with a stand-in for its command line."""
import json
import zipfile

import pytest

from builders import bambu_project
from slicerbridge import printers
from slicerbridge.checks import orca as check
from slicerbridge.engines import u1 as engine


def _gcode(tower_at, time="1h 10m 5s", grams="12.5", reach=10.0, tools=2):
    """One plate's G-code: 3 mm of model, 1.5 mm of prime tower `reach` mm wide at `tower_at`, two tools
    (or with `tools` 1, the one: a plate printed in a single filament)."""
    x, y = tower_at
    return (f"; HEADER_BLOCK_START\n; model printing time: 1h 2m; total estimated time: 1h 10m\nM83\n;LAYER_CHANGE\nT0\n"
            f";TYPE:Outer wall\nG1 X10 Y10 E2.5\n;TYPE:Prime tower\nG1 X{x} Y{y} E1\nG1 X{x + reach} Y{y} E0.5\n"
            f"G1 E-0.8\n{'T1' if tools > 1 else ''}\n;TYPE:Inner wall\nG1 X12 Y12 E0.5\n"
            f"; estimated printing time (normal mode) = {time}\n; total filament used [g] = {grams}\n")


@pytest.fixture
def snapmaker(tmp_path, monkeypatch):
    """A Snapmaker Orca that writes a plate's G-code with its tower where the file puts it, or fails;
    and reads a file's settings back (--export-3mf), failing on what it `refuses`."""
    app = tmp_path / "Snapmaker Orca" / "snapmaker-orca"
    app.parent.mkdir()
    app.write_text("")
    monkeypatch.setenv("SLICERBRIDGE_SNAPMAKER_ORCA", str(app))  # and no Homebrew
    monkeypatch.setitem(printers.SLICERS, "snapmaker", printers.Slicer("Snapmaker Orca", app))
    runs = []

    def run(cmd, timeout, cwd=None):
        runs.append([str(c) for c in cmd])
        slicing = "--slice" in runs[-1]
        if slicing and fake.fails:
            return check.subprocess.CompletedProcess(cmd, 1, "", "[error] Nothing to be sliced")
        if slicing and fake.crashes:
            return check.subprocess.CompletedProcess(cmd, -11, "", "[error] calc_exclude_triangles:Unable to "
                                                     "create exclude triangles")
        out = cmd[cmd.index("--outputdir") + 1]
        with zipfile.ZipFile(cmd[-1]) as z:
            cfg = json.loads(z.read("Metadata/project_settings.config"))
        wont = [f"{k}: {v} not in range [0,5]" for k, v in fake.refuses.items() if cfg.get(k) == v]
        if wont:  # as Snapmaker Orca says it, and then `noise` lines more
            return check.subprocess.CompletedProcess(cmd, 238, "", "run found error, exit\nParam values in "
                                                     "3mf/config error: \n" + "\n".join(wont) + "".join(
                                                         f"\n[info] cleaning up {i}" for i in range(fake.noise)))
        if not slicing:
            return check.subprocess.CompletedProcess(cmd, 0, "", "")
        for n, (x, y) in enumerate(zip(cfg["wipe_tower_x"], cfg["wipe_tower_y"]), start=1):
            (check.Path(out) / f"plate_{n}.gcode").write_text(_gcode((float(x), float(y)), reach=fake.reach,
                                                                     tools=1 if n in fake.one_tool else 2))
        return check.subprocess.CompletedProcess(cmd, 0, "", "")

    monkeypatch.setattr(check, "run_slicer", run)
    monkeypatch.setattr(engine, "run_slicer", run)
    fake = type("Fake", (), {"runs": runs, "fails": False, "crashes": False, "refuses": {}, "noise": 0, "app": app, "reach": 10.0,
                             "one_tool": set(),  # plates whose G-code never changes tool
                             "slices": lambda: [c for c in runs if "--slice" in c],
                             "read_backs": lambda: [c for c in runs if "--export-3mf" in c]})
    return fake


def test_gcode_facts_has_the_slicers_estimate_and_the_towers_share(tmp_path):
    g = tmp_path / "plate_1.gcode"
    g.write_text(_gcode((200.0, 200.0)))
    facts = check.gcode_facts(g)
    assert facts["time"] == "1h 10m 5s" and facts["grams"] == 12.5
    assert facts["tower_share"] == pytest.approx(1.5 / 4.5)  # the retraction isn't filament laid
    assert dict(facts["tools"]) == {0: 1, 1: 1}
    bambu = tmp_path / "bambu.gcode"
    bambu.write_text("; total estimated time: 2h 3m\n; total filament weight [g] : 40.10\n")
    assert (check.gcode_facts(bambu)["time"], check.gcode_facts(bambu)["grams"]) == ("2h 3m", 40.1)


def test_the_u1_file_is_sliced_in_snapmaker_orca(project, tmp_path, snapmaker, capsys):
    assert engine.convert(project, "Cube", ["u1"], tmp_path / "out", slice_it=True) == (1, 0)
    (cmd,) = snapmaker.slices()
    assert cmd[0] == str(snapmaker.app) and len(snapmaker.read_backs()) == 1
    assert "--allow-newer-file" in cmd  # its version check refuses every project, its own too
    out = capsys.readouterr().out
    assert "sliced" in out and "1h 10m 5s, 12 g" in out and "(33% of the filament)" in out
    assert (tmp_path / "out" / "Cube" / "Cube - Snapmaker U1.3mf").exists()


def test_a_u1_file_snapmaker_orca_wont_slice_isnt_written(project, tmp_path, snapmaker, capsys):
    snapmaker.fails = True
    assert engine.convert(project, "Cube", ["u1"], tmp_path / "out", slice_it=True) == (0, 1)
    assert "Snapmaker Orca didn't slice it" in capsys.readouterr().out
    assert not list((tmp_path / "out" / "Cube").glob("*.3mf"))


def test_a_tower_snapmaker_orca_prints_off_the_bed_fails_check_13(project, tmp_path, snapmaker, capsys):
    # Snapmaker Orca's command line slices a tower that runs off the bed and exits 0; its app calls the
    # tower's spot invalid and won't slice (SoftMaw's ran 6 mm past the U1's 270 mm bed, 2026-11-24).
    snapmaker.reach = 200.0
    assert engine.convert(project, "Cube", ["u1"], tmp_path / "out", slice_it=True) == (0, 1)
    assert "runs off the bed" in capsys.readouterr().out
    assert not list((tmp_path / "out" / "Cube").glob("*.3mf"))


def test_without_snapmaker_orca_the_file_is_written_unsliced(project, tmp_path, monkeypatch, capsys):
    missing = tmp_path / "nowhere" / "snapmaker-orca"
    monkeypatch.setenv("SLICERBRIDGE_SNAPMAKER_ORCA", str(missing))
    monkeypatch.setitem(printers.SLICERS, "snapmaker", printers.Slicer("Snapmaker Orca", missing))
    assert engine.convert(project, "Cube", ["u1"], tmp_path / "out", slice_it=True) == (1, 0)
    assert "⚠ not sliced: Snapmaker Orca isn't at" in capsys.readouterr().out


def test_snapmaker_orca_is_found_where_it_installs():
    s = printers.SLICERS["snapmaker"]
    assert s.cask == "snapmaker-orca" and s.exe == "Snapmaker_Orca"
    mac = printers.Slicer(s.name, check.Path("/Applications/Snapmaker Orca.app"), exe=s.exe)
    assert mac.binary.as_posix() == "/Applications/Snapmaker Orca.app/Contents/MacOS/Snapmaker_Orca"
    assert printers.env_var(s) == "SLICERBRIDGE_SNAPMAKER_ORCA"


def _u1_settings(tmp_path):
    with zipfile.ZipFile(tmp_path / "out" / "Cube" / "Cube - Snapmaker U1.3mf") as z:
        return json.loads(z.read("Metadata/project_settings.config"))


def test_bambu_studios_auto_keeps_the_u1s_own_value(tmp_path, capsys):
    """Some Snapmaker Orca versions won't load -1 for these, Bambu Studio's auto: Gatefang's did."""
    src = bambu_project(tmp_path / "auto.3mf", extra_settings={
        "raft_first_layer_expansion": "-1", "tree_support_wall_count": "-1", "brim_width": "6"})
    assert engine.convert(src, "Cube", ["u1"], tmp_path / "out") == (1, 0)
    s, t = _u1_settings(tmp_path), engine.load_template(False)
    assert (s["raft_first_layer_expansion"], s["tree_support_wall_count"]) == (
        t["raft_first_layer_expansion"], t["tree_support_wall_count"])
    assert s["brim_width"] == "6"  # the rest is carried
    assert "kept the U1's own raft_first_layer_expansion" in capsys.readouterr().out


def test_a_setting_snapmaker_orca_wont_load_keeps_the_templates_and_slices(tmp_path, snapmaker, capsys):
    src = bambu_project(tmp_path / "wide.3mf", extra_settings={"brim_width": "6", "wall_loops": "4"})
    snapmaker.refuses = {"brim_width": "6"}
    assert engine.convert(src, "Cube", ["u1"], tmp_path / "out", slice_it=True) == (1, 0)
    assert len(snapmaker.read_backs()) == 2 and len(snapmaker.slices()) == 1  # refused, read back without it, sliced
    s = _u1_settings(tmp_path)
    assert s["brim_width"] == engine.load_template(False)["brim_width"] and s["wall_loops"] == "4"
    assert "brim_width" not in s["different_settings_to_system"][0].split(";")
    out = capsys.readouterr().out
    assert "kept the U1's own brim_width" in out and "Snapmaker Orca won't take '6' (6 not in range [0,5])" in out


def test_a_crash_in_snapmaker_orcas_command_line_keeps_the_file(project, tmp_path, snapmaker, capsys):
    """Snapmaker Orca 2.4.0's command line crashed on Gatefang's U1 file; its app sliced it."""
    snapmaker.crashes = True
    assert engine.convert(project, "Cube", ["u1"], tmp_path / "out", slice_it=True) == (1, 0)
    assert len(snapmaker.slices()) == 2  # check 13 gives a crash a second try
    out = capsys.readouterr().out
    assert "⚠ not sliced: Snapmaker Orca's command line crashed on it (exit -11), twice" in out
    assert out.count("crashed") == 1  # one warning, not check 13's "was run again" as well
    assert (tmp_path / "out" / "Cube" / "Cube - Snapmaker U1.3mf").exists()


def test_a_setting_snapmaker_orca_wont_load_is_read_from_its_whole_log(tmp_path, snapmaker, monkeypatch, capsys):
    """Check 13 shows the log's last six lines; the refusal can come before them."""
    src = bambu_project(tmp_path / "wide.3mf", extra_settings={"brim_width": "6"})
    snapmaker.refuses, snapmaker.noise = {"brim_width": "6"}, 10
    monkeypatch.setattr(engine, "read_back", lambda f: {})  # so check 13 is the one that finds it
    assert engine.convert(src, "Cube", ["u1"], tmp_path / "out", slice_it=True) == (1, 0)
    assert len(snapmaker.slices()) == 2  # refused, then sliced without it
    assert "kept the U1's own brim_width" in capsys.readouterr().out


def test_a_crash_that_repeats_fails_check_13_unless_the_engine_excuses_it():
    s = check.Slice("OrcaSlicer", exit=-11, retried=-11, tail=["boom"])
    assert s.crashed and s.text() == ([], ["OrcaSlicer didn't slice it (exit -11): boom"],
                                      ["OrcaSlicer crashed (exit -11) and was run again"])
    s.crash_note = "not sliced: its command line crashed"
    assert s.text() == ([], [], ["not sliced: its command line crashed"])
    assert check.Slice("Snapmaker Orca", skipped="not sliced: not installed").text() == (
        [], [], ["not sliced: not installed"])


def test_a_setting_snapmaker_orca_wont_load_keeps_the_templates_unsliced_too(tmp_path, snapmaker, capsys):
    """Read back whenever Snapmaker Orca is there: a carried value it won't take keeps the template's
    without --slice, in seconds."""
    src = bambu_project(tmp_path / "wide.3mf", extra_settings={"brim_width": "6", "wall_loops": "4"})
    snapmaker.refuses = {"brim_width": "6"}
    assert engine.convert(src, "Cube", ["u1"], tmp_path / "out") == (1, 0)
    assert len(snapmaker.read_backs()) == 2 and not snapmaker.slices()
    s = _u1_settings(tmp_path)
    assert s["brim_width"] == engine.load_template(False)["brim_width"] and s["wall_loops"] == "4"
    assert "kept the U1's own brim_width" in capsys.readouterr().out


def test_a_value_of_our_own_snapmaker_orca_wont_load_refuses_the_file(project, tmp_path, snapmaker, capsys):
    snapmaker.refuses = {"printer_model": engine.load_template(False)["printer_model"]}
    assert engine.convert(project, "Cube", ["u1"], tmp_path / "out") == (0, 1)
    assert "Snapmaker Orca won't load printer_model" in capsys.readouterr().out
    assert not list((tmp_path / "out" / "Cube").glob("*.3mf"))


def test_without_snapmaker_orca_nothing_is_read_back(project, tmp_path, monkeypatch):
    monkeypatch.setattr(engine, "run_slicer", lambda *a, **k: pytest.fail("ran a slicer that isn't there"))
    assert engine.convert(project, "Cube", ["u1"], tmp_path / "out") == (1, 0)


# ------------------------------------------- a plate's own filaments (SB-12) ----

def test_a_plates_filaments_are_its_own_objects(tmp_path):
    def of(**kw):
        with zipfile.ZipFile(bambu_project(tmp_path / f"{len(list(tmp_path.iterdir()))}.3mf", **kw)) as z:
            return check.u1.plate_filaments(z)
    assert of() == {1: {1, 3, 5}, 2: {1, 3, 5}}                         # every plate's cube painted in slots 3 and 5
    assert of(painted_plates={0}) == {1: {1, 3, 5}, 2: {1}}             # a painted model, and a plain part beside it
    assert of(painted_plates=set(), extruder=4) == {1: {4}, 2: {4}}     # plain, on the filament its object names
    assert of(parts=[(1, {}), (2, {})]) == {1: {1, 2}, 2: {1, 2}}       # unpainted, a part on each of two filaments
    assert of(paint=dict.fromkeys(range(12), 3)) == {1: {3}, 2: {3}}    # painted all over: its own filament shows nowhere


def test_a_plain_part_on_a_plate_of_its_own_prints_with_one_tool(tmp_path, snapmaker, capsys):
    """A painted model on plate 1 and a plain part on plate 2: three filaments in the project, one on plate 2.
    Its G-code changes tool nowhere, and that was "the colors won't print" (a real two-plate mask, 2026-12-05)."""
    src = bambu_project(tmp_path / "mask.3mf", painted_plates={0})
    snapmaker.one_tool = {2}
    assert engine.convert(src, "Mask", ["u1"], tmp_path / "out", slice_it=True) == (1, 0)
    assert "the colors won't print" not in capsys.readouterr().out
    assert (tmp_path / "out" / "Mask" / "Mask - Snapmaker U1.3mf").exists()


def test_a_painted_plate_sliced_with_one_tool_still_fails(tmp_path, snapmaker, capsys):
    src = bambu_project(tmp_path / "mask.3mf")  # both plates painted
    snapmaker.one_tool = {2}
    assert engine.convert(src, "Mask", ["u1"], tmp_path / "out", slice_it=True) == (0, 1)
    assert "plate 2: 3 filaments but the G-code changes tool {0: 1} -- the colors won't print" in capsys.readouterr().out
    assert not list((tmp_path / "out" / "Mask").glob("*.3mf"))


@pytest.mark.parametrize("extra", ["T1000\nT255\n", "T1000\nT1001\nT65535\nT65279\n",
                                   "T1\n; FEATURE: Prime tower\nG1 X6 Y7 E1\n", "T1\nT0\n"])
def test_diagnostic_codes_and_tower_only_changes_are_not_model_colors(tmp_path, monkeypatch, extra):
    src = bambu_project(tmp_path / "cube.3mf", plates=1)
    assert engine.convert(src, "Cube", ["u1"], tmp_path / "out") == (1, 0)
    f = next((tmp_path / "out" / "Cube").glob("*.3mf"))

    def run(cmd, **kwargs):
        gcode = check.Path(cmd[cmd.index("--outputdir") + 1]) / "plate_1.gcode"
        gcode.write_text("M83\n; CHANGE_LAYER\nT0\n; FEATURE: Outer wall\nG1 X5 Y7 E1\n" + extra)
        return check.subprocess.CompletedProcess(cmd, 0, "", "")

    monkeypatch.setattr(check, "run_slicer", run)
    result = check.slice_check(f, "u1")
    assert any("colors won't print" in s for s in result.problems)


@pytest.mark.parametrize("second", ["missing", "empty", "complete", "failed"])
def test_retry_only_uses_its_own_plate_files_and_diagnostics(tmp_path, snapmaker, monkeypatch, second):
    project = bambu_project(tmp_path / "source.3mf", paint={0: 3})
    from slicerbridge.cli import main
    out = tmp_path / "out"
    assert engine.convert(project, "Cube", ["u1"], out) == (1, 0)
    f = next((out / "Cube").glob("*.3mf"))
    attempts = []

    def retry(cmd, **kwargs):
        dest = check.Path(cmd[cmd.index("--outputdir") + 1])
        attempts.append(dest)
        first = len(attempts) % 2
        if first:
            (dest / "result.json").write_text('{"error_string":"obsolete diagnostic"}')
        for n in (1, 2):
            if not first and n == 2 and second == "missing":
                continue
            data = _gcode((20, 10), grams="17" if first else "42")
            if not first and n == 2 and second == "empty":
                data = ""
            (dest / f"plate_{n}.gcode").write_text(data)
        return check.subprocess.CompletedProcess(cmd, -11 if first else int(second == "failed"), "", "")

    monkeypatch.setattr(check, "run_slicer", retry)
    result = engine.slice_check(f)
    assert "obsolete diagnostic" not in str(result.text())
    if second in ("missing", "empty"):
        assert any("plate 2" in p and "no G-code" in p for p in result.problems)
    if second == "complete":
        assert not result.problems and [p[2]["grams"] for p in result.plates] == [42, 42]
    assert main(["verify", str(f), "--slice"]) == (0 if second == "complete" else 1)
    assert engine.convert(project, "Again", ["u1"], out, slice_it=True) == (
        (1, 0) if second == "complete" else (0, 1))
    assert len(set(attempts)) == len(attempts) == 6


def test_missing_slicers_and_no_matches_cannot_pass(tmp_path, project, snapmaker, monkeypatch, capsys):
    from slicerbridge.cli import main
    out = tmp_path / "out"
    assert engine.convert(project, "Cube", ["u1"], out) == (1, 0)
    missing = printers.Slicer("Absent", tmp_path / "missing")
    monkeypatch.setitem(printers.SLICERS, "snapmaker", missing)
    monkeypatch.setitem(printers.BRAND_SLICERS, printers.PRINTERS["k2plus"].vendor, missing)
    brand = tmp_path / ("Test - " + printers.PRINTERS["k2plus"].label + ".3mf")
    brand.write_bytes(project.read_bytes())
    empty = tmp_path / "empty"
    empty.mkdir()
    capsys.readouterr()
    for args, status in ((["verify", str(out), "--slice"], "skipped"),
                         (["brand-check", str(brand)], "skipped"),
                         (["verify", str(empty)], "no_inputs"),
                         (["brand-check", str(out)], "no_inputs")):
        assert main(args) == 2
        output = capsys.readouterr().out
        assert "1/1 passed" not in output and "✓ pass" not in output
        assert main([*args, "--json"]) == 2
        report = json.loads(capsys.readouterr().out)
        assert report["passed"] == 0
        assert (report["files"][0]["slice"] if report["files"] else report["status"]) == status


@pytest.mark.parametrize("mode", ["scaled", "retyped", "scaled_retyped", "crash", "incomplete", "original"])
def test_exact_outcomes_and_mixed_batches(tmp_path, snapmaker, monkeypatch, capsys, mode):
    from slicerbridge.cli import main
    out = tmp_path / "out"
    src = bambu_project(tmp_path / "cube.3mf", paint={0: 3})
    assert engine.convert(src, "Cube", ["u1"], out) == (1, 0)
    if mode == "crash":
        snapmaker.crashes = True
    elif mode != "original":
        original = engine.slice_check

        def sliced(path):
            result = original(path)
            if "scaled" in mode:
                result.scales = {1: 0.8}
            result.retyped = "retyped" in mode
            result.incomplete = mode == "incomplete"
            return result

        monkeypatch.setattr(engine, "slice_check", sliced)
    capsys.readouterr()
    args = ["verify", str(out), "--require-exact", "--json"]
    assert main(args) == (0 if mode == "original" else 2)
    result = json.loads(capsys.readouterr().out)
    assert result["files"][0]["slice"] == ("skipped" if mode == "crash" else mode)
    assert result["files"][0]["audit"] == "passed"
    assert result["passed"] == (mode == "original")
    (out / "bad - Snapmaker U1.3mf").write_bytes(b"invalid")
    assert main(args) == 1
    result = json.loads(capsys.readouterr().out)
    assert len(result["files"]) == 2 and result["passed"] == (mode == "original")


@pytest.mark.parametrize("case, expected", [
    ("original", 0), ("missing_retry", 1), ("changed_palette", 1),
    ("changed_during_slice", 1), ("wrong_tool", 2), ("crashed", 2)])
def test_release_verification_cli_and_mcp(tmp_path, snapmaker, capsys, monkeypatch, case, expected):
    """Check the same bytes through both entry points and require new evidence each time."""
    import hashlib
    from builders import _rezip
    from slicerbridge.cli import main
    from test_mcp import call

    source = bambu_project(tmp_path / "Mask.3mf", paint={0: 3}, painted_plates={0})
    original = source.read_bytes()
    out = tmp_path / "out"
    snapmaker.one_tool = {2}
    assert main(["convert", str(source), "-p", "u1", "-o", str(out)]) == 0
    f = next((out / "Mask").glob("*.3mf"))
    if case == "changed_palette":
        with zipfile.ZipFile(f) as z:
            cfg = json.loads(z.read("Metadata/project_settings.config"))
        cfg["filament_colour"][0] = "#0000FFFF"
        _rezip(f, {"Metadata/project_settings.config": json.dumps(cfg)})
    before = f.read_bytes()
    attempts = []
    run = check.run_slicer

    def attempt(cmd, **kwargs):
        dest = check.Path(cmd[cmd.index("--outputdir") + 1])
        attempts.append(dest)
        result = run(cmd, **kwargs)
        if case == "missing_retry":
            if len(attempts) % 2:
                result.returncode = -11
            else:
                (dest / "plate_2.gcode").unlink()
        if case == "changed_during_slice":
            with zipfile.ZipFile(f, "a") as z:
                z.comment += b"changed"
        if case == "wrong_tool":
            plate = dest / "plate_1.gcode"
            plate.write_text(plate.read_text().replace("T1", "T2"))
        return result

    snapmaker.crashes = case == "crashed"
    monkeypatch.setattr(check, "run_slicer", attempt)
    capsys.readouterr()
    assert main(["verify", str(f), "--source", str(source), "--require-exact", "--json"]) == expected
    cli = json.loads(capsys.readouterr().out)
    if case == "changed_during_slice":
        f.write_bytes(before)
    mcp = json.loads(call("verify_files", {"paths": [str(f)], "source_path": str(source),
                                           "require_exact": True, "json_output": True}))
    assert mcp == cli and cli["exit_code"] == expected
    row = cli["files"][0]
    assert row["sha256"] == hashlib.sha256(before).hexdigest()
    assert row["source_sha256"] == hashlib.sha256(original).hexdigest()
    assert source.read_bytes() == original
    assert cli["passed"] == (expected == 0)
    if case == "original":
        assert row["audit"] == "passed" and row["slice"] == "original"
    if case == "changed_palette":
        assert row["audit"] == "failed" and not attempts
    else:
        assert len(set(attempts)) == len(attempts) == (4 if case in ("crashed", "missing_retry") else 2)
    if case == "missing_retry":
        assert "plate 2" in str(row["problems"]) and "no G-code" in str(row["problems"])
    if case == "changed_during_slice":
        assert "changed during verification" in str(row["problems"])
    else:
        assert f.read_bytes() == before
