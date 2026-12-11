# XOR-encoder-script

Generates the Litematica schematic of a **XOR encoder**: one row of observers per chest pattern, and
above each pattern the matching double chest, already filled so that a comparator reads the right signal.
Standard-library Python 3.8+ only, no dependency.

## Quick start

```
If you just want to use the script, just download xor_litematic_versionned.py
python xor_litematic_versioned.py 8 --version 1.21.8
```

This creates a **project folder** `8 bit XOR 1.21.8` in the current directory:

```
8 bit XOR 1.21.8/
├── 8 bit XOR - Encoder.csv      chest patterns (copied from this repository)
├── 8 bit XOR - Mapping.csv      original item codes -> chests (copied from this repository)
├── 8 bit XOR - Mapping.xlsx     the file you edit (pick one item per code, see below)
└── 8 bit XOR 1.21.8.litematic   the generated schematic
```

Run the **same command again**: the script finds the folder in the current directory and regenerates
the `.litematic` inside it, using the choices you saved in the `.xlsx`.

Want a second, independent 8-bit build for 1.21.8? Add `--new`:

```
python xor_litematic_versioned.py 8 --version 1.21.8 --new      # -> "8 bit XOR 1.21.8 (2)", then "(3)", ...
python xor_litematic_versioned.py 8 --version 1.21.8 --folder "8 bit XOR 1.21.8 (2)"   # work on that one
```

Without a flag the script always uses the first folder (`8 bit XOR 1.21.8`) and prints a note when other
folders exist for the same settings.

## Options

| Option | Effect |
|---|---|
| `<bits>` | 8, 9, 10 or 11 (reads `<bits> bit XOR - Encoder.csv` / `- Mapping.csv`) |
| `--version X` | Minecraft Java version (default `1.21.4`): selects the stack sizes (`items/<version>.json`) and the DataVersion written in the schematic |
| `--signal N` | target comparator signal strength (default `2`) |
| `--new` | always create a new project folder (`(2)`, `(3)`, ...) |
| `--folder NAME` | use (or create) this exact project folder |
| `--root DIR` | directory that contains the project folders (default: current directory) |
| `--refresh` | re-download the CSV files and item lists from GitHub and overwrite the CSV copies in the project folder (your `.xlsx` is never touched) |
| `--junk ITEM` | junk item (default `stone`), see below |
| `--junk-name NAME` | custom name of the junk item (default `dummies`, `""` = no renaming) |
| `--no-junk` | leave empty slots empty |

Defaults can also be changed in the constants at the top of the script (`MINECRAFT_VERSION`, `SIGNAL`,
`JUNK_ITEM`, `JUNK_NAME`, `EXTRA_STACK_SIZES`, ...).

## Choosing the items (`.xlsx` workbook)

The first time a project folder is created, the script also creates `<bits> bit XOR - Mapping.xlsx`:

- **Mapping** sheet, rows in code order (`00000001`, `00000010`, `00000011`, ...):
  column A = the item (**drop-down list** of item IDs, or type to filter), column B = the **binary code**
  of the row, which stays visible once the item is chosen, then the chests that hold the item.
- **Items** sheet: the item IDs of the chosen Minecraft version (with their stack size).

**An item that is already chosen is no longer offered** and cannot be typed again: the list comes from
column E of the *Items* sheet, recomputed with formulas from the items that are still absent from *Mapping*.
A duplicate that is pasted (pasting bypasses validation) turns red, and the script reports it too.
For a modded item, add its ID at the bottom of column A of the *Items* sheet. A cleared cell becomes a
placeholder again.

Save the file as `.xlsx`, then run the script again: the workbook is read **instead of the CSV**.
To put a filled mapping in the repository, export the *Mapping* sheet as CSV.

The workbook is never overwritten (not even by `--refresh`). Delete it to get a fresh one.

## What is generated

- **Observer patterns**: one row per chest, rows placed one behind the other (Z axis), bits along the
  X axis (most significant bit on the left, zero-padded on the left): `0` = `white_stained_glass`,
  `1` = `observer[facing=up]`.
- **No stacked 1s**: two consecutive rows never have a 1 in the same column. The script checks this on
  every run.

  ```
  0011        1100
  1100   OK   1000   not allowed (column 1: two 1s in a row)
  ```

- **Chests**: a double chest above each pattern. Every chosen item takes **one slot** per chest. The remaining
  slots **and** the codes that have no chosen item yet are filled with the **junk item**: `minecraft:stone`
  renamed **"dummies"** by default. A real stone chosen in the mapping stays a normal, unnamed stone, so the two
  can be told apart. Item counts (junk included) are tuned so that a comparator reads exactly the target
  signal (2 by default) and, when possible, removing one item from any slot drops it by one.
  If you remove the name (`--junk-name ""`) and also pick the same item in the mapping, the script warns you,
  because both would be identical.

Datasets provided: **8, 9, 10 and 11 bits**.

## Item lists per Minecraft version

`items/<version>.json` holds every item of a Java version grouped by stack size (`1`, `16`, `64`) plus
its DataVersion. Sources, in order of priority (see `tools/update_items.py`):

1. the community **Google Sheets** listed in `tools/sheets.json` (version -> sheet ID; tab `Item List`,
   columns `Id` and `Stackability`), read through their CSV export, which works as long as the sheet is
   shared as "Anyone with the link";
2. **[PrismarineJS/minecraft-data](https://github.com/PrismarineJS/minecraft-data)** for versions without a
   sheet: the main script downloads it by itself when needed and keeps it in a cache, so nothing has to be
   committed for those versions.

When both exist for a version, the updater prints the differences between the sheet and minecraft-data.
An unreadable sheet never replaces an existing file. To add a version, add a line to `tools/sheets.json`
(`"applies_to": ["1.21.1"]` reuses a sheet for other versions), then run the workflow or:

```
python tools/update_items.py --all          # every version of tools/sheets.json
python tools/update_items.py 1.21.4 26.3    # selected versions (sheet if there is one, else minecraft-data)
python tools/update_items.py --all --mcdata # + every minecraft-data version (optional)
```

`.github/workflows/update-items.yml` runs it every week (or on demand: *Actions* -> *Update item lists* ->
*Run workflow*). A home-made list in the same format dropped into `items/` takes priority over a downloaded one.

## Installation

**One file**: download only `xor_litematic_versioned.py`. On first use it fetches what it needs from this
repository (the CSV files of the requested size, the item list of the requested version) and keeps it in a
cache (`~/.cache/xor-litematic/`), so later runs also work offline.

**Clone**: `git clone` once, then `git pull` to update. A file found locally (project folder, current
directory, script folder) always wins over a download.
