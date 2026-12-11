#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
xor_litematic_versioned.py - Builds the complete Litematica schematic of a "XOR encoder".

Usage:
    python xor_litematic_versioned.py <bits> [--version X] [options]

    python xor_litematic_versioned.py 8 --version 1.21.8
        -> creates the project folder  "8 bit XOR 1.21.8"  in the current directory, containing:
             8 bit XOR - Encoder.csv      chest patterns (copied from the repository)
             8 bit XOR - Mapping.csv      original item codes -> chests (copied from the repository)
             8 bit XOR - Mapping.xlsx     the file you edit: pick one item per code from a drop-down list
             8 bit XOR 1.21.8.litematic   the generated schematic
    Run the same command again and the script finds that folder and regenerates the .litematic
    inside it (picking up the choices you saved in the .xlsx).

    python xor_litematic_versioned.py 8 --version 1.21.8 --new
        -> creates a second, independent project folder "8 bit XOR 1.21.8 (2)" (then "(3)", ...).
    python xor_litematic_versioned.py 8 --version 1.21.8 --folder "8 bit XOR 1.21.8 (2)"
        -> works on one specific project folder (created if it does not exist yet).

Options:
    <bits>          8, 9, 10, 11 ... (reads "<bits> bit XOR - Encoder.csv" and "<bits> bit XOR - Mapping.csv")
    --version X     Minecraft Java version, e.g. 1.21.8 (default 1.21.4): selects the stack sizes
                    (items/<version>.json) and the DataVersion written in the schematic
    --signal N      target comparator signal strength (default 2)
    --new           always create a new project folder
    --folder NAME   use (or create) this exact project folder
    --root DIR      directory that contains the project folders (default: current directory)
    --refresh       re-download the CSV files and item lists from GitHub and overwrite the CSV copies in
                    the project folder (your .xlsx is never touched)
    --junk ITEM     junk item that fills empty slots and stands for codes without a chosen item
                    (default minecraft:stone)
    --junk-name N   custom name given to the junk item (default "dummies", "" = no renaming)
    --no-junk       leave empty slots empty

Output (the .litematic):
  * one observer pattern per row, the patterns placed one BEHIND the other (Z axis); two consecutive
    patterns never have a 1 in the same column (0011 / 1100: OK; 1100 / 1000: not allowed).
    Bits run along the X axis (most significant bit on the left, zero-padded on the left):
        0 = white_stained_glass, 1 = observer[facing=up]
  * ABOVE each pattern (y = 1), its configured double chest, centered on the pattern.
  * every item takes a single slot; remaining slots (and codes without a chosen item) are filled
    with the junk item (renamed stone "dummies" by default, see --junk). Item counts are tuned so a
    comparator reads the target signal and, when possible, removing ONE item (from any slot) drops the
    reading by one.

Defaults can be changed in the constants at the top of the script. Standard library only.
"""
import argparse
import csv
import gzip
import heapq
import json
import math
import os
import re
import shutil
import struct
import sys
import time
import zipfile
import xml.etree.ElementTree as ET
from fractions import Fraction
from urllib.parse import quote
from xml.sax.saxutils import escape as xml_escape

# ---------------------------- Settings ------------------------------------------------
MINECRAFT_VERSION = "1.21.4"
DEFAULT_DATA_VERSION = 4189          # used when the Mojang DataVersion cannot be fetched
SIGNAL = 2                           # target comparator signal strength
CHEST_Y = 1                          # chest height (observers are at y = 0)
EXTRA_STACK_SIZES = {}               # e.g. {"minecraft:ender_pearl": 16}
# --------------------------------------------------------------------------------------

CHEST_SLOTS = 54                     # double chest
CONTAINER_MAX_STACK = 64

# --- Junk item (change here, or use --junk / --junk-name / --no-junk) ----------------------
JUNK_ITEM = "minecraft:stone"        # fills empty slots AND stands for codes with no chosen item yet
JUNK_NAME = "dummies"                # custom name of the junk item ("" = no renaming)

# GitHub repository holding the CSV files and items/<version>.json (used when not found locally).
REPO_RAW = "https://raw.githubusercontent.com/Serral-sniper/XOR-encoder-script/main"
CACHE_DIR = os.path.join(os.environ.get("XDG_CACHE_HOME") or os.path.join(os.path.expanduser("~"), ".cache"),
                         "xor-litematic")

# Item NBT format, set from the DataVersion actually written in the file (see main()).
LEGACY_ITEMS = False                 # True for Minecraft < 1.20.5 (old item format: "Count" as a byte)
NAME_FORMAT = "json"                 # custom name format: legacy (<1.20.5) / json (1.20.5-1.21.4) / nbt (>=1.21.5)

# Fallback: community data PrismarineJS/minecraft-data.
MCDATA_BASE = "https://raw.githubusercontent.com/PrismarineJS/minecraft-data/master/data"


def fetch_json(url):
    """Downloads and decodes a remote JSON document (standard library only)."""
    from urllib.request import Request, urlopen
    from urllib.error import URLError, HTTPError

    request = Request(url, headers={"User-Agent": "xor-litematic/1.0"})
    try:
        with urlopen(request, timeout=20) as response:
            return json.loads(response.read().decode("utf-8"))
    except (HTTPError, URLError, TimeoutError) as exc:
        raise RuntimeError("Could not fetch Minecraft data from %s: %s" % (url, exc))


def load_minecraft_items(version):
    """
    Fetches the items and their stackSize for the requested Java version.
    dataPaths.json is used to follow the paths minecraft-data really uses, without assuming the
    folder is named after the version.
    """
    paths = fetch_json(MCDATA_BASE + "/dataPaths.json")
    versions = fetch_json(MCDATA_BASE + "/pc/common/versions.json")

    if version not in versions:
        supported = ", ".join(versions[-15:])
        raise RuntimeError("Minecraft Java version %r is not in minecraft-data. "
                           "Latest available versions: %s" % (version, supported))

    items_path = paths.get("pc", {}).get(version, {}).get("items")
    if not items_path:
        raise RuntimeError("minecraft-data has no item database for Minecraft %s." % version)

    raw_items = fetch_json(MCDATA_BASE + "/" + items_path + "/items.json")
    item_stacks = {}
    for entry in raw_items:
        name = entry.get("name")
        stack_size = entry.get("stackSize")
        if name and isinstance(stack_size, int) and stack_size > 0:
            item_stacks["minecraft:" + name] = stack_size

    if not item_stacks:
        raise RuntimeError("The item database of Minecraft %s is empty or invalid." % version)
    return item_stacks


def fetch_repo_file(relpath, refresh=False):
    """Returns the local path of a file of the GitHub repository (downloaded once, then cached in
    CACHE_DIR). None if it cannot be found / we are offline and there is no cached copy."""
    from urllib.request import Request, urlopen
    dest = os.path.join(CACHE_DIR, *relpath.split("/"))
    if os.path.isfile(dest) and not refresh:
        return dest
    try:
        req = Request(REPO_RAW + "/" + quote(relpath), headers={"User-Agent": "xor-litematic/1.0"})
        with urlopen(req, timeout=20) as r:
            data = r.read()
        os.makedirs(os.path.dirname(dest), exist_ok=True)
        with open(dest + ".tmp", "wb") as f:
            f.write(data)
        os.replace(dest + ".tmp", dest)
        print("  downloaded: %s" % relpath)
        return dest
    except Exception:
        return dest if os.path.isfile(dest) else None


def load_items_file(path):
    """items/<version>.json -> ({'minecraft:stone': 64, ...}, data_version | None)"""
    with open(path, encoding="utf-8") as f:
        doc = json.load(f)
    stacks = {}
    for size, names in doc["stack_sizes"].items():
        for n in names:
            stacks["minecraft:" + n] = int(size)
    return stacks, doc.get("data_version")


def get_item_stacks(version, dirs, refresh):
    """Order: local items/<version>.json -> GitHub repository (spreadsheet-based lists, cached)
    -> minecraft-data live (then cached for the next runs)."""
    rel = "items/%s.json" % version
    path = None if refresh else next((os.path.join(d, rel) for d in dirs
                                      if os.path.isfile(os.path.join(d, rel))), None)
    if path is None:
        path = fetch_repo_file(rel, refresh)
    if path:
        return load_items_file(path)

    cached = os.path.join(CACHE_DIR, "items", "%s.mcdata.json" % version)
    if os.path.isfile(cached) and not refresh:
        print("  ~ no spreadsheet list for %s: using the cached minecraft-data list" % version)
        return load_items_file(cached)

    print("  ~ no spreadsheet list for %s: fetching minecraft-data" % version)
    stacks = load_minecraft_items(version)
    doc = {"minecraft_version": version, "data_version": None, "source": "PrismarineJS/minecraft-data",
           "stack_sizes": {str(sz): sorted(n[len("minecraft:"):] for n, v in stacks.items() if v == sz)
                           for sz in (1, 16, 64)}}
    try:
        os.makedirs(os.path.dirname(cached), exist_ok=True)
        with open(cached, "w", encoding="utf-8") as f:
            json.dump(doc, f, separators=(",", ":"))
    except OSError:
        pass
    return stacks, None


def load_minecraft_data_version(version):
    """
    Fetches the world_version (NBT DataVersion) from the official Mojang manifest.
    Returns None when the version is not published in the manifest.
    """
    manifest = fetch_json("https://piston-meta.mojang.com/mc/game/version_manifest_v2.json")
    entry = next((v for v in manifest.get("versions", []) if v.get("id") == version), None)
    if not entry:
        return None
    return fetch_json(entry["url"]).get("world_version")


# --------------------------------------------------------------------------------------
# Minimal NBT writer (big-endian) + .litematic format
# --------------------------------------------------------------------------------------
T_BYTE, T_SHORT, T_INT, T_LONG, T_STRING, T_LIST, T_COMPOUND, T_LONG_ARRAY = 1, 2, 3, 4, 8, 9, 10, 12


def nbyte(v): return (T_BYTE, v)
def nint(v): return (T_INT, v)
def nlong(v): return (T_LONG, v)
def nstr(v): return (T_STRING, v)
def ncomp(d): return (T_COMPOUND, d)
def nlist(elem_type, values): return (T_LIST, (elem_type, values))
def nlongarray(values): return (T_LONG_ARRAY, values)


def _w_string(out, s):
    b = s.encode("utf-8")
    out.append(struct.pack(">H", len(b)))
    out.append(b)


def _w_payload(out, tid, v):
    if tid == T_BYTE:
        out.append(struct.pack(">b", v))
    elif tid == T_SHORT:
        out.append(struct.pack(">h", v))
    elif tid == T_INT:
        out.append(struct.pack(">i", v))
    elif tid == T_LONG:
        out.append(struct.pack(">q", v))
    elif tid == T_STRING:
        _w_string(out, v)
    elif tid == T_LIST:
        et, vals = v
        out.append(struct.pack(">bi", et, len(vals)))
        for x in vals:
            _w_payload(out, et, x)
    elif tid == T_COMPOUND:
        for name, (t, val) in v.items():
            out.append(struct.pack(">b", t))
            _w_string(out, name)
            _w_payload(out, t, val)
        out.append(b"\x00")
    elif tid == T_LONG_ARRAY:
        out.append(struct.pack(">i", len(v)))
        out.append(struct.pack(">%dq" % len(v), *v))
    else:
        raise ValueError("unknown NBT type %r" % tid)


def nbt_bytes(root):
    out = [struct.pack(">b", T_COMPOUND)]
    _w_string(out, "")
    _w_payload(out, T_COMPOUND, root)
    return b"".join(out)


class Region:
    """One Litematica region: blocks + block entities. Relative coordinates (0..size-1)."""

    def __init__(self, name):
        self.name = name
        self.blocks = {}          # (x,y,z) -> (block_name, props_tuple)
        self.tile_entities = []   # list of NBT dicts

    def set(self, x, y, z, name, props=None):
        self.blocks[(x, y, z)] = (name, tuple(sorted((props or {}).items())))

    def add_tile_entity(self, x, y, z, entity_id, extra):
        d = {"id": nstr(entity_id), "x": nint(x), "y": nint(y), "z": nint(z)}
        d.update(extra)
        self.tile_entities.append(d)

    def size(self):
        xs = [k[0] for k in self.blocks]
        ys = [k[1] for k in self.blocks]
        zs = [k[2] for k in self.blocks]
        return max(xs) + 1, max(ys) + 1, max(zs) + 1


def write_litematic(path, region, author, description, data_version):
    sx, sy, sz = region.size()
    palette = [("minecraft:air", ())]
    pal_index = {palette[0]: 0}
    for st in region.blocks.values():
        if st not in pal_index:
            pal_index[st] = len(palette)
            palette.append(st)

    total = sx * sy * sz
    bits = max(2, (len(palette) - 1).bit_length())
    mask = (1 << bits) - 1
    n_longs = (total * bits + 63) // 64
    longs = [0] * n_longs
    for (x, y, z), st in region.blocks.items():
        idx = (y * sz + z) * sx + x
        v = pal_index[st] & mask
        bit = idx * bits
        li, off = divmod(bit, 64)
        longs[li] |= (v << off) & 0xFFFFFFFFFFFFFFFF
        if off + bits > 64:
            longs[li + 1] |= v >> (64 - off)
    longs = [l - (1 << 64) if l >= (1 << 63) else l for l in longs]

    pal_nbt = []
    for name, props in palette:
        e = {"Name": nstr(name)}
        if props:
            e["Properties"] = ncomp({k: nstr(str(v)) for k, v in props})
        pal_nbt.append(e)

    now = int(time.time() * 1000)
    region_nbt = {
        "Position": ncomp({"x": nint(0), "y": nint(0), "z": nint(0)}),
        "Size": ncomp({"x": nint(sx), "y": nint(sy), "z": nint(sz)}),
        "BlockStatePalette": nlist(T_COMPOUND, pal_nbt),
        "BlockStates": nlongarray(longs),
        "TileEntities": nlist(T_COMPOUND, region.tile_entities),
        "Entities": nlist(T_COMPOUND, []),
        "PendingBlockTicks": nlist(T_COMPOUND, []),
        "PendingFluidTicks": nlist(T_COMPOUND, []),
    }
    root = {
        "MinecraftDataVersion": nint(data_version),
        "Version": nint(6),
        "SubVersion": nint(1),
        "Metadata": ncomp({
            "Name": nstr(region.name),
            "Author": nstr(author),
            "Description": nstr(description),
            "RegionCount": nint(1),
            "TimeCreated": nlong(now),
            "TimeModified": nlong(now),
            "TotalBlocks": nint(len(region.blocks)),
            "TotalVolume": nint(total),
            "EnclosingSize": ncomp({"x": nint(sx), "y": nint(sy), "z": nint(sz)}),
        }),
        "Regions": ncomp({region.name: ncomp(region_nbt)}),
    }
    with gzip.open(path, "wb") as f:
        f.write(nbt_bytes(root))


# --------------------------------------------------------------------------------------
# CSV reading
# --------------------------------------------------------------------------------------
def read_encoder(path, bits):
    """-> list of (chest_index, decimal, binary_string_from_csv) sorted by chest_index."""
    rows = []
    with open(path, newline="", encoding="utf-8-sig") as f:
        for r in csv.DictReader(f):
            idx = int(r["chest_index"])
            dec = int(r["decimal_value"])
            binary = [v for k, v in r.items() if k.startswith("binary")][0].strip()
            if int(binary, 2) != dec:
                raise ValueError("Encoder: inconsistent chest %d (%s != %d)" % (idx, binary, dec))
            if dec >= (1 << bits):
                raise ValueError("Encoder: value %d does not fit in %d bits (chest %d)" % (dec, bits, idx))
            rows.append((idx, dec, binary))
    rows.sort()
    return rows


def parse_mapping_rows(rows):
    """rows (header included) -> (number_of_chest_columns, [(label, code | None, [chest_index, ...])]).
    A header column named "code" (binary code, added by the .xlsx workbook) is recognised and is
    never mistaken for a chest."""
    header = [str(c).strip().lower() for c in rows[0]]
    code_col = header.index("code") if "code" in header else None
    n_chest_cols = len(header) - 1 - (1 if code_col is not None else 0)
    entries = []
    for n, r in enumerate(rows[1:]):
        r = list(r)
        label = str(r[0]).strip() if r else ""
        code = str(r[code_col]).strip() if code_col is not None and len(r) > code_col else None
        chests = [int(x) for i, x in enumerate(r) if i not in (0, code_col) and str(x).strip() != ""]
        if not label:
            if not chests:
                continue
            label = str(int(code, 2)) if code else str(n)   # cell cleared in the spreadsheet: placeholder again
        entries.append((label, code or None, chests))
    return max(n_chest_cols, 0), entries


def mapping_from_rows(rows):
    """rows (header included) -> list of (item_label, [chest_index, ...])."""
    return [(label, chests) for label, _, chests in parse_mapping_rows(rows)[1]]


def read_mapping(path):
    """-> list of (item_label, [chest_index, ...]) in the order of the CSV file."""
    with open(path, newline="", encoding="utf-8-sig") as f:
        return mapping_from_rows(list(csv.reader(f)))


def entries_from_csv(path, bits):
    """Repository Mapping CSV -> (chest_columns, [(label, binary_code, chests)]) sorted by code."""
    with open(path, newline="", encoding="utf-8-sig") as f:
        n_cols, ents = parse_mapping_rows(list(csv.reader(f)))
    out = []
    for label, _, chests in ents:
        if not label.lstrip("-").isdigit():
            sys.exit("%s: the item_id column must contain the original codes (numbers)." % path)
        out.append((label, format(int(label), "0%db" % bits), chests))
    return n_cols, sorted(out, key=lambda e: int(e[0]))


# --------------------------------------------------------------------------------------
# Mapping workbook (.xlsx) with a drop-down list of item IDs
# (minimal writer/reader using the standard library only: an .xlsx is a zip of XML files)
# --------------------------------------------------------------------------------------
_NS = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
_RNS = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"


def _col_letters(n):
    out = ""
    while n:
        n, r = divmod(n - 1, 26)
        out = chr(65 + r) + out
    return out


def _sheet_xml(rows, widths, tail=""):
    """rows: lists of cells (str, int, or ("f", formula)). widths: [(width, hidden), ...]."""
    out = ['<?xml version="1.0" encoding="UTF-8" standalone="yes"?>',
           '<worksheet xmlns="%s"><sheetViews><sheetView workbookViewId="0">'
           '<pane ySplit="1" topLeftCell="A2" activePane="bottomLeft" state="frozen"/>'
           '</sheetView></sheetViews><cols>' % _NS]
    for i, (w, hidden) in enumerate(widths, 1):
        out.append('<col min="%d" max="%d" width="%d" customWidth="1"%s/>'
                   % (i, i, w, ' hidden="1"' if hidden else ""))
    out.append("</cols><sheetData>")
    for ri, row in enumerate(rows, 1):
        cells = []
        for ci, v in enumerate(row, 1):
            if v is None or v == "":
                continue
            ref, st = "%s%d" % (_col_letters(ci), ri), ' s="1"' if ri == 1 else ""
            if isinstance(v, tuple) and v[0] == "f":
                cells.append('<c r="%s"%s><f>%s</f></c>' % (ref, st, xml_escape(v[1])))
            elif isinstance(v, int):
                cells.append('<c r="%s"%s><v>%d</v></c>' % (ref, st, v))
            else:
                cells.append('<c r="%s"%s t="inlineStr"><is><t xml:space="preserve">%s</t></is></c>'
                             % (ref, st, xml_escape(str(v))))
        out.append('<row r="%d">%s</row>' % (ri, "".join(cells)))
    out.append("</sheetData>%s</worksheet>" % tail)
    return "".join(out)


ITEMS_SPARE_ROWS = 100      # empty rows at the bottom of the Items sheet (to add modded items)


def write_mapping_xlsx(path, entries, n_chest_cols, item_ids, version):
    """'Mapping' sheet: A = item (drop-down list), B = binary code of the row (fixed, always visible),
    then the chest columns. 'Items' sheet = list of the item IDs of the Minecraft version.

    An item that was already chosen is no longer offered and cannot be typed again: the drop-down
    list ('Items'!E) is recomputed with formulas from the items that are still absent from 'Mapping'!A.
    entries: [(label, binary_code, [chests...])] in code order."""
    n_chest_cols = max(n_chest_cols, max((len(e[2]) for e in entries), default=1))
    typed = [["item_id", "code"] + ["chest_%d" % k for k in range(1, n_chest_cols + 1)]]
    for label, code, chests in entries:
        typed.append([int(label) if re.fullmatch(r"-?\d+", label) else label, code]
                     + list(chests) + [""] * (n_chest_cols - len(chests)))
    n_items = len(item_ids)
    last_map = max(2, len(typed))                       # last row of 'Mapping'
    last_item = n_items + 1 + ITEMS_SPARE_ROWS          # last row of 'Items' (spare rows included)
    map_rng = "Mapping!$A$2:$A$%d" % last_map

    tail = (
        '<conditionalFormatting sqref="A2:A%d"><cfRule type="expression" dxfId="0" priority="1">'
        '<formula>AND(NOT(ISNUMBER(A2)),A2&lt;&gt;"",COUNTIF($A$2:$A$%d,A2)&gt;1)</formula></cfRule>'
        '</conditionalFormatting>'
        '<dataValidations count="1"><dataValidation type="list" errorStyle="stop" allowBlank="1" '
        'showInputMessage="1" showErrorMessage="1" errorTitle="Item unavailable" '
        'error="This ID is already used or missing from the Items sheet (modded item: add it at the '
        'bottom of column A of the Items sheet)." '
        'promptTitle="Item" prompt="Pick an ID from the list: only items that are not used yet are offered." '
        'sqref="A2:A%d"><formula1>Items!$E$2:$E$%d</formula1></dataValidation></dataValidations>'
        % (last_map, last_map, last_map, last_item))
    width1 = [(34, False), (14, False)] + [(10, False)] * n_chest_cols

    items_rows = [["item_id", "stack", "", "calc", "Available", "", "Minecraft Java %s" % version]]
    notes = ["'Mapping' sheet, column A: replace each number with an ID from column E (drop-down list).",
             "Column B 'code' keeps the binary code of each row, even after you have picked the item.",
             "An item that is already used disappears from the list and cannot be typed again "
             "(duplicates turn red if pasted).",
             "Modded item: add its ID at the bottom of column A (below the list).",
             "Then run the script again: it reads this workbook instead of the CSV "
             "(or export the 'Mapping' sheet as CSV)."]
    for r in range(2, last_item + 1):
        idx = r - 2
        iid, sz = item_ids[idx] if idx < n_items else ("", "")
        row = [iid, sz, "",
               ("f", 'IF(A%d="","",IF(COUNTIF(%s,A%d)=0,ROW()-1,""))' % (r, map_rng, r)),
               ("f", 'IFERROR(INDEX($A$2:$A$%d,SMALL($D$2:$D$%d,ROW()-1)),"")' % (last_item, last_item)),
               "", notes[idx] if idx < len(notes) else ""]
        items_rows.append(row)

    parts = {
        "[Content_Types].xml": '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
            '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
            '<Default Extension="xml" ContentType="application/xml"/>'
            '<Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>'
            '<Override PartName="/xl/worksheets/sheet1.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>'
            '<Override PartName="/xl/worksheets/sheet2.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>'
            '<Override PartName="/xl/styles.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.styles+xml"/>'
            '</Types>',
        "_rels/.rels": '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            '<Relationship Id="rId1" Type="%s/officeDocument" Target="xl/workbook.xml"/></Relationships>' % _RNS,
        "xl/workbook.xml": '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<workbook xmlns="%s" xmlns:r="%s"><sheets>'
            '<sheet name="Mapping" sheetId="1" r:id="rId1"/><sheet name="Items" sheetId="2" r:id="rId2"/>'
            '</sheets><calcPr calcId="191029" fullCalcOnLoad="1"/></workbook>' % (_NS, _RNS),
        "xl/_rels/workbook.xml.rels": '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            '<Relationship Id="rId1" Type="%s/worksheet" Target="worksheets/sheet1.xml"/>'
            '<Relationship Id="rId2" Type="%s/worksheet" Target="worksheets/sheet2.xml"/>'
            '<Relationship Id="rId3" Type="%s/styles" Target="styles.xml"/></Relationships>' % (_RNS, _RNS, _RNS),
        "xl/styles.xml": '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<styleSheet xmlns="%s"><fonts count="2"><font><sz val="11"/><name val="Calibri"/></font>'
            '<font><b/><sz val="11"/><name val="Calibri"/></font></fonts>'
            '<fills count="2"><fill><patternFill patternType="none"/></fill>'
            '<fill><patternFill patternType="gray125"/></fill></fills>'
            '<borders count="1"><border><left/><right/><top/><bottom/><diagonal/></border></borders>'
            '<cellStyleXfs count="1"><xf numFmtId="0" fontId="0" fillId="0" borderId="0"/></cellStyleXfs>'
            '<cellXfs count="2"><xf numFmtId="0" fontId="0" fillId="0" borderId="0" xfId="0"/>'
            '<xf numFmtId="0" fontId="1" fillId="0" borderId="0" xfId="0" applyFont="1"/></cellXfs>'
            '<cellStyles count="1"><cellStyle name="Normal" xfId="0" builtinId="0"/></cellStyles>'
            '<dxfs count="1"><dxf><font><color rgb="FF9C0006"/></font>'
            '<fill><patternFill><bgColor rgb="FFFFC7CE"/></patternFill></fill></dxf></dxfs>'
            '</styleSheet>' % _NS,
        "xl/worksheets/sheet1.xml": _sheet_xml(typed, width1, tail),
        "xl/worksheets/sheet2.xml": _sheet_xml(items_rows, [(34, False), (8, False), (3, False), (10, True),
                                                           (34, False), (3, False), (95, False)]),
    }
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as z:
        for name, data in parts.items():
            z.writestr(name, data)


def read_xlsx_first_sheet(path):
    """First sheet of an .xlsx -> list of rows (lists of str). Handles shared strings
    (the case of a file saved again by Excel / LibreOffice / Google Sheets)."""
    q = lambda tag: "{%s}%s" % (_NS, tag)
    with zipfile.ZipFile(path) as z:
        shared = []
        if "xl/sharedStrings.xml" in z.namelist():
            for si in ET.fromstring(z.read("xl/sharedStrings.xml")).iter(q("si")):
                shared.append("".join(t.text or "" for t in si.iter(q("t"))))
        wb = ET.fromstring(z.read("xl/workbook.xml"))
        rid = wb.find(q("sheets")).find(q("sheet")).get("{%s}id" % _RNS)
        target = next(r.get("Target") for r in ET.fromstring(z.read("xl/_rels/workbook.xml.rels"))
                      if r.get("Id") == rid).lstrip("/")
        sheet = ET.fromstring(z.read(target if target.startswith("xl/") else "xl/" + target))
    rows = []
    for row in sheet.iter(q("row")):
        cells = {}
        for c in row.findall(q("c")):
            letters = re.match(r"[A-Z]+", c.get("r")).group()
            col = 0
            for ch in letters:
                col = col * 26 + ord(ch) - 64
            t, v = c.get("t"), c.find(q("v"))
            if t == "s":
                val = shared[int(v.text)] if v is not None and v.text else ""
            elif t == "inlineStr":
                val = "".join(x.text or "" for x in c.iter(q("t")))
            else:
                val = v.text if v is not None and v.text else ""
                if t in (None, "n") and val:
                    try:
                        f = float(val)
                        val = str(int(f)) if f.is_integer() else val
                    except ValueError:
                        pass
            cells[col] = val
        if cells:
            rows.append([cells.get(i, "") for i in range(1, max(cells) + 1)])
    return rows


def normalize_item(label, state):
    """Returns the Minecraft item id. Numbers (codes with no chosen item yet) are placeholders:
    they return None here and the caller replaces them with the junk item."""
    if label.lstrip("-").isdigit():
        state["placeholders"] += 1
        return None
    label = label.lower()
    return label if ":" in label else "minecraft:" + label


def stack_size(item, extra, item_stacks, state):
    if item in extra:
        return extra[item]
    if item in item_stacks:
        return item_stacks[item]
    state["unknown"].add(item)
    return 64


# --------------------------------------------------------------------------------------
# Comparator signal + item count balancing
# --------------------------------------------------------------------------------------
def _f32(x):
    """Rounds to a 32-bit float, like the Java `float` used by the comparator."""
    return struct.unpack(">f", struct.pack(">f", x))[0]


def comparator_signal(entries):
    """
    Reproduces AbstractContainerMenu.getRedstoneSignalFromContainer (double chest, 54 slots),
    including Minecraft's 32-bit float arithmetic.
    entries: list of (count, item_max_stack) for the non-empty slots.
    """
    f = _f32(0.0)
    any_item = False
    for c, m in entries:
        if c <= 0:
            continue
        any_item = True
        f = _f32(f + _f32(c / min(CONTAINER_MAX_STACK, m)))
    if not any_item:
        return 0
    f = _f32(f / CHEST_SLOTS)
    return int(math.floor(_f32(f * 14))) + 1


def removal_ok(counts, maxes, signal):
    """True if removing 1 item from ANY slot gives exactly signal-1."""
    for i in range(len(counts)):
        trial = list(counts)
        trial[i] -= 1
        entries = [(c, m) for c, m in zip(trial, maxes) if c > 0]
        if comparator_signal(entries) != signal - 1:
            return False
    return True


def _lcm(a, b):
    return a * b // math.gcd(a, b)


def even_counts(ms, w, R):
    """
    Spreads R extra units (in 1/L) as evenly as possible: always add 1 item to the least filled
    slot that still has room. Returns the list of counts, or None if the exact sum is not reached.
    """
    counts = [1] * len(ms)
    heap = [(1, w[i], i) for i in range(len(ms)) if ms[i] > 1]
    heapq.heapify(heap)
    while heap and R > 0:
        c, wi, i = heapq.heappop(heap)
        if wi > R or c >= ms[i]:
            continue
        counts[i] += 1
        R -= wi
        heapq.heappush(heap, (counts[i], wi, i))
    return counts if R == 0 else None


def _counts_for_total(ms, w, base, T, accept):
    """Counts (>= 1 per slot) whose weighted sum is exactly T (in 1/L) and which `accept` validates;
    None otherwise. Tries the most even spread first, then an exact solution by dynamic
    programming (bounded knapsack)."""
    R = T - base
    if R < 0:
        return None
    n = len(ms)
    layers = [1]                               # bit k = k extra units reachable
    mask = (1 << (R + 1)) - 1
    for i in range(n):
        cur, nxt = layers[-1], 0
        for e in range(ms[i]):                 # e extra items, 0..m-1
            if e * w[i] > R:
                break
            nxt |= (cur << (e * w[i])) & mask
        layers.append(nxt)
    if not (layers[-1] >> R) & 1:
        return None
    even = even_counts(ms, w, R)
    if even is not None and accept(even):
        return even
    counts, rem = [1] * n, R
    for i in range(n - 1, -1, -1):             # backtracking
        for e in range(min(ms[i] - 1, rem // w[i]) + 1):
            if (layers[i] >> (rem - e * w[i])) & 1:
                counts[i] += e
                rem -= e * w[i]
                break
    return counts if accept(counts) else None


def balance_counts(maxes, signal):
    """
    Chooses the item count of each slot. Let S = sum(count_i / stack_i),
    lo = (signal-1)*54/14 (lower bound of the `signal` step).
      * exact signal            <=>  lo <= S < signal*54/14
      * removing 1 item => signal-1   <=>  S < lo + 1/max(stack_i)   (very narrow window)
    1) "strict" mode : both conditions (narrow window, exact search);
    2) "relaxed" mode: only the exact signal, S as close as possible to lo
       (less perfect spread, but every slot stays occupied).
    Returns (counts, mode) with mode in {"strict", "relaxed", "fail"}.
    """
    n = len(maxes)
    ms = [min(CONTAINER_MAX_STACK, m) for m in maxes]
    L = 1
    for m in ms:
        L = _lcm(L, m)
    w = [L // m for m in ms]                       # weight of one item, in units of 1/L
    base = sum(w)                                  # every slot holds 1 item
    lo = Fraction((signal - 1) * CHEST_SLOTS, 14)
    hi = Fraction(signal * CHEST_SLOTS, 14)
    w_min = min(w)
    pairs = lambda c: list(zip(c, maxes))

    strict = lambda c: comparator_signal(pairs(c)) == signal and removal_ok(c, maxes, signal)
    relaxed = lambda c: comparator_signal(pairs(c)) == signal

    t = math.ceil(lo * L)
    while t - w_min < lo * L:                      # strict window
        c = _counts_for_total(ms, w, base, t, strict)
        if c:
            return c, "strict"
        t += 1
    t = max(math.ceil(lo * L), base)
    while t < hi * L:                              # exact signal only
        c = _counts_for_total(ms, w, base, t, relaxed)
        if c:
            return c, "relaxed"
        t += 1
    return [1] * n, "fail"


def fill_with_junk(items, maxes, junk, junk_max):
    """Completes the chest up to 54 slots with the junk item (one slot each): every real item
    keeps a single slot and all slots are occupied. Returns (items, maxes, added_slots)."""
    extra = max(0, CHEST_SLOTS - len(items))
    return list(items) + [junk] * extra, list(maxes) + [junk_max] * extra, extra


# --------------------------------------------------------------------------------------
# Schematic builder
# --------------------------------------------------------------------------------------
def make_slot(i, item, count, custom_name=""):
    """One chest slot (0-26) in the item format of the chosen Minecraft version.
    `custom_name`: custom name (e.g. "dummies"), "" for none."""
    slot = {"Slot": nbyte(i % 27), "id": nstr(item)}
    text_json = json.dumps({"text": custom_name}, ensure_ascii=False)
    if NAME_FORMAT == "legacy":                       # Minecraft < 1.20.5
        slot["Count"] = nbyte(count)
        if custom_name:
            slot["tag"] = ncomp({"display": ncomp({"Name": nstr(text_json)})})
    else:
        slot["count"] = nint(count)
        if custom_name:                               # 1.20.5-1.21.4: JSON ; >= 1.21.5: NBT text
            slot["components"] = ncomp({"minecraft:custom_name":
                                        nstr(text_json if NAME_FORMAT == "json" else custom_name)})
    return slot


def build_encoder(bits, encoder, mapping, item_stacks, junk=JUNK_ITEM, fill=True, region_name=None):
    state = {"placeholders": 0, "unknown": set()}
    chest_ids = [e[0] for e in encoder]
    contents = {c: [] for c in chest_ids}            # chest -> [(item_id, is_junk), ...] (Mapping order)
    for label, chests in mapping:
        item = normalize_item(label, state)
        is_junk = item is None                       # code with no chosen item yet -> junk item
        item = junk if is_junk else item
        for c in chests:
            if c not in contents:
                raise ValueError("The Mapping references chest %d which is not in the Encoder" % c)
            contents[c].append((item, is_junk))

    reg = Region(region_name or "%d_bit_XOR" % bits)
    report = []
    # Vanilla convention (ChestBlock.getConnectedDirection): for facing=south,
    # "left" has its partner to the WEST (so left is on the EAST), "right" has its partner to the EAST.
    left_dx, right_dx = 1, 0
    chest_x0 = (bits - 2) // 2                       # double chest centered on the pattern

    for row, (c, dec, binary) in enumerate(encoder):
        # --- observer pattern: one row per chest, rows placed one behind the other (Z)
        for x, ch in enumerate(binary.zfill(bits)):
            if ch == "1":
                reg.set(x, 0, row, "minecraft:observer", {"facing": "up", "powered": "false"})
            else:
                reg.set(x, 0, row, "minecraft:white_stained_glass")

        # --- configured chest above the pattern
        items = [it for it, _ in contents[c]]
        flags = [fj for _, fj in contents[c]]       # True = junk item (renamed)
        if len(items) > CHEST_SLOTS:
            raise ValueError("Chest %d: %d items > %d slots" % (c, len(items), CHEST_SLOTS))
        maxes = [stack_size(it, EXTRA_STACK_SIZES, item_stacks, state) for it in items]
        n_items = len(items)
        added = 0
        if fill:              # empty slots -> junk item (--no-junk to leave them empty)
            items, maxes, added = fill_with_junk(items, maxes, junk,
                                                 stack_size(junk, EXTRA_STACK_SIZES, item_stacks, state))
            flags = flags + [True] * added
        if items:
            counts, mode = balance_counts(maxes, SIGNAL)
        else:
            counts, mode = [], "fail"
        real = comparator_signal(list(zip(counts, maxes)))
        rem_ok = bool(items) and removal_ok(counts, maxes, SIGNAL)
        report.append((c, n_items, len(items), added, mode, real, rem_ok, maxes.count(1)))

        slots = [make_slot(i, it, cnt, JUNK_NAME if flags[i] else "")
                 for i, (it, cnt) in enumerate(zip(items, counts))]
        # Each half has its own slots 0-26: the first 27 go to the right half, the next 27 to the left.
        halves = {"right": slots[:27], "left": slots[27:]}
        for typ, dx in (("left", left_dx), ("right", right_dx)):
            props = {"facing": "south", "type": typ, "waterlogged": "false"}
            reg.set(chest_x0 + dx, CHEST_Y, row, "minecraft:chest", props)
            reg.add_tile_entity(chest_x0 + dx, CHEST_Y, row, "minecraft:chest",
                                {"Items": nlist(T_COMPOUND, halves[typ])})
    return reg, report, state


_CW = {"north": "east", "east": "south", "south": "west", "west": "north"}
_CCW = {v: k for k, v in _CW.items()}
_DELTA = {"east": (1, 0), "west": (-1, 0), "south": (0, 1), "north": (0, -1)}


def verify_double_chests(region):
    """Every double chest must have, in its connected direction, a chest with the same facing
    and the opposite type. Returns the list of orphan chests."""
    bad = []
    for (x, y, z), (name, props) in region.blocks.items():
        if name != "minecraft:chest":
            continue
        p = dict(props)
        if p["type"] == "single":
            continue
        face = p["facing"]
        d = _CW[face] if p["type"] == "left" else _CCW[face]
        dx, dz = _DELTA[d]
        other = region.blocks.get((x + dx, y, z + dz))
        op = dict(other[1]) if other and other[0] == "minecraft:chest" else None
        opposite = {"left": "right", "right": "left"}[p["type"]]
        if not op or op.get("facing") != face or op.get("type") != opposite:
            bad.append((x, y, z))
    return bad


# --------------------------------------------------------------------------------------
# Project folders: "<bits> bit XOR <version>", "<bits> bit XOR <version> (2)", ...
# --------------------------------------------------------------------------------------
def project_name(base, n):
    return base if n == 1 else "%s (%d)" % (base, n)


def existing_projects(root, base):
    """Names of the existing project folders for this base name, in numeric order."""
    return [project_name(base, n) for n in range(1, 200)
            if os.path.isdir(os.path.join(root, project_name(base, n)))]


def choose_project(root, base, new, folder):
    """Returns (folder_name, already_exists, other_existing_folders)."""
    if folder:
        return folder, os.path.isdir(os.path.join(root, folder)), []
    existing = existing_projects(root, base)
    if new:
        n = 1
        while os.path.isdir(os.path.join(root, project_name(base, n))):
            n += 1
        return project_name(base, n), False, []
    if existing:
        return existing[0], True, existing[1:]
    return base, False, []


def ensure_data_file(project_dir, filename, search_dirs, refresh):
    """Makes sure `filename` is inside the project folder and returns its path (None if it cannot
    be found). A copy already in the folder is kept unless `refresh` is set; otherwise the file is
    copied from the first of `search_dirs` that has it, or downloaded from the GitHub repository."""
    variants = (filename, filename.replace(" ", "_"))     # some downloads turn spaces into underscores
    dest = os.path.join(project_dir, filename)
    if not refresh:
        for name in variants:
            p = os.path.join(project_dir, name)
            if os.path.isfile(p):
                return p
    src = None
    if not refresh:
        for name in variants:
            for d in search_dirs:
                p = os.path.join(d, name)
                if os.path.isfile(p):
                    src = p
                    break
            if src:
                break
    if not src:
        src = fetch_repo_file(filename, refresh) or fetch_repo_file(filename.replace(" ", "_"), refresh)
    if not src:
        return dest if os.path.isfile(dest) else None
    if os.path.abspath(src) != os.path.abspath(dest):
        shutil.copyfile(src, dest)
    return dest


# --------------------------------------------------------------------------------------
def main():
    global SIGNAL, MINECRAFT_VERSION, LEGACY_ITEMS, JUNK_NAME, NAME_FORMAT
    ap = argparse.ArgumentParser(
        description="Builds the complete litematic (observers + chests) of the XOR encoder, "
                    "inside a project folder named '<bits> bit XOR <version>'.")
    ap.add_argument("bits", type=int, help="number of bits (8, 9, 10, 11 ...)")
    ap.add_argument("--version", "--minecraft-version", dest="version", default=MINECRAFT_VERSION,
                    help="Minecraft Java version, e.g. 1.21.8 (default %s)" % MINECRAFT_VERSION)
    ap.add_argument("--signal", type=int, default=SIGNAL,
                    help="target comparator signal strength, 1-15 (default %d)" % SIGNAL)
    ap.add_argument("--new", action="store_true",
                    help="always create a new project folder: '<bits> bit XOR <version> (2)', (3), ...")
    ap.add_argument("--folder", default=None,
                    help="use (or create) this exact project folder instead of the automatic name")
    ap.add_argument("--root", default=".",
                    help="directory that contains the project folders (default: current directory)")
    ap.add_argument("--refresh", action="store_true",
                    help="re-download the CSV files and item lists from GitHub and overwrite the CSV "
                         "copies in the project folder (the .xlsx workbook is never touched)")
    ap.add_argument("--junk", default=JUNK_ITEM,
                    help="junk item: fills empty slots and stands for codes with no chosen item "
                         "(default %s)" % JUNK_ITEM)
    ap.add_argument("--junk-name", default=JUNK_NAME,
                    help="custom name given to the junk item (default \"%s\", \"\" = no renaming)" % JUNK_NAME)
    ap.add_argument("--no-junk", action="store_true", help="leave empty slots empty")
    a = ap.parse_args()
    if not 1 <= a.signal <= 15:
        ap.error("--signal must be between 1 and 15")
    if a.new and a.folder:
        ap.error("--new and --folder cannot be used together")
    SIGNAL, MINECRAFT_VERSION, JUNK_NAME = a.signal, a.version, a.junk_name

    here = os.path.dirname(os.path.abspath(__file__))
    root = os.path.abspath(a.root)
    search_dirs = []
    for d in (root, os.getcwd(), here):                       # where source files / item lists may live
        if d not in search_dirs:
            search_dirs.append(d)

    # ---- project folder ----------------------------------------------------------------
    base = "%d bit XOR %s" % (a.bits, a.version)
    name, exists, others = choose_project(root, base, a.new, a.folder)
    project_dir = os.path.join(root, name)
    os.makedirs(project_dir, exist_ok=True)
    print("Project folder: %s (%s)" % (project_dir, "found" if exists else "created"))
    if others:
        print("  note: other folders exist for the same settings (%s); add --folder \"<name>\" to work on "
              "one of them or --new for another one." % ", ".join(others))

    enc_name = "%d bit XOR - Encoder.csv" % a.bits
    map_name = "%d bit XOR - Mapping.csv" % a.bits
    xlsx_name = "%d bit XOR - Mapping.xlsx" % a.bits
    enc_path = ensure_data_file(project_dir, enc_name, search_dirs, a.refresh)
    map_csv = ensure_data_file(project_dir, map_name, search_dirs, a.refresh)
    if not enc_path or not map_csv:
        if not exists and not os.listdir(project_dir):
            os.rmdir(project_dir)                              # do not leave an empty folder behind
        sys.exit("Could not find %s / %s for %d bits: not in %s and not in the GitHub repository (%s).\n"
                 "Check that the CSV files are at the root of the repository (branch main) or put them "
                 "next to the script." % (enc_name, map_name, a.bits, ", ".join(search_dirs), REPO_RAW))

    encoder = read_encoder(enc_path, a.bits)
    # Patterns must never have two 1s in the same column on two consecutive rows.
    clash = [(encoder[i][0], encoder[i + 1][0]) for i in range(len(encoder) - 1)
             if encoder[i][1] & encoder[i + 1][1]]
    if clash:
        print("  ! %d pair(s) of consecutive patterns have a 1 in the same column (chests %s)"
              % (len(clash), ", ".join("%d/%d" % c for c in clash[:5])))

    loaded = {}

    def load_items(fatal=True):
        if "v" not in loaded:
            try:
                loaded["v"] = get_item_stacks(MINECRAFT_VERSION, search_dirs, a.refresh)
            except (RuntimeError, ValueError, KeyError) as exc:
                if fatal:
                    sys.exit("Could not get the item list: %s" % exc)
                print("  ! could not get the item list: %s" % exc)
                return None
            print("Minecraft Java %s: %d known items" % (MINECRAFT_VERSION, len(loaded["v"][0])))
        return loaded["v"]

    # ---- editable workbook (created once, never overwritten) -----------------------------
    xlsx_path = os.path.join(project_dir, xlsx_name)
    workbook_created = False
    if not os.path.isfile(xlsx_path):
        items = load_items(fatal=False)
        if items:
            n_cols, entries = entries_from_csv(map_csv, a.bits)
            ids = sorted((n[len("minecraft:"):] if n.startswith("minecraft:") else n, sz)
                         for n, sz in items[0].items())
            write_mapping_xlsx(xlsx_path, entries, n_cols, ids, MINECRAFT_VERSION)
            workbook_created = True
            print("  Created: %s" % xlsx_name)
            print("  -> open it (Excel, LibreOffice, Google Sheets), pick an item ID from the drop-down list in")
            print("     column A for each row (its code stays visible in column B), save it as .xlsx, then run")
            print("     the same command again: the schematic is regenerated from your choices.")
    elif a.refresh:
        print("  %s already exists: kept as is." % xlsx_name)

    if os.path.isfile(xlsx_path):
        mapping = mapping_from_rows(read_xlsx_first_sheet(xlsx_path))
        map_label = xlsx_name
    else:
        mapping = read_mapping(map_csv)
        map_label = os.path.basename(map_csv)
    print("%d bits: %d chests (%s), %d items (%s)"
          % (a.bits, len(encoder), os.path.basename(enc_path), len(mapping), map_label))

    seen = {}
    for label, _ in mapping:
        if not label.lstrip("-").isdigit():
            seen[label.lower()] = seen.get(label.lower(), 0) + 1
    dups = sorted(k for k, n in seen.items() if n > 1)
    if dups:
        print("  ! item(s) chosen more than once: %s%s" % (", ".join(dups[:8]), " ..." if len(dups) > 8 else ""))

    # Stack sizes are only needed when the Mapping contains real items (or a custom junk item);
    # while the codes are still numbers (placeholders = junk item, stack 64) no data is required.
    junk = a.junk.strip().lower()
    junk = junk if ":" in junk else "minecraft:" + junk
    item_stacks, data_version = {JUNK_ITEM: 64}, None
    if junk != JUNK_ITEM or any(not label.lstrip("-").isdigit() for label, _ in mapping):
        item_stacks, data_version = load_items()

    if data_version is None:
        try:
            data_version = load_minecraft_data_version(MINECRAFT_VERSION)
        except (RuntimeError, ValueError, OSError):
            data_version = None
    if data_version is None:
        data_version = DEFAULT_DATA_VERSION
        print("  ! DataVersion of %s unknown: using the fallback value %d." % (MINECRAFT_VERSION, data_version))

    # The item format (Count/count, custom name) must match the DataVersion WRITTEN in the file
    # (this matters when the fallback DataVersion is used).
    LEGACY_ITEMS = data_version < 3837                     # 1.20.5 = 3837
    NAME_FORMAT = "legacy" if LEGACY_ITEMS else "json" if data_version < 4325 else "nbt"   # 1.21.5 = 4325
    if not a.junk_name:
        clash_items = sorted({"minecraft:" + l.lower() if ":" not in l else l.lower()
                              for l, _ in mapping if not l.lstrip("-").isdigit()} & {junk})
        if clash_items:
            print("  ! WARNING: %s is both a real mapping item and the UNNAMED junk item: they cannot be "
                  "told apart in the chests (it would be in every chest).\n"
                  "    -> keep a name for the junk item (--junk-name dummies) or choose another --junk."
                  % clash_items[0])
    reg, report, st = build_encoder(a.bits, encoder, mapping, item_stacks, junk, not a.no_junk)
    if st["unknown"]:
        sys.exit("Cannot guarantee the signal: unknown stack sizes for %s. "
                 "Add them to EXTRA_STACK_SIZES (1, 16 or 64) at the top of the script, then run again."
                 % ", ".join(sorted(st["unknown"])))
    orphans = verify_double_chests(reg)
    if orphans:
        sys.exit("Double chests are not merged at positions %s." % orphans[:5])

    out_path = os.path.join(project_dir, name + ".litematic")
    write_litematic(out_path, reg, "xor_litematic_versioned.py",
                    "Observers (Z) + double chests above them, comparator = %d" % SIGNAL, data_version)
    sx, sy, sz = reg.size()
    print("[XOR encoder] %s  (%d x %d x %d)" % (out_path, sx, sy, sz))

    full = sum(1 for r in report if r[2] == CHEST_SLOTS)
    if a.no_junk:
        print("  one slot per item and per chest, remaining slots left empty (--no-junk)")
    else:
        print("  one slot per item and per chest, remaining slots filled with %s%s: %d/%d chests with 54 slots"
              % (junk, ' renamed "%s"' % JUNK_NAME if JUNK_NAME else "", full, len(report)))
    strict = sum(1 for r in report if r[4] == "strict")
    print("  chests with signal %d AND removing 1 item => %d: %d/%d" % (SIGNAL, SIGNAL - 1, strict, len(report)))
    for c, n_items, n_slots, added, mode, real, rem_ok, n_ns in report:
        if not a.no_junk and n_slots < CHEST_SLOTS:
            print("  ! chest %d: %d/%d slots occupied (%d items, %d non-stackable)"
                  % (c, n_slots, CHEST_SLOTS, n_items, n_ns))
        if mode == "relaxed":
            print("  ~ chest %d: signal %d OK, but removing 1 item does not always drop it to %d"
                  % (c, real, SIGNAL - 1))
        elif mode == "fail" or real != SIGNAL:
            print("  ! chest %d: signal %d instead of %d (%d non-stackable items)"
                  % (c, real, SIGNAL, n_ns))
    if st["placeholders"]:
        print("  ! %d item_id entries are still numbers: replaced by the junk item %s. "
              "Replace them with real IDs%s, then run again."
              % (st["placeholders"], junk,
                 " (drop-down list in %s)" % xlsx_name if os.path.isfile(xlsx_path) else ""))


if __name__ == "__main__":
    main()
