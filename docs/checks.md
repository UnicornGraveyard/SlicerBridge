# The checks

Every file passes these before it's written. The paint decoder the checks use is written from the format,
separately from the conversion code, so the conversion never checks its own paint. Not all of it is
independent, though: [what the checks share with the engines](#what-the-checks-share-with-the-engines).

## orca engine (Bambu Lab and OrcaSlicer-family printers)

1. Not a white blob: the palette isn't all white.
2. Printer: the printer and print presets are that printer's.
3. Colors: one filament per used slot, no more than the printer holds, each the printer's preset for its type,
   and of the source slot's type (an ASA stays an ASA, and plain TPU never becomes TPU for AMS).
4. Paint present, or parts and objects in at least two filaments: a TPU band as its own part has no paint.
5. Palette: filament k is the color of the k-th used source slot.
6. Every paint state and extruder number is a filament the file has, and the part/object extruders are the
   source's, mapped.
7. Painted faces in == out.
8. Paint leaves per filament in == out after the mapping: the colors are on the right filaments.
9. On the bed: every printed vertex inside its own plate and under the max height, clear of exclusion areas. A
   model bigger than the bed gets a warning with the scale that fits; a prime tower that may touch the model or
   the bed's edge gets a warning too.
10. Version stamp: the slicer's own, from the printer's template.
11. Size unchanged: each plate measures as in the source, to 0.01 mm.
12. Settings complete: every per-filament setting has one value per filament (or, on a Bambu printer with
    nozzle variants, one per variant its preset has: the H2D's Generic TPU has four), the flush matrix is K x K per
    nozzle, the bed type is the one the slicer's app picks, and Bambu's slice leftovers are gone. And it reads
    the same in the brands' own slicers ([brand-slicers.md](brand-slicers.md)): line widths in mm, an exclusion
    area both readings agree on, the Kobra X's ACE block guarded.

With `--slice` (or `slicerbridge verify --slice`):

13. The printer's slicer slices every plate; every color change is a tool change the printer makes itself (no
    `PAUSE`, no `M600`); the prime tower it actually printed stays clear of the model and on the bed. A plate bigger than the
    bed is sliced as a scaled copy, the way a downloader would print it. A slice still running after 20 minutes
    is a failure, and a slicer crash gets one more try. Filaments the slicer won't print together until a
    preference allows it (their temperatures too far apart) get a warning naming the preference, and are sliced
    the way the downloader will, with it on: `--allow-mix-temp` for OrcaSlicer and Bambu Studio, and for Snapmaker
    Orca, whose command line has no such switch, a copy with the high-temperature types named PETG, at the file's
    own temperatures. A slice whose filaments all print on the first layer, and only one of them on every layer
    above it, without a tool change, is sliced once more: Bambu Studio 2.9.1's command line once sliced an X2D
    file so, and changed tools hundreds of times on the same file the next four times. If the second slice
    changes tools, it's the one checked, with a warning; if it does the same, a warning to look in the slicer,
    since a model whose other colors are only on its first layer reads the same way. The result says the
    slicer's time and grams, and what share of the filament laid goes into the prime tower.

And whatever the source:

14. A plate taller than 100 mm carries at least the heavier prime tower tall prints get
    ([tall.py](../slicerbridge/tall.py)), in the slicer's own names: brim 10 mm, extra rib length 20 mm, rib
    width 12 mm, purge spacing 150%, tower speed 60 mm/s at most. Where that wider base wouldn't fit at the
    file's tower spot (it would touch the model or leave the bed), the brim, spacing and speed are required on
    the file's own ribs; where that wouldn't fit either, only the slower tower, with a warning. The minimums are
    written out in the check, not taken from the engine.

## u1 engine (Snapmaker U1)

1. Not a white blob (unsliced Bambu projects tricked earlier converters into 4 white filaments).
2. The printer is the U1. 3. At most 4 filaments. 4. Paint present, or parts in at least two filaments.
3b. Each extruder prints its source slot's kind of filament: an ASA stays an ASA, a TPU a TPU (TPU for AMS
    prints as one), PETG and PETG HF are PETG. The engine refuses a type the U1 has no preset for (HIPS), so a
    file from 0.4.3 or older that printed one as PLA fails here.
5-8. Palette, extruder numbers, painted faces and paint leaves per filament, as above.
9. Every printed vertex on its own U1 plate and under the max height. A prime tower whose base may touch the
   model's bounding box gets a warning. The base is the tower at the size Snapmaker Orca prints it, with its brim:
   about square, from the purge it holds, whatever width is set (`tower_footprint()`, measured on seven slices).
10. The version stamp is the U1 template's. 11. Size unchanged.
12. A plate taller than 100 mm carries at least the heavier prime tower the engine gives tall prints: brim
    10 mm, extra rib length 20 mm, rib width 12 mm, purge spacing 150%, tower speed 60 mm/s at most, rib wall.
    Where that wider base wouldn't fit at the file's tower spot (it would touch the model or leave the bed), the
    brim, spacing and speed are required on the file's own ribs; where that wouldn't fit either, only the slower
    tower, with a warning to slice it in Snapmaker Orca and look. The minimums are written
    out in the check, not taken from the engine.

Whenever Snapmaker Orca is installed, sliced or not, the file's settings are read back in it first, on the template's
cube: a carried setting it won't load keeps the template's, and one of the template's or the tall tower's
it won't load fails the file.

With `--slice`, check 13 as above, in Snapmaker Orca. Its command line refuses every project as newer than itself,
its own included, so it's given `--allow-newer-file`. Without Snapmaker Orca the file is still written, unsliced,
with a warning. So is a file its command line crashes on, twice: its app slices files the command line crashes on
(Snapmaker Orca 2.4.0 on Gatefang, which 2.4.1 slices). A file it refuses is not written.

## prusa engine (Prusa printers)

Each per-plate PrusaSlicer project is checked for:

1. A single flat `3D/3dmodel.model`, as PrusaSlicer writes it.
2. All paint converted to PrusaSlicer's `mmu_segmentation`.
3. No more tools than the printer has, and the objects the plate should hold.
4. Painted faces in == out.
5. Paint leaves per tool in == out after the mapping.
6. Modifier and negative parts kept, as PrusaSlicer's volume types.
7. The config's filament colors are the mapped palette.
8. On the bed, clear of its edges.
9. PrusaSlicer loads it (`--info`), and reads each used tool's filament (preset, type, temperatures) as the file
   has it.
10. With `--slice`, PrusaSlicer slices it.
11. Size unchanged.
12. Each used tool's filament is its type's preset for the printer, typed as that type (`filament_type`, and
    `filament_abrasive` for a carbon-fibre one): a type never prints as another. A temperature other than its
    preset's in the cached profile is a warning: a file converted with an older Prusa bundle.

A plate taller than 100 mm on a printer with a wipe tower (the MMU3, the XL) gets a 10 mm tower brim and 150%
purge spacing where every plate's tower finds a spot for the wider brim, and a warning where it doesn't.
PrusaSlicer's tower has no ribs or speed of its own.

`slicerbridge verify` runs the same checks on a file that's already written. Each Prusa file records, in its zip
comment after the `SlicerBridge` stamp, what only the conversion knew: the source plate, the slot-to-tool mapping
(`--map` can change it), and whether the model fit the bed and was turned. PrusaSlicer never reads a zip comment.
With `--source`, all of them run; without it, the ones that need only the file: 1, 2, 3 (the tool range), 7 (the
config PrusaSlicer reads, its tool count and printer), 8, 9 and 10 as above, and 12 with each tool's type the one
its preset stands for. A file written before 0.4.3 doesn't record its mapping: it's checked with the mapping a
conversion without `--map` would use, with a warning, or with `verify --map` for one converted with a map.

## What the checks share with the engines

The paint, palette, extruder, version and size checks (1 to 8, 10 to 12) read the file with the checks' own decoder
([checks/u1.py](../slicerbridge/checks/u1.py)), and their own reading of the plates.

Where the orca engine's prime tower stands is checked with the engine's own geometry. Check 9's tower warning and
check 14 size the tower and its brim with `tower_size()` and `tower_rect()`, the bed with `exclusion_rects()` and
`outline_reach()`: the functions the engine places the tower with, which live in
[checks/orca.py](../slicerbridge/checks/orca.py) and which the engine imports. The model's outline they test the
tower against is the engine's too: `_plate_outlines()` reads it with `engines.orca`'s `analyze()`, `Bed` and
`plate_origin()`. A mistake in that geometry would place a tower wrong and pass it.

Check 13 is the independent one: it slices the file and measures the tower the slicer actually printed, from the
G-code. It tests that tower against the model's bounding box from the checks' own reading of the plates, and only
where the printed tower lands inside that box does it ask the engine's outline whether the model is really there.
It tests the printed tower against the bed's edge too: Snapmaker Orca's command line slices a tower that runs
off the bed and exits 0, where its app won't slice the file.

The u1 engine places its tower as the orca engine does, with the same functions. The size it places is the U1's
own, `tower_footprint()` in [checks/u1.py](../slicerbridge/checks/u1.py), which checks 9 and 12 size the tower
with too, against the model's bounding box from their own reading of the plates. Check 13 slices it in Snapmaker
Orca. The prusa engine's
checks live in the engine itself, and `verify` runs them on a written file through the engine's `audit()`;
PrusaSlicer loading the file (9) and slicing it (10) are the independent ones.

### Source correspondence and purge data

For Bambu-format targets the two writers discard old plate G-code, checksums, slice JSON and links
to those files. Verification flags a stale entry or link. With `--source`, the paint check compares each
mesh path, object, triangle index, vertex references and ordered subdivision tree after slot mapping.
A different mesh layout prevents this comparison and fails the check. This test assumes the same mesh
ordering. It does not establish geometric equivalence after arbitrary remeshing.

Bambu Studio output needs a finite, nonnegative K × K purge matrix per block. A shared nozzle needs
a nonzero directional transition for its assigned filaments. Dedicated nozzles may have zero transitions.
Bambu Studio 02.09.02.65 accepts one common block and also accepts two H2C blocks with two multipliers.
Loading alone missed an invalid block count in the synthetic test, so the installed test slices it too.
Matching printer preset, nozzle diameters and volume types preserve each source block during slot compaction.
For different layouts the converter uses the larger source value in each direction or the template default
when the source lacks a matrix. These checks cannot determine physical hotend assignments or AMS state.
