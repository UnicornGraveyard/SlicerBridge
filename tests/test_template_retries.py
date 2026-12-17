"""A timed-out or crashed template export can still leave a plausible 3MF."""
import json
import subprocess
import zipfile
from pathlib import Path

import pytest

from slicerbridge import printers, templates


@pytest.mark.parametrize("first", ["timeout", "crash"])
@pytest.mark.parametrize("second", ["missing", "empty", "fresh", "timeout"])
def test_template_retry_requires_its_own_export(tmp_path, monkeypatch, first, second):
    printer = printers.PRINTERS["h3c"]
    slicer = printers.Slicer("Bambu Studio", tmp_path / "BambuStudio.app")
    name = printer.filaments["PLA"]
    (tmp_path / "out").mkdir()
    monkeypatch.setattr(templates, "_for_cli", lambda *a: tmp_path / "pla.json")
    monkeypatch.setattr(templates, "_flat_for_cli", lambda *a: {})
    destinations = []

    def run(cmd, timeout, cwd=None):
        out = Path(cmd[cmd.index("--outputdir") + 1]) / "PLA.3mf"
        destinations.append(out)
        action = first if len(destinations) == 1 else second
        if action == "empty":
            out.write_bytes(b"")
        elif action != "missing":
            with zipfile.ZipFile(out, "w") as z:
                z.writestr("Metadata/project_settings.config", json.dumps({
                    "printer_settings_id": printer.machine, "print_settings_id": printer.process,
                    "filament_settings_id": [name], "attempt": len(destinations)}))
        if action == "timeout":
            raise subprocess.TimeoutExpired(cmd, timeout)
        return subprocess.CompletedProcess(cmd, -11 if action == "crash" else 0, "", "")

    monkeypatch.setattr(templates, "run_slicer", run)

    def export():
        return templates._one_template(slicer, printer, "PLA", name, {("filament", name): True},
                                       tmp_path / "machine", tmp_path / "process", {}, {}, tmp_path)

    if second == "fresh":
        why, (_, path) = export()
        assert not why and templates._settings_of(path)["attempt"] == 2
    else:
        message = "window restoration" if second == "timeout" else "no fresh"
        with pytest.raises(templates._Stalled, match=message):
            export()
    assert len(set(destinations)) == 2
