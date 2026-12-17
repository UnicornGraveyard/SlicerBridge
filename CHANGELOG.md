# Changelog

## 0.6.0 (2026-12-05)

- A plate that prints in one filament passes the slice check beside a plate that prints in several. `--slice`
  (and `verify --slice`) held every plate to the project's filament count: a painted mask on plate 1 and a plain
  part on plate 2 failed with "plate 2: 3 filaments but the G-code changes tool {0: 2} -- the colors won't print",
  and the file wasn't written. Each plate is now held to the filaments its own objects print in: each part's own
  where a face is unpainted, every filament painted onto a face, and a modifier's where it names another. A plate
  that uses two or more and slices with one tool still fails. The Bambu Lab, OrcaSlicer-family and Snapmaker U1
  files share this check. It counts tools depositing material on layers outside the tower, ignoring Bambu
  diagnostic commands. Partial color coverage gets a preview warning. PrusaSlicer's has no such test.
- A Snapmaker U1 file names its filaments as Snapmaker Orca 2.4.2 does. 2.4.2 gave every U1 filament preset its
  nozzle: 2.4.1's `Generic ABS` is `Generic ABS @U1 0.4 nozzle`, and eleven more the U1 engine uses were renamed
  the same way. U1 files named the old ones, which 2.4.2 no longer has, and `scripts/u1_filaments.py` couldn't
  read them. The bundled values are 2.4.2's now. Two moved: Snapmaker PETG HF purges 15 mm³ onto the tower
  where it purged 50, and Generic PVA has a filament id. A U1 file an older SlicerBridge wrote, put back in, is
  read by its old names and written with the new ones.
- The Claude plugin starts its server the way Anthropic's directory now asks: `uv run --project
  ${CLAUDE_PLUGIN_ROOT} --frozen --isolated --no-dev --no-build --no-config --no-python-downloads
  ${CLAUDE_PLUGIN_ROOT}/server.py`, where it ran `uvx slicerbridge==<version> mcp`. The plugin's `uv.lock` is
  now what the launch installs: exact versions, PyPI hashes, wheels only. `plugin/server.py` starts the packaged
  server and does nothing else. The plugin needs Python 3.12 or newer already installed, since this launch won't
  download one. `scripts/release.py plugin` no longer edits `.mcp.json`, which names no version.
- On Windows, OrcaSlicer reads as the release it is. Its `orca-slicer.exe` is a launcher whose version resource
  says 2.0.0 in the 2.4.2 release, so `doctor` showed OrcaSlicer 2.4.2 as `found 2.0.0` with the older-than-tested
  warning, and its templates were stamped 2.0.0. The version now comes from `OrcaSlicer.dll` beside it, whose
  curl user agent names the release (`OrcaSlicer/2.4.2`), and from the .exe only when the DLL doesn't say. The
  OrcaSlicer-family templates rebuild once on Windows. Bambu Studio, PrusaSlicer and Snapmaker Orca read as before.
- The Snapmaker U1's prime tower is placed at the size Snapmaker Orca prints it. Snapmaker Orca builds the U1's
  tower about square from the purge it holds, whatever `prime_tower_width` says, and the U1 engine had placed it
  as 30 x 40 mm: SoftMaw's (4 colors, 204 mm of model across the 270 mm bed) printed 47 x 56 mm inside its brim
  and ran 6 mm off the bed, so Snapmaker Orca's app called the tower's spot invalid and wouldn't slice. With the
  tall print's wider brim and spacing it ran 21 mm off. The size is measured now (`checks/u1.py`
  `tower_footprint()`, seven slices in Snapmaker Orca 2.4.1, never short), and the U1's file is placed by the
  orca engine's own placement: the tower in the strip beside the model, or where the model's outline leaves
  room, with the room a carried brim or skirt needs at the bed's edge. SoftMaw's tower lands in a corner the
  outline leaves free, 4 mm inside the bed. Checks 9 and 12 size the tower the same way.
- Check 13 fails a plate whose sliced prime tower runs off the bed. Snapmaker Orca's command line slices such a
  tower and exits 0, so `--slice` had passed the file above. OrcaSlicer's does too.
- A prime tower placed by the model's outline keeps 7 mm between its brim and the bed's edge, where it kept 2.
  A tower prints a few millimetres wider than its estimate: SoftMaw's QIDI Q2 tower, estimated 49 mm, printed
  53, and its brim ran 2 mm off the bed. An automatic brim on the model had kept towers 7 mm in until now, so
  this showed only once a file had no brim or skirt.
- The infill anchor is carried to every printer. Bambu Studio names it `sparse_infill_anchor_max` and
  `sparse_infill_anchor`, OrcaSlicer `infill_anchor_max` and `infill_anchor`. Carried by name, a 5 mm anchor
  reached only the Bambu printers: the OrcaSlicer-family and U1 files kept their printer's 20 or 40 mm and the
  Prusa files 12. It's carried under the target's name now, and an OrcaSlicer project's the other way.
- An automatic brim Bambu Studio leaves out is `no_brim` in the OrcaSlicer-family and U1 files. Bambu Studio
  prints no automatic brim on an object with supports, where OrcaSlicer 2.4.2 and Snapmaker Orca 2.4.1 print all
  of it: SoftMaw printed none in Bambu Studio 2.8.2 and 11 mm in both, into the bed's edge. Each object's is
  worked out as the Prusa files' already is. The whole project gets `no_brim` when that's every object, else the
  object alone; one Bambu Studio does brim keeps `auto_brim`, which the target works out the same way. Only for
  a Bambu printer's project: another slicer's automatic brim is its own.
- A Prusa file's automatic brim is worked out per object. Bambu Studio sizes its automatic brim for each object
  and leaves `brim_width` unused. PrusaSlicer has no automatic brim, and since 0.4.0 the unused width was carried
  as a fixed brim on every object: 5 mm on Shamus Wakewatcher where OrcaSlicer prints about 6.6 mm, and 5 mm on
  a squat model that gets none. A project-wide automatic brim now reaches every object that sets no brim type of
  its own, and the unused width isn't carried. A brim of a set width is still carried at that width.
- `slicerbridge despeckle` (and the MCP server's `despeckle_paint`) cleans a painted model's paint. Every
  same-color island under 1 mm² (`--min-area`) takes the color of the neighbor it shares the longest edge with,
  and the result goes to a new file, `<model> - despeckled.3mf`. A model painted from a textured OBJ carries
  thousands of these specks: texture edges rounded to the nearest filament. A slice plane that cuts one prints a
  single layer of its color. On a 1.6 million triangle model with 3,802 islands it recolored 24,439 triangles
  (1.5%, 687 mm²) in 9 seconds. The script it grew from recolors the same triangles but 18, and cut that model's
  visible one-layer color patches in Bambu Studio 2.9.1's command line from 449 to 203, those from stray paint
  from 200 to 6 (2026-11-17). Each triangle counts as the color over most of its area, an unpainted one as its
  part's filament. An edge to another island counts a hundredth, so specks go to the big regions around them.
  Only the recolored triangles change, each to one unsplit leaf of its new color: every other byte of the model,
  and every other entry of the 3MF, stays as it was. A filament left painted nowhere is named. Thin streaks
  painted on purpose lose fragments under the threshold: lower it to keep them. Reads Bambu Studio's and its
  forks' `paint_color` and PrusaSlicer's `mmu_segmentation`.

## 0.5.0 (2026-11-10)

- A Prusa printer's profiles are rebuilt when PrusaSlicer is updated, as the Bambu and OrcaSlicer-family
  templates are when their slicer is: they record the PrusaSlicer that saved them. PrusaSlicer 2.9.7 added
  `used_filament_compensation`, which profiles 2.9.6 saved don't have, so the Prusa files left it out (found by
  the slicer tests before releasing 0.5.0). Profiles saved before this don't say which PrusaSlicer saved them,
  and are rebuilt once.
- The designer's settings that weren't carried are named, on one line: ones the printer's slicer has no such
  setting for, and ones Bambu Studio keeps per nozzle where the printer keeps one value. The Bambu,
  OrcaSlicer-family and U1 files had left them out without a word; the Prusa files already said.
- Check 13 slices once more a plate whose slice prints its filaments on the first layer and only one of them on
  every layer above it, without a tool change. Bambu Studio 2.9.1's command line once sliced a four-filament
  X2D file so, printing all four parts in one filament from layer 2 up, and changed tools 375 or 437 times on the
  same file the next four times; check 13 had asked only that two tools be used. A second slice that changes
  tools is the one checked, with a warning; the same again is a warning to look in the slicer, since a model
  whose other colors are only on its first layer reads the same way.
- Bambu Lab files carry each printer's own start, end, filament-change and layer-change G-code again. Bambu
  Studio 2.9.1 moved them out of its printer presets into template files the preset `include`s, and the template
  build followed only `inherits`: every Bambu template built with 2.9.1 got the command line's generic fallback
  (a 577-character start G-code, the same on an A1 and an X1C, where the X1C's own is 20,669), and the
  two-nozzle printers' filaments lacked their per-nozzle values. Presets are flattened with their includes now,
  and templates built the old way are rebuilt (`templates.FORMAT`). Bambu files converted with Bambu Studio
  2.9.1 before this should be converted again. With them, a filament whose preset keeps a setting per nozzle
  variant (the H2D's Generic TPU) sits beside one that keeps a single value for all its variants (its PLA):
  that single value now goes on each of its variants, as Bambu Studio lines them up, where PLA and TPU made
  five entries for seven variants and check 12 refused the file.
- Every main filament type converts: PCTG, ASA, PC, PA (nylon), PLA-CF, PETG-CF, PA-CF, HIPS, PVA and BVOH, with
  PLA, PETG, ABS and both TPUs (`printers.MAIN_TYPES`). Each prints on the printer's own preset of that type,
  wherever its slicer has one: every Bambu printer has them all but the A1 mini, which has no ABS, ASA, PC or
  nylon. A type a printer has no preset for is refused, with which filament and why; a type never prints as
  another. Converted and sliced in each printer's own slicer, test models of PLA beside three other types,
  one part each, covered every type on every printer: 114 models on the 30 Bambu and OrcaSlicer-family printers
  and the U1, and in the G-code each tool laid its model only in its own part, at its own preset's temperature
  (2026-11-08). `slicerbridge printers` (and the MCP server's `list_printers`) lists each printer's types.
- The Prusa printers respect each filament's type too, where they took PLA only (any other type was refused).
  Each tool gets PrusaSlicer's preset for its own type: Prusa's own (Prusament, Prusa ABS) where the printer has
  one, else Generic. The XL takes PLA, PETG, ABS, ASA, PC, PETG-CF, PA-CF, HIPS and TPU; the Core One INDX PLA,
  PETG, ABS, ASA, PC, PETG-CF, PVA and TPU; the MMU3 PLA, PETG, ABS, ASA and PC (`printers.PRUSA_PRINTERS`). A
  type a printer has no preset for is refused, with which filament and why: PrusaSlicer has no Prusa or Generic
  PCTG, nylon (PA), PLA-CF or BVOH preset for any of them (filament makers' own, on some), none for Bambu's TPU
  for AMS, and no flex at all for the MMU3. PrusaSlicer saves a profile per printer and type, each checked to be that type
  (`filament_type`, and `filament_abrasive` for the carbon-fibre ones, which PrusaSlicer types as their base),
  and a file's tools take their filament settings from their type's profile, entry by entry, as PrusaSlicer
  itself puts them together for a preset per tool. Profiles built before are rebuilt. Check 12 holds each
  tool to its type's preset, and check 9 to PrusaSlicer reading each tool's filament as the file has it.
  PrusaSlicer slices any of them together, without a warning: the output says when the MMU3's filaments print
  at different temperatures through its one nozzle (PrusaSlicer sets each one's at its change and doesn't wait
  for it), and when filaments want bed temperatures more than 15 C apart, since PrusaSlicer heats the one bed
  for the first filament each layer prints. Converted and sliced in PrusaSlicer 2.9.6 (Prusa bundle 2.5.13), 33
  test models of PLA beside each other type, and beside as many as the tools hold, one 20 mm part each, covered
  every type on all four printers: in the G-code each tool laid its model only in its own part, all of it at its
  own preset's temperature, and each file's filament settings were the ones PrusaSlicer saves for those presets,
  key for key (2026-11-08).
- The U1 gets Snapmaker Orca's own U1 preset for each of those types but HIPS, which it has none for, with its
  values. A type it has no preset for is refused: it had printed as PLA, at PLA's temperature.
- When a printer's slicer won't print two of a model's filaments together until a preference allows it, the
  output names the preference. OrcaSlicer holds each filament's temperature to every other's recommended range on
  a printer whose filaments share one nozzle, so a PLA and PETG model on a K2 Plus or Kobra 3 didn't slice
  ("Selected nozzle temperatures are incompatible") until Preferences > Control > Slicing > Remove mixed
  temperature restriction is on. Snapmaker Orca won't mix a high-temperature type (ABS, ASA, PC, PA) with a low
  one (PLA, TPU, PVA) on the U1. Check 13 slices such a file with the preference on, as its downloader will: with
  `--allow-mix-temp`, or, for Snapmaker Orca, whose command line has no such switch, on a copy with the
  high-temperature types named PETG at the file's own temperatures.
- A preset printing outside its own recommended temperature range isn't used: Anycubic's Kobra X presets print
  ABS, ASA and PVA at 205 C, their PLA's temperature, so ABS is refused for the Kobra X now (it printed at 205 C).
  A type whose template can't be built is refused for that printer, and every other type still converts; only
  PLA failing fails the printer. A slicer command line that hangs or crashes saving a template gets one more
  try, and a second keeps nothing, so the next run builds it again: four Bambu Studio command lines at once
  beside its open app now and then never finished.
- TPU converts. Bambu's two TPUs stay apart: plain TPU (`TPU`, soft) gets every Bambu printer's Generic TPU, and
  Bambu's TPU for AMS (`TPU-AMS`, about 68D) its Generic TPU for AMS; a plain TPU never becomes TPU for AMS. The
  output says to load soft TPU by hand on the external spool, since an AMS can't feed it. On the H2D, H2D Pro,
  H2C and X2D, which print plain TPU on one nozzle only, it's mapped to that nozzle, in the project and on each
  plate, so a plate mapped by hand keeps it printable. Every OrcaSlicer-family
  printer but the Creator 5 and 5 Pro gets its maker's own TPU preset; TPU for AMS, which none has a preset for,
  is refused there with why. Sliced in each printer's own slicer, a test model with a TPU band as its own part
  laid the TPU only in the band, at its preset's temperature, on all 11 Bambu printers, 17 OrcaSlicer-family
  printers and the U1 (2026-11-07).
- The U1 gives an extruder printing TPU, TPU for AMS, PETG, PETG HF or ABS that U1 preset's own values, from
  Snapmaker Orca 2.4.1's profiles through each preset's inherits chain (`data/u1/filaments.json`, written by
  `scripts/u1_filaments.py`), not only its name. The other values had stayed the template's PLA: a TPU printed at
  220 C and 15 mm^3/s where Snapmaker's TPU 95A HF says 230 and 9. Plain PETG had printed as PLA. A U1 project's
  own presets keep their values.
- A Bambu printer's walls and infill no longer all print in filament 1 when the project came from Snapmaker Orca
  or another OrcaSlicer fork. Their project-wide wall, sparse and solid infill filament default to 1, where each
  part's own filament wins; Bambu Studio 2.9's default is 0, and a 1 puts every part's walls and infill in
  filament 1. Carried, it printed a TPU band in PLA without a word. They're carried now only where the project
  marks them as the designer's.
- The H3C names a hotend per filament for Bambu Studio (`Standard#2` for two), up to its stock rack's eight
  Standard: told it had one, Bambu Studio printed a PLA and TPU project from one hotend and purged 8.2 g of TPU
  for a 2.1 g part. `filament_map_2`, `filament_nozzle_map` and `filament_volume_map` get one entry per filament.
- A model whose colors are its parts' or objects' own filaments, with no paint, passes check 4 on every printer.
  Check 12 takes a Bambu filament with more nozzle variants than another (the H2D's Generic TPU has four, its PLA
  one). The U1's audit checks each extruder prints its source slot's kind of filament (check 3b).
- The Bambu Lab H3C (`h3c`, nine toolheads), from Bambu Studio's own presets. 35 printers in all.
- A two-nozzle Bambu printer (H2D, H2D Pro, H2C, X2D) gets room for the bigger prime tower it builds when the
  slicer puts the colors on both nozzles, 1.6 times one nozzle's. StoneBrow's X2D tower had been placed for
  45.5 x 43 mm, printed 55.2 x 52.4, and its 10 mm brim ran 4 mm off the bed, so Bambu Studio refused the file
  ("G-code outside of the printable area").
- With supports on, a model on a two-nozzle printer is kept 6 mm farther from the edge one nozzle can't reach
  past, so support spreading 9 mm past its box stays 2 mm inside. The bed's edge clips support, but one nozzle's
  limit doesn't: StoneBrow's ran into the strip the H2D's and X2D's other nozzle can't reach, and Bambu Studio
  refused the files ("G-code in unprintable area of multi-extruder printers").
- Check 14, and the heavier tower step the engine tries at a tower's spot after placing it, keep the tower's brim
  2 mm from the bed's edge, as placement does. StoneBrow's X2D had been given a 10 mm brim estimated to reach the
  front edge exactly.
- A Prusa file whose wipe tower finds no spot clear of the model says so: PrusaSlicer stops slicing it with a
  wipe tower/model path conflict (Gatefang on the MMU3, found testing 0.4.3). The engine worked this out and
  then dropped it, so only a tall print got a warning. The file is still written, as the OrcaSlicer printers'
  are: moving the tower or scaling the model is the downloader's to do in PrusaSlicer.

## 0.4.3 (2026-11-05)

- Each printer's label, colors, vendor, engine and slicer come from one record (`printers.PrinterInfo`), not
  three tables that each listed every engine. Nothing a user sees changes (ADR-0001).
- CI runs the prusa engine's write path and its checks for all four Prusa printers, with made-up profiles in
  place of the ones PrusaSlicer builds (ADR-0001).
- Each Prusa file records how it was made in its zip comment, after the `SlicerBridge` stamp: the source plate,
  the slot-to-tool mapping (`--map` can change it), and whether the model fit the bed and was turned.
  PrusaSlicer never reads a zip comment; it's for `verify` to re-check the file.
- `slicerbridge verify` (and the MCP server's `verify_files`) re-checks Prusa files, as it does the others,
  instead of saying to convert again. With `--source`, all of the prusa engine's checks run; without it, the ones
  the file alone can answer. PrusaSlicer loads the file (check 9) whenever it's installed, as converting does. A
  file written before 0.4.3 is checked with the usual mapping, with a warning, or with `verify --map`
  (ADR-0001).

## 0.4.2 (2026-10-30)

- The MCP server's read-only tools state all four behaviour hints (not destructive, idempotent, as well as
  read-only and closed to the network), as `convert_model` already did. A client may read a missing hint as its
  default, and some directories refuse a tool that leaves one out.
- A tall print rebuilt at a heavier tower than placement found room for kept the 3 mm brim placement squeezed an
  auto-brim tower to, not the heavier tower's 10 mm, so check 14 refused a printable file (and took back that
  printer's earlier file). It keeps the 10 mm.
- The checks cached each source's paint and sizes, and each printer's template, by path alone. The MCP server
  runs as one process for hours, so a source saved again, or a template rebuilt after a slicer update, was
  checked against its old self and a correct file could fail. The caches now see a changed file.
- A Snapmaker U1 file that fails partway through being written leaves no `partial - …` file behind, and takes
  back SlicerBridge's earlier file for it, as the other engines do.
- The stray `uv.lock` at the repository's root is gone: nothing used it. The plugin's own lock stays.
- Snapmaker Orca 2.4.1's command line slices Gatefang's U1 file, which 2.4.0's crashed on (exit -11) and
  still does. The docs say so.
- A setting Snapmaker Orca won't load is found anywhere in its log, not only in the last six lines check 13
  shows, so the U1's file is written again with the template's value instead of refused. Check 13's result is
  kept as what happened (exit status, crash, refused settings, each plate's G-code facts) and worded only when
  it's printed.
- A Prusa printer that is refused or fails partway takes back SlicerBridge's earlier files for it and leaves no
  `partial - …` file, and an OrcaSlicer-family printer that fails partway leaves no `partial - …` file either.
  The three engines land a file, move one they didn't write to `_previous/`, and take back their own with one
  module (`output.py`), where each had its own copy.
- The U1's file is read back in Snapmaker Orca whenever it's installed, not only with `--slice`: it loads the
  U1 template's cube with the file's settings and saves it again (about 2 seconds), and a carried setting it
  won't load keeps the template's value. One the file can't do without (the template's, the tall tower's) is a
  refusal. The three engines read what a slicer says it won't load with one helper (`refused_settings`).
- The U1's file takes a sliced source's palette from its project settings, as the other engines and the checks
  do, not from `slice_info.config`, which lists the colors as they were when it was sliced.
- [The checks](docs/checks.md#what-the-checks-share-with-the-engines) say which of them share the engine's
  tower geometry: check 13, slicing the file, is the one that measures the tower independently. CI now runs the
  orca engine's write path, read-back and tall-tower rebuild, with a stand-in for OrcaSlicer.

## 0.4.1 (2026-10-29)

- SlicerBridge describes itself as a Rosetta Stone for multicolor 3MF files, in the README, the plugin, the
  marketplace, the MCP Registry entry and the package summary. The README and docs cover what 0.4.0 added: the
  tall-print tower, your print settings, and slicing the U1's file in Snapmaker Orca. The marketplace entry
  said 30 printers; there are 34.

## 0.4.0 (2026-10-29)

- Snapmaker U1: `--slice` slices its file in Snapmaker Orca, as the other printers' are sliced in theirs (check
  13), and a file that won't slice isn't written. On a Mac with Homebrew a missing Snapmaker Orca is installed
  (`brew install --cask snapmaker-orca`); without it the file is written unsliced, with a warning.
  `SLICERBRIDGE_SNAPMAKER_ORCA` says where it is. `verify --slice` slices U1 files too. A crash in Snapmaker
  Orca's command line (2.4.0's crashed on Gatefang, which its app slices) keeps the file, with a warning to
  slice it in the app; a file it refuses is still not written.
- A slice says the slicer's time and grams, and the prime tower's share of the filament laid.
- Snapmaker U1: a carried setting at -1 (Bambu Studio's auto) keeps the template's value where the template has
  one of its own: some Snapmaker Orca versions won't load the file otherwise ("raft_first_layer_expansion: -1 not
  in range", "tree_support_wall_count: -1 not in range" on Gatefang). With `--slice`, any other carried setting
  Snapmaker Orca won't load keeps the template's too, and the file is sliced again. The output names them.
- Every printer that prints a prime tower gets the U1's tall-print tower below, in its slicer's names
  ([tall.py](slicerbridge/tall.py)): Bambu Studio's `prime_tower_*`, OrcaSlicer's `wipe_tower_*`, and on the
  Prusa MMU3 and XL a 10 mm wipe tower brim and 150% purge spacing (PrusaSlicer's tower has no ribs or speed).
  The settings are minimums: a printer's own heavier tower stays. The Bambu and OrcaSlicer-family files read
  them back through their slicer like the carried print settings, and check 14 fails a tall file on the light
  tower. A tower footprint counts longer or wider ribs, so the room kept for it grows with them.
- A tall file gets the heaviest tower its plates have room for: the whole heavier tower; else the brim, spacing
  and speed on the printer's own ribs (the longer ribs reach furthest); else the slower tower alone, with a
  warning.
- Snapmaker U1: a plate taller than 100 mm gets a heavier prime tower (brim 10 mm, extra rib length 20 mm, rib
  width 12 mm, purge spacing 150%, tower speed 60 mm/s), placed and checked for room with that wider base. Where
  the tower's strip can't hold it, the file gets only the slower tower and a warning to slice it in Snapmaker
  Orca and look. The output says which tower a file got. U1 users lost Gatefang's tower (200 mm tall) around
  layer 665 on the template's. Ported from the tall-print rule in the Unicorn Graveyard U1 converter.
- U1 check 12: a tall file on the light tower fails. The tower-room test (placement, and check 9's warning)
  counts the rib wall's reach as well as the brim, so a few short files may now get the tight-tower warning.
- On a Mac with Homebrew, a missing OrcaSlicer is installed when it's first needed (`brew install --cask
  orcaslicer`), instead of skipping every printer it writes. Not while `SLICERBRIDGE_ORCASLICER` names a path;
  then the message says to install it there or unset the variable. `doctor` says how to install a missing slicer.
- Your print settings reach every file, not the printer's defaults. Settings were carried only if the project
  marked them as changed, and Bambu Studio marks nothing for a process preset with no system parent (detached,
  imported, or from a MakerWorld profile), so supports, brim, ironing and the like came out as each printer's
  default. Now every setting that shapes the print (layers, walls and shells, infill, surface patterns, seams,
  supports and rafts, brim and skirt, ironing, fuzzy skin) is carried whatever the project marks; speeds,
  accelerations and line widths still only when marked. The Snapmaker U1 file carried none of them, only the
  template's: it carries them now, and prints supports whenever the source does. A carried value PrusaSlicer
  won't load (Bambu's -1 for "auto" raft expansion, say) keeps the Prusa profile's, and the output says so,
  instead of failing the file. A Bambu value OrcaSlicer names differently (ironing pattern `zig-zag`, its
  `rectilinear`) is carried under OrcaSlicer's name instead of falling back to the printer's.
- A printer setting OrcaSlicer reads back only respaced (the ZR Ultra S's thumbnails, `48x48/PNG, 300x300/PNG`)
  is written its way, instead of skipping the printer as a bug in compose().
- Four more printers that change nozzles or toolheads: the Bambu Lab X2D and H2D Pro (two nozzles, written by
  Bambu Studio), and the Flashforge Creator 5 Pro and WonderMaker ZR Ultra S (four toolheads, written by
  OrcaSlicer). 34 printers in all. On Windows, OrcaSlicer 2.4.2's command line crashes opening any
  4-toolhead project, so the Creator 5, the 5 Pro and the ZR Ultra S are written on a Mac.

## 0.3.1 (2026-10-27)

- `convert --suffix "My Shop"` (and the MCP tool's `suffix`) names files `<name> - <printer> - My Shop.3mf`:
  model, printer, maker. `verify`, `brand-check` and converting a file again read the printer from either
  form, and a file's default name is what comes before its printer.

## 0.3.0 (2026-10-27)

- The Claude plugin ships a `uv.lock` beside its `uvx slicerbridge==<version>` launcher: SlicerBridge and every
  package it needs at exact PyPI versions with their hashes, which Anthropic's directory checks for its Verified
  badge.
- After each release, `python scripts/release.py plugin <version>` moves the plugin to it and relocks, so the
  plugin only ever names a version that's on PyPI.
- The plugin has an icon: the Unicorn Graveyard logo, which isn't covered by the GPL.
- Windows works ([docs/install.md](docs/install.md#windows)): the slicers are found in their installers' usual
  folders and each one's version is read from its `.exe`; the CLI hands the slicers absolute paths and writes
  UTF-8; every text file and slicer log is read as UTF-8 (a profile with an accented byte, like OrcaSlicer's
  Kobra X, was skipped as missing); and a slicer crash there is recognized and retried, as on macOS. CI runs the
  tests and the plugin on Windows too.
- A model name or prefix with `< > : " / \ | ? *` is written with `-` in their place, so its files open on
  Windows wherever they were made.
- One printer failing (a slicer that hangs or crashes, a bug) no longer ends the run: that printer fails and the
  rest of its brand, and the other engines, still get their files.
- The prime tower goes where the printer can print it: where every nozzle of an H2D or H2C reaches; sized as
  the slicers print it (Bambu Studio's square rib-walled towers, auto brims, flush towers, walls); unturned; clear
  of exclusion areas and of the skirt's reach. When no strip beside the model's box holds it, it goes where the
  model's outline from above leaves room, and a crowded auto brim drops to 3 mm. A tower on the outline, not
  just in the box, fails the check.
- The slice check reports Bambu Studio's reason from `result.json`, and a tower conflict or an unprintable-area
  exit slices a scaled copy, as a model bigger than the bed does, with a warning.

## 0.2.0 (2026-10-26)

- On PyPI: `pipx install slicerbridge`, or `uvx slicerbridge` without installing.
- A Claude plugin (`plugin/`): the MCP server plus a skill that teaches Claude the workflow, with settings for
  where each slicer is installed. Install it with `/plugin marketplace add UnicornGraveyard/SlicerBridge`.
- In the MCP Registry as `io.github.UnicornGraveyard/slicerbridge`.
- `slicerbridge mcp` starts the MCP server; the MCP SDK is now a regular dependency (`slicerbridge[mcp]`
  still installs).
- Releases are a tag: `.github/workflows/release.yml` publishes to PyPI, then the MCP Registry, then GitHub.

## 0.1.1 (2026-10-26)

- Any to any: projects saved by OrcaSlicer, QIDI Studio, Anycubic Slicer Next, ElegooSlicer and Flash Studio are
  tested as input, as are SlicerBridge's own files. The docs no longer say "Bambu Studio" for the input.
- Fixed: a project saved by QIDI Studio or Anycubic Slicer Next made a U1 file without a version stamp, which
  its checks then refused.
- A PrusaSlicer project or a mesh-only 3MF is refused with what to do, instead of an error.
- Converting a file SlicerBridge wrote names the model without the printer ("Cube", not "Cube - QIDI Q2").

## 0.1.0 (2026-10-26)

First public release.

- 30 printers through three engines: Bambu Lab and the OrcaSlicer family (Creality, Elegoo, Anycubic,
  Flashforge, QIDI), Prusa (MMU3, XL, Core One INDX), and the Snapmaker U1.
- `slicerbridge` CLI: `convert`, `inspect`, `printers`, `verify`, `brand-check`, `templates`, `doctor`.
- Every file audited before it's written; optional slicing in the printer's slicer and in its maker's own slicer.
- Files written so each maker's own slicer reads them as OrcaSlicer does: line widths in mm (QIDI Studio), an
  exclusion area Anycubic Slicer Next reads the same way (Kobra 3), the Kobra X's ACE block guarded.
- `slicerbridge-mcp`: a local MCP server over the same commands.
