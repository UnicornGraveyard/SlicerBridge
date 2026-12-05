# SlicerBridge for Claude

A Rosetta Stone for multicolor 3MF files.

Convert a multicolor 3MF project, saved by Bambu Studio, OrcaSlicer or a printer maker's own fork of either,
into a ready, checked file for each of 35 multicolor printers: Bambu Lab, Creality, Elegoo, Anycubic,
Flashforge, QIDI, WonderMaker, Prusa and the Snapmaker U1. Each file is named for its printer, keeps the colors where they
were painted, carries that printer's own settings and your print settings, keeps its size, and gets a
heavier prime tower when it's tall. A file that fails a check is never written.

This plugin gives Claude SlicerBridge's tools and a skill for using them: inspect a model, convert it for the
printers you name, re-check or slice the files, and slice them in each maker's own slicer. A second
skill cleans a painted model's paint specks, the cause of one-layer lines of stray color.

## Requirements

- macOS or Windows (Linux isn't tested yet)
- [uv](https://github.com/astral-sh/uv#installation), which runs the server
- Python 3.12 or newer, already installed. uv won't download one for the plugin.
- The slicers for the printers you want: OrcaSlicer 2.4.2 (Creality, Elegoo, Anycubic, Flashforge, QIDI,
  WonderMaker),
  Bambu Studio (Bambu Lab), PrusaSlicer (Prusa). The Snapmaker U1 needs none to convert; Snapmaker Orca
  slices its file when you ask.

SlicerBridge looks for each slicer in `/Applications`. If yours is elsewhere, set its location in the
plugin's settings: `/plugin`, select SlicerBridge, **Configure**. Leave a setting empty to use
`/Applications`.

## What it runs, reads and sends

- It starts its MCP server with `uv run`, from the plugin's own `server.py` and `uv.lock`. The lock pins the
  [slicerbridge](https://pypi.org/project/slicerbridge/) package and everything it needs to exact versions
  with their hashes. uv downloads exactly that set from PyPI the first time, as prebuilt wheels, and builds
  nothing on your computer. `server.py` only starts the packaged server.
- It runs the command lines of the slicers installed on your computer, to build each printer's settings and
  to slice files when you ask it to.
- It reads the 3MF files you name and writes the files it makes into the folder you name, or into `out/`
  beside the model. It keeps each printer's settings in `~/Library/Caches/SlicerBridge`.
- It sends nothing anywhere and collects nothing: no telemetry, no accounts, no uploads.

Source: [github.com/UnicornGraveyard/SlicerBridge](https://github.com/UnicornGraveyard/SlicerBridge).
Documentation: [docs](https://github.com/UnicornGraveyard/SlicerBridge/tree/main/docs).
Support: [issues](https://github.com/UnicornGraveyard/SlicerBridge/issues).
Privacy: [docs/privacy.md](https://github.com/UnicornGraveyard/SlicerBridge/blob/main/docs/privacy.md).
License: GPL v3 or later.
