#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
xor_litematic.py - Génère le schéma Litematica complet d'un "XOR encoder".

Usage :
    python xor_litematic.py <bits> [--patterns default|no-adjacent] [--signal N] [--version X]

    <bits>        entier : 8, 9, 10, 11, 12 ...  (lit "<bits> bit XOR - Encoder.csv" et
                  "<bits> bit XOR - Mapping.csv", dans le dossier courant, puis dans le dossier du
                  script, puis téléchargés depuis GitHub avec cache)
    --patterns    jeu de patterns d'observers :
                    default      (défaut) patterns d'origine, fichiers à la racine du dépôt ;
                    no-adjacent  deux patterns consécutifs n'ont jamais un 1 dans la même colonne
                                 (0011 / 1100 : OK ; 1100 / 1000 : interdit), fichiers dans le
                                 dossier « no-adjacent/ » (existe pour 8, 9, 10 et 11 bits).
    --signal N    force de signal visée du comparateur (défaut 2)
    --version X   version Minecraft Java, ex. 1.21.4 (défaut 1.21.4) : sert aux tailles de
                  stack (items/<version>.json) et à la DataVersion
    --refresh     re-télécharge CSV et listes d'items depuis GitHub (ignore le cache)

Sortie : <bits>_bit_XOR.litematic (ou <bits>_bit_XOR_no-adjacent.litematic), avec :
  * un pattern d'observers par ligne, les patterns les uns DERRIÈRE les autres (axe Z),
    bits à l'horizontale (axe X, bit de poids fort à gauche, complété par des 0 à gauche) :
        0 = white_stained_glass, 1 = observer[facing=up]
  * AU-DESSUS de chaque pattern (y = 1), son double coffre configuré, centré sur le pattern.
  * chaque item occupe un seul slot ; les slots restants (et les codes pas encore choisis) sont
    remplis avec l'item poubelle (stone renommée « dummies » par défaut, voir --junk).
    Les quantités visent un comparateur = 2 et, si possible, retirer UN exemplaire (n'importe
    lequel) fait tomber la lecture à 1.

Valeurs par défaut : constantes en haut du script (version, signal, hauteur des coffres,
tailles de stack à corriger...). Aucune dépendance externe : bibliothèque standard uniquement.
"""
import argparse
import csv
import gzip
import heapq
import json
import math
import os
import struct
import sys
import re
import shutil
import time
import zipfile
import xml.etree.ElementTree as ET
from fractions import Fraction
from xml.sax.saxutils import escape as xml_escape
from urllib.parse import quote

# ---------------------------- Réglages ------------------------------------------------
MINECRAFT_VERSION = "1.21.4"
DEFAULT_DATA_VERSION = 4189          # utilisée si la DataVersion Mojang est injoignable
SIGNAL = 2                           # force de signal visée du comparateur
CHEST_Y = 1                          # hauteur des coffres (les observers sont à y = 0)
EXTRA_STACK_SIZES = {}               # ex. {"minecraft:ender_pearl": 16}
# --------------------------------------------------------------------------------------

CHEST_SLOTS = 54                     # double coffre
CONTAINER_MAX_STACK = 64
PATTERN_SETS = {"default": "", "no-adjacent": "no-adjacent"}   # jeu de patterns -> sous-dossier du dépôt

# --- Item poubelle (réglages modifiables ici, ou avec --junk / --junk-name / --no-junk) -----------
JUNK_ITEM = "minecraft:stone"      # complète les slots vides ET remplace les codes pas encore choisis
PLACEHOLDER_ITEM = JUNK_ITEM

# Dépôt GitHub qui contient les CSV et items/<version>.json (utilisés si absents en local).
REPO_RAW = "https://raw.githubusercontent.com/Serral-sniper/XOR-encoder-script/main"
CACHE_DIR = os.path.join(os.environ.get("XDG_CACHE_HOME") or os.path.join(os.path.expanduser("~"), ".cache"),
                         "xor-litematic")
LEGACY_ITEMS = False                 # True si version < 1.20.5 (ancien format d'items : Count en byte)

PATTERN_TAG = ""
JUNK_NAME = "dummies"             # nom personnalisé de l'item poubelle ("" = pas de renommage)
NAME_FORMAT = "json"               # format du nom d'item : legacy (<1.20.5) / json (1.20.5-1.21.4) / nbt (>=1.21.5)

# Repli : données officielles communautaires PrismarineJS/minecraft-data.
MCDATA_BASE = "https://raw.githubusercontent.com/PrismarineJS/minecraft-data/master/data"


def fetch_json(url):
    """Télécharge et décode un JSON distant (bibliothèque standard uniquement)."""
    import json
    from urllib.request import Request, urlopen
    from urllib.error import URLError, HTTPError

    request = Request(url, headers={"User-Agent": "xor-litematic/1.0"})
    try:
        with urlopen(request, timeout=20) as response:
            return json.loads(response.read().decode("utf-8"))
    except (HTTPError, URLError, TimeoutError) as exc:
        raise RuntimeError("Impossible de récupérer les données Minecraft depuis %s : %s"
                           % (url, exc))


def load_minecraft_items(version):
    """
    Récupère les items et leur stackSize pour la version Java demandée.
    dataPaths.json permet de suivre les chemins réellement utilisés par
    minecraft-data, sans supposer que le dossier porte le nom de la version.
    """
    paths = fetch_json(MCDATA_BASE + "/dataPaths.json")
    versions = fetch_json(MCDATA_BASE + "/pc/common/versions.json")

    if version not in versions:
        supported = ", ".join(versions[-15:])
        raise RuntimeError(
            "Version Minecraft Java %r absente de minecraft-data. "
            "Dernières versions disponibles : %s" % (version, supported)
        )

    version_paths = paths.get("pc", {}).get(version, {})
    items_path = version_paths.get("items")
    if not items_path:
        raise RuntimeError(
            "Aucune base d'items n'est définie pour Minecraft %s dans minecraft-data."
            % version
        )

    raw_items = fetch_json(MCDATA_BASE + "/" + items_path + "/items.json")
    item_stacks = {}
    for entry in raw_items:
        name = entry.get("name")
        stack_size = entry.get("stackSize")
        if name and isinstance(stack_size, int) and stack_size > 0:
            item_stacks["minecraft:" + name] = stack_size

    if not item_stacks:
        raise RuntimeError("La base d'items de Minecraft %s est vide ou invalide." % version)

    return item_stacks


def fetch_repo_file(relpath, refresh=False):
    """Retourne le chemin local d'un fichier du dépôt GitHub (téléchargé une fois, puis mis en
    cache dans CACHE_DIR). None si introuvable / hors ligne et pas de copie en cache."""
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
        print("  téléchargé : %s" % relpath)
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
    """Ordre : items/<version>.json local -> dépôt GitHub (feuilles, avec cache)
    -> minecraft-data en direct (puis mis en cache pour les prochains lancements)."""
    rel = "items/%s.json" % version
    path = next((os.path.join(d, rel) for d in dirs if os.path.isfile(os.path.join(d, rel))), None)
    if path is None:
        path = fetch_repo_file(rel, refresh)
    if path:
        return load_items_file(path)

    cached = os.path.join(CACHE_DIR, "items", "%s.mcdata.json" % version)
    if os.path.isfile(cached) and not refresh:
        print("  ~ pas de feuille pour %s : liste minecraft-data en cache" % version)
        return load_items_file(cached)

    print("  ~ pas de feuille pour %s : récupération sur minecraft-data" % version)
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
    Récupère le world_version (DataVersion NBT) depuis le manifeste officiel Mojang.
    Retourne None si la version n'est pas publiée dans le manifeste.
    """
    manifest = fetch_json(
        "https://piston-meta.mojang.com/mc/game/version_manifest_v2.json"
    )
    entry = next((v for v in manifest.get("versions", []) if v.get("id") == version), None)
    if not entry:
        return None
    metadata = fetch_json(entry["url"])
    return metadata.get("world_version")


# Item utilisé tant que la colonne item_id contient encore des nombres (placeholders).


# --------------------------------------------------------------------------------------
# Écriture NBT minimale (big-endian) + format .litematic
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
        raise ValueError("type NBT inconnu %r" % tid)


def nbt_bytes(root):
    out = [struct.pack(">b", T_COMPOUND)]
    _w_string(out, "")
    _w_payload(out, T_COMPOUND, root)
    return b"".join(out)


class Region:
    """Une région Litematica : blocs + block entities. Coordonnées relatives (0..size-1)."""

    def __init__(self, name):
        self.name = name
        self.blocks = {}          # (x,y,z) -> (block_name, props_tuple)
        self.tile_entities = []   # liste de dict NBT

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
# Lecture des CSV
# --------------------------------------------------------------------------------------
def find_file(filename, dirs, refresh=False, subdir=""):
    """Cherche le fichier en local (tel quel, puis avec espaces -> underscores, car certains
    téléchargements transforment « 8 bit XOR - Encoder.csv » en « 8_bit_XOR_-_Encoder.csv »).
    Avec `subdir` (ex. « no-adjacent »), seul ce sous-dossier est examiné, en local comme sur le dépôt.
    Sinon le télécharge depuis le dépôt GitHub (avec cache)."""
    search = [os.path.join(d, subdir) for d in dirs] if subdir else dirs
    for name in (filename, filename.replace(" ", "_")):
        for d in search:
            p = os.path.join(d, name)
            if os.path.isfile(p):
                return p
    rel = (subdir + "/" if subdir else "")
    return (fetch_repo_file(rel + filename, refresh)
            or fetch_repo_file(rel + filename.replace(" ", "_"), refresh))


def read_encoder(path, bits):
    """-> liste de (chest_index, decimal, binaire_str_du_csv) triée par chest_index."""
    rows = []
    with open(path, newline="", encoding="utf-8-sig") as f:
        for r in csv.DictReader(f):
            idx = int(r["chest_index"])
            dec = int(r["decimal_value"])
            binary = [v for k, v in r.items() if k.startswith("binary")][0].strip()
            if int(binary, 2) != dec:
                raise ValueError("Encoder: incohérence chest %d (%s != %d)" % (idx, binary, dec))
            if dec >= (1 << bits):
                raise ValueError("Encoder: la valeur %d dépasse %d bits (chest %d)" % (dec, bits, idx))
            rows.append((idx, dec, binary))
    rows.sort()
    return rows


def mapping_from_rows(rows):
    """rows (en-tête compris) -> liste de (item_label, [chest_index, ...])."""
    out = []
    for n, r in enumerate(rows[1:]):
        chests = [int(x) for x in r[1:] if str(x).strip() != ""]
        label = str(r[0]).strip() if r else ""
        if not label:
            if not chests:
                continue
            label = str(n)       # case vidée dans le tableur : le code redevient un placeholder
        out.append((label, chests))
    return out


def read_mapping(path):
    """-> liste de (item_label, [chest_index, ...]) dans l'ordre du fichier CSV."""
    with open(path, newline="", encoding="utf-8-sig") as f:
        return mapping_from_rows(list(csv.reader(f)))


# --------------------------------------------------------------------------------------
# Classeur Excel (.xlsx) du Mapping avec menu déroulant des IDs d'items
# (écriture/lecture minimales en bibliothèque standard : un .xlsx est un zip de XML)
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
    """rows : listes de cellules (str, int, ou ("f", formule)). widths : [(largeur, masquée), ...]."""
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


ITEMS_SPARE_ROWS = 100      # lignes vides en bas de la feuille Items (pour ajouter des items modés)


def write_mapping_xlsx(path, mapping_rows, item_ids, version):
    """Feuille 'Mapping' = le CSV tel quel (colonne A : menu déroulant des IDs d'items),
    feuille 'Items' = liste des IDs de la version. Enregistrer la feuille 'Mapping' en CSV
    redonne exactement le format du dépôt.

    Un item déjà choisi n'est plus proposé et ne peut plus être retapé : la liste du menu déroulant
    ('Items'!E) est recalculée par formules à partir des items encore absents de 'Mapping'!A."""
    typed = []
    for r in mapping_rows:
        typed.append([int(c) if re.fullmatch(r"-?\d+", c.strip() or "x") else c for c in r])
    n_items = len(item_ids)
    last_map = max(2, len(typed))                       # dernière ligne de 'Mapping'
    last_item = n_items + 1 + ITEMS_SPARE_ROWS          # dernière ligne de 'Items' (spare compris)
    map_rng = "Mapping!$A$2:$A$%d" % last_map

    tail = (
        '<conditionalFormatting sqref="A2:A%d"><cfRule type="expression" dxfId="0" priority="1">'
        '<formula>AND(NOT(ISNUMBER(A2)),A2&lt;&gt;"",COUNTIF($A$2:$A$%d,A2)&gt;1)</formula></cfRule>'
        '</conditionalFormatting>'
        '<dataValidations count="1"><dataValidation type="list" errorStyle="stop" allowBlank="1" '
        'showInputMessage="1" showErrorMessage="1" errorTitle="Item indisponible" '
        'error="Cet ID est déjà utilisé ou absent de la feuille Items (item modé : ajoute-le en bas de la '
        'colonne A de la feuille Items)." '
        'promptTitle="Item" prompt="Choisis un ID dans la liste : seuls les items pas encore utilisés sont proposés." '
        'sqref="A2:A%d"><formula1>Items!$E$2:$E$%d</formula1></dataValidation></dataValidations>'
        % (last_map, last_map, last_map, last_item))
    width1 = [(34, False)] + [(10, False)] * (max(len(r) for r in typed) - 1)

    items_rows = [["item_id", "stack", "", "calcul", "Disponibles", "", "Minecraft Java %s" % version]]
    notes = ["Feuille 'Mapping', colonne A : remplace chaque code par un ID de la colonne E (menu déroulant).",
             "Un item déjà choisi disparaît de la liste et ne peut plus être retapé (doublon rouge si collé).",
             "Item modé : ajoute son ID en bas de la colonne A (sous la liste).",
             "Puis relance le script (il lit ce .xlsx en priorité) ou exporte 'Mapping' en CSV."]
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
    """Première feuille d'un .xlsx -> liste de lignes (listes de str). Gère les chaînes partagées
    (cas d'un fichier réenregistré par Excel / LibreOffice / Google Sheets)."""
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


def find_local(names, dirs):
    for name in names:
        for d in dirs:
            p = os.path.join(d, name)
            if os.path.isfile(p):
                return p
    return None


def normalize_item(label, state):
    """Retourne (id d'item Minecraft, est_poubelle). Les nombres (codes pas encore choisis) sont
    des placeholders : ils deviennent l'item poubelle (None ici, remplacé par l'appelant)."""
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
# Calcul du signal du comparateur + répartition des quantités
# --------------------------------------------------------------------------------------
def _f32(x):
    """Arrondi en float 32 bits, comme les `float` Java du comparateur."""
    return struct.unpack(">f", struct.pack(">f", x))[0]


def comparator_signal(entries):
    """
    Reproduit AbstractContainerMenu.getRedstoneSignalFromContainer (double coffre, 54 slots),
    y compris l'arithmétique en float 32 bits de Minecraft.
    entries : liste de (count, stack_max_de_l_item) pour les slots non vides.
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
    """Vrai si retirer 1 exemplaire de N'IMPORTE QUEL slot donne exactement signal-1."""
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
    Répartit R unités supplémentaires (en 1/L) le plus également possible : on ajoute
    toujours 1 exemplaire au slot le moins rempli à qui il reste de la place.
    Retourne la liste des quantités, ou None si la somme exacte n'est pas atteinte.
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
    """Quantités (>= 1 par slot) dont la somme pondérée vaut exactement T (en 1/L) et
    qu'`accept` valide ; None sinon. Essaie d'abord la répartition la plus égale, puis
    une solution exacte par programmation dynamique (sac à dos borné)."""
    R = T - base
    if R < 0:
        return None
    n = len(ms)
    layers = [1]                               # bit k = k unités extra atteignables
    mask = (1 << (R + 1)) - 1
    for i in range(n):
        cur, nxt = layers[-1], 0
        for e in range(ms[i]):                 # e exemplaires supplémentaires, 0..m-1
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
    for i in range(n - 1, -1, -1):             # retour arrière
        for e in range(min(ms[i] - 1, rem // w[i]) + 1):
            if (layers[i] >> (rem - e * w[i])) & 1:
                counts[i] += e
                rem -= e * w[i]
                break
    return counts if accept(counts) else None


def balance_counts(maxes, signal):
    """
    Choisit la quantité de chaque slot. Soit S = somme(count_i / stack_i),
    lo = (signal-1)*54/14 (seuil bas du palier `signal`).
      * signal exact          <=>  lo <= S < signal*54/14
      * -1 item => signal-1   <=>  S < lo + 1/max(stack_i)   (fenêtre très étroite)
    1) mode "strict"  : les deux conditions (fenêtre étroite, recherche exacte) ;
    2) mode "relaxed" : seulement le signal exact, S le plus proche possible de lo
       (répartition moins parfaite, mais tous les slots restent occupés).
    Retourne (counts, mode) avec mode in {"strict", "relaxed", "fail"}.
    """
    n = len(maxes)
    ms = [min(CONTAINER_MAX_STACK, m) for m in maxes]
    L = 1
    for m in ms:
        L = _lcm(L, m)
    w = [L // m for m in ms]                       # poids d'un exemplaire, en unités de 1/L
    base = sum(w)                                  # tous les slots à 1 exemplaire
    lo = Fraction((signal - 1) * CHEST_SLOTS, 14)
    hi = Fraction(signal * CHEST_SLOTS, 14)
    w_min = min(w)
    pairs = lambda c: list(zip(c, maxes))

    strict = lambda c: comparator_signal(pairs(c)) == signal and removal_ok(c, maxes, signal)
    relaxed = lambda c: comparator_signal(pairs(c)) == signal

    T = max(math.ceil(lo * L), base)
    t = math.ceil(lo * L)
    while t - w_min < lo * L:                      # fenêtre stricte
        c = _counts_for_total(ms, w, base, t, strict)
        if c:
            return c, "strict"
        t += 1
    t = max(math.ceil(lo * L), base)
    while t < hi * L:                              # signal exact seulement
        c = _counts_for_total(ms, w, base, t, relaxed)
        if c:
            return c, "relaxed"
        t += 1
    return [1] * n, "fail"


def fill_with_junk(items, maxes, junk, junk_max):
    """Complète jusqu'à 54 slots avec l'item poubelle `junk` (un slot chacun) : chaque vrai item
    garde un seul slot, tous les slots sont occupés. Retourne (items, maxes, nb_slots_ajoutes)."""
    extra = max(0, CHEST_SLOTS - len(items))
    return list(items) + [junk] * extra, list(maxes) + [junk_max] * extra, extra


# --------------------------------------------------------------------------------------
# Générateur
# --------------------------------------------------------------------------------------
def make_slot(i, item, count, custom_name=""):
    """Un slot de coffre (0-26) au format d'items de la version Minecraft choisie.
    `custom_name` : nom personnalisé (ex. « dummies »), "" pour aucun."""
    slot = {"Slot": nbyte(i % 27), "id": nstr(item)}
    text_json = json.dumps({"text": custom_name}, ensure_ascii=False)
    if NAME_FORMAT == "legacy":                       # Minecraft < 1.20.5
        slot["Count"] = nbyte(count)
        if custom_name:
            slot["tag"] = ncomp({"display": ncomp({"Name": nstr(text_json)})})
    else:
        slot["count"] = nint(count)
        if custom_name:                               # 1.20.5-1.21.4 : JSON ; >= 1.21.5 : texte NBT
            slot["components"] = ncomp({"minecraft:custom_name":
                                        nstr(text_json if NAME_FORMAT == "json" else custom_name)})
    return slot


def build_encoder(bits, encoder, mapping, item_stacks, junk=JUNK_ITEM, fill=True):
    state = {"placeholders": 0, "unknown": set()}
    chest_ids = [e[0] for e in encoder]
    contents = {c: [] for c in chest_ids}            # chest -> [item_id, ...] (ordre du Mapping)
    for label, chests in mapping:
        item = normalize_item(label, state)
        is_junk = item is None                       # code pas encore choisi -> item poubelle
        item = junk if is_junk else item
        for c in chests:
            if c not in contents:
                raise ValueError("Le Mapping référence le coffre %d absent de l'Encoder" % c)
            contents[c].append((item, is_junk))

    reg = Region("%d_bit_XOR%s" % (bits, PATTERN_TAG))
    report = []
    # Convention vanilla (ChestBlock.getConnectedDirection) : pour facing=south,
    # left -> partenaire à l'OUEST (left est donc à l'EST), right -> partenaire à l'EST.
    left_dx, right_dx = 1, 0
    chest_x0 = (bits - 2) // 2                       # double coffre centré sur le pattern

    for row, (c, dec, binary) in enumerate(encoder):
        # --- pattern d'observers : une ligne par coffre, les lignes les unes derrière les autres (Z)
        for x, ch in enumerate(binary.zfill(bits)):
            if ch == "1":
                reg.set(x, 0, row, "minecraft:observer", {"facing": "up", "powered": "false"})
            else:
                reg.set(x, 0, row, "minecraft:white_stained_glass")

        # --- coffre configuré au-dessus du pattern
        items = [it for it, _ in contents[c]]
        flags = [fj for _, fj in contents[c]]       # True = item poubelle (renommé)
        if len(items) > CHEST_SLOTS:
            raise ValueError("Coffre %d : %d items > %d slots" % (c, len(items), CHEST_SLOTS))
        maxes = [stack_size(it, EXTRA_STACK_SIZES, item_stacks, state) for it in items]
        n_items = len(items)
        added = 0
        if fill:              # slots vides -> item poubelle (--no-junk pour les laisser vides)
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
        # Chaque moitié a ses slots 0-26 : les 27 premiers vont à droite, les 27 suivants à gauche.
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
    """Chaque coffre double doit avoir, dans sa direction connectée, un coffre de même
    orientation et de type opposé. Retourne la liste des coffres orphelins."""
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
def main():
    global SIGNAL, MINECRAFT_VERSION, LEGACY_ITEMS, JUNK_NAME, NAME_FORMAT, PATTERN_TAG
    ap = argparse.ArgumentParser(
        description="Génère le litematic complet (observers + coffres) de l'encodeur XOR.")
    ap.add_argument("bits", type=int, help="nombre de bits (8, 9, 10, 11, 12 ...)")
    ap.add_argument("--signal", type=int, default=SIGNAL,
                    help="force de signal visée du comparateur, 1-15 (défaut %d)" % SIGNAL)
    ap.add_argument("--version", "--minecraft-version", dest="version", default=MINECRAFT_VERSION,
                    help="version Minecraft Java, ex. 1.21.4 (défaut %s)" % MINECRAFT_VERSION)
    ap.add_argument("--refresh", action="store_true",
                    help="re-télécharge CSV et listes d'items depuis le dépôt (ignore le cache)")
    ap.add_argument("--junk", default=JUNK_ITEM,
                    help="item poubelle : complète les slots vides et remplace les codes pas encore choisis "
                         "(défaut %s)" % JUNK_ITEM)
    ap.add_argument("--junk-name", default=JUNK_NAME,
                    help="nom personnalisé donné à l'item poubelle (défaut « %s », \"\" = pas de renommage)" % JUNK_NAME)
    ap.add_argument("--no-junk", action="store_true",
                    help="ne remplit pas les slots vides")
    ap.add_argument("--patterns", choices=sorted(PATTERN_SETS), default="default",
                    help="default : patterns d'origine ; no-adjacent : deux patterns consécutifs n'ont jamais "
                         "un 1 dans la même colonne (fichiers du dossier no-adjacent/)")
    ap.add_argument("--xlsx", action="store_true",
                    help="crée « <bits> bit XOR - Mapping.xlsx » (menu déroulant des IDs d'items) à partir du "
                         "CSV. Fait automatiquement quand le CSV est téléchargé ou avec --refresh. S'il "
                         "existe déjà, il est reconstruit en gardant tes choix (sauvegarde créée)")
    a = ap.parse_args()
    if not 1 <= a.signal <= 15:
        ap.error("--signal doit être entre 1 et 15")
    SIGNAL, MINECRAFT_VERSION = a.signal, a.version
    try:
        LEGACY_ITEMS = tuple(int(x) for x in a.version.split(".")) < (1, 20, 5)
        NAME_FORMAT = ("legacy" if LEGACY_ITEMS else
                       "json" if tuple(int(x) for x in a.version.split(".")) < (1, 21, 5) else "nbt")
    except ValueError:
        LEGACY_ITEMS, NAME_FORMAT = False, "nbt"
    JUNK_NAME = a.junk_name
    PATTERN_TAG = "_" + a.patterns if PATTERN_SETS[a.patterns] else ""

    here = os.path.dirname(os.path.abspath(__file__))
    dirs = [os.getcwd(), here]
    enc_name = "%d bit XOR - Encoder.csv" % a.bits
    map_name = "%d bit XOR - Mapping.csv" % a.bits
    subdir = PATTERN_SETS[a.patterns]
    tag = "_" + a.patterns if subdir else ""                 # suffixe des fichiers de sortie
    xlsx_name = "%d bit XOR - Mapping%s.xlsx" % (a.bits, " (%s)" % a.patterns if subdir else "")
    xlsx_local = find_local([xlsx_name, xlsx_name.replace(" ", "_")], dirs)

    enc_path = find_file(enc_name, dirs, a.refresh, subdir)
    map_path = None if xlsx_local else find_file(map_name, dirs, a.refresh, subdir)
    if not enc_path or not (xlsx_local or map_path):
        where = ", ".join(os.path.join(d, subdir) if subdir else d for d in dirs)
        sys.exit("Fichiers introuvables pour %d bits, patterns « %s » (%s / %s) : ni dans %s, ni sur le dépôt "
                 "GitHub (%s%s).\n%s" % (a.bits, a.patterns, enc_name, map_name, where, REPO_RAW,
                                         "/" + subdir if subdir else "",
                                         "Ce jeu de patterns n'existe peut-être pas pour %d bits." % a.bits
                                         if subdir else
                                         "Vérifie que les CSV sont bien à la racine du dépôt (branche main) "
                                         "ou place-les à côté du script."))

    encoder = read_encoder(enc_path, a.bits)
    if subdir == "no-adjacent":
        clash = [(encoder[i][0], encoder[i + 1][0]) for i in range(len(encoder) - 1)
                 if encoder[i][1] & encoder[i + 1][1]]
        if clash:
            print("  ! %d paire(s) de patterns consécutifs ont un 1 dans la même colonne (coffres %s)"
                  % (len(clash), ", ".join("%d/%d" % c for c in clash[:5])))
    if xlsx_local:
        mapping = mapping_from_rows(read_xlsx_first_sheet(xlsx_local))
        map_label = os.path.basename(xlsx_local)
    else:
        mapping = read_mapping(map_path)
        map_label = os.path.basename(map_path)
    print("%d bits : %d coffres (%s), %d items (%s)"
          % (a.bits, len(encoder), os.path.basename(enc_path), len(mapping), map_label))

    loaded = {}

    def load_items():
        if "v" not in loaded:
            try:
                loaded["v"] = get_item_stacks(MINECRAFT_VERSION, dirs, a.refresh)
            except (RuntimeError, ValueError, KeyError) as exc:
                sys.exit("Erreur de récupération des items : %s" % exc)
            print("Minecraft Java %s : %d items connus" % (MINECRAFT_VERSION, len(loaded["v"][0])))
        return loaded["v"]

    if xlsx_local and a.xlsx:
        stacks, _ = load_items()
        ids = sorted((n[len("minecraft:"):] if n.startswith("minecraft:") else n, sz)
                     for n, sz in stacks.items())
        old_rows = read_xlsx_first_sheet(xlsx_local)
        backup = xlsx_local[:-5] + " (sauvegarde).xlsx"
        shutil.copyfile(xlsx_local, backup)
        write_mapping_xlsx(xlsx_local, old_rows, ids, MINECRAFT_VERSION)
        print("  %s reconstruit (liste d'items %s, choix conservés) ; ancienne version : %s"
              % (map_label, MINECRAFT_VERSION, os.path.basename(backup)))
    elif xlsx_local and a.refresh:
        print("  %s existe déjà : conservé tel quel (--xlsx le reconstruit en gardant tes choix)." % map_label)

    xlsx_created = None
    if not xlsx_local and (a.xlsx or a.refresh or map_path.startswith(CACHE_DIR)):
        stacks, _ = load_items()
        ids = sorted((n[len("minecraft:"):] if n.startswith("minecraft:") else n, sz) for n, sz in stacks.items())
        with open(map_path, newline="", encoding="utf-8-sig") as f:
            csv_rows = list(csv.reader(f))
        xlsx_created = os.path.join(os.getcwd(), xlsx_name)
        write_mapping_xlsx(xlsx_created, csv_rows, ids, MINECRAFT_VERSION)
        print("  Créé : %s" % xlsx_created)
        print("  -> ouvre-le (Excel, LibreOffice, Google Sheets), choisis un ID d'item dans le menu déroulant "
              "de la colonne A pour chaque code,")
        print("     enregistre en .xlsx puis relance cette commande : il sera lu en priorité.")

    seen = {}
    for label, _ in mapping:
        if not label.lstrip("-").isdigit():
            seen[label.lower()] = seen.get(label.lower(), 0) + 1
    dups = sorted(k for k, n in seen.items() if n > 1)
    if dups:
        print("  ! item(s) choisi(s) plusieurs fois : %s%s" % (", ".join(dups[:8]), " ..." if len(dups) > 8 else ""))

    # Les tailles de stack ne sont chargées que si le Mapping contient de vrais items ;
    # tant que ce sont des nombres (placeholders = pierre, stack 64), aucune donnée n'est requise.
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
        print("  ! DataVersion de %s inconnue : valeur de secours %d utilisée." % (MINECRAFT_VERSION, data_version))

    # Le format des items (Count/count, nom personnalisé) doit correspondre à la DataVersion ÉCRITE
    # dans le fichier (utile si la DataVersion de secours est utilisée).
    LEGACY_ITEMS = data_version < 3837                     # 1.20.5 = 3837
    NAME_FORMAT = "legacy" if LEGACY_ITEMS else "json" if data_version < 4325 else "nbt"   # 1.21.5 = 4325
    if not a.junk_name:
        clash = sorted({"minecraft:" + l.lower() if ":" not in l else l.lower()
                        for l, _ in mapping if not l.lstrip("-").isdigit()} & {junk})
        if clash:
            print("  ! ATTENTION : %s est à la fois un vrai item du mapping et l'item poubelle SANS nom : "
                  "impossible de les distinguer dans les coffres (il serait présent dans tous les coffres).\n"
                  "    -> garde un nom pour l'item poubelle (--junk-name dummies) ou choisis un autre --junk."
                  % clash[0])
    reg, report, st = build_encoder(a.bits, encoder, mapping, item_stacks, junk, not a.no_junk)
    if st["unknown"]:
        sys.exit("Impossible de garantir le signal : tailles de stack inconnues pour %s. "
                 "Ajoute-les dans EXTRA_STACK_SIZES (1, 16 ou 64) en haut du script, puis relance."
                 % ", ".join(sorted(st["unknown"])))
    orphans = verify_double_chests(reg)
    if orphans:
        sys.exit("Doubles coffres non fusionnés aux positions %s." % orphans[:5])

    path = "%d_bit_XOR%s.litematic" % (a.bits, tag)
    write_litematic(path, reg, "xor_litematic.py",
                    "Observers (Z) + double coffres au-dessus, comparateur = %d" % SIGNAL, data_version)
    sx, sy, sz = reg.size()
    print("[XOR encoder] %s  (%d x %d x %d)" % (path, sx, sy, sz))

    full = sum(1 for r in report if r[2] == CHEST_SLOTS)
    if a.no_junk:
        print("  un slot par item et par coffre, slots restants vides (--no-junk)")
    else:
        print("  un slot par item et par coffre, slots restants remplis avec %s%s : %d/%d coffres à 54 slots"
              % (junk, " renommé « %s »" % JUNK_NAME if JUNK_NAME else "", full, len(report)))
    strict = sum(1 for r in report if r[4] == "strict")
    print("  coffres signal %d ET -1 item => %d : %d/%d" % (SIGNAL, SIGNAL - 1, strict, len(report)))
    for c, n_items, n_slots, added, mode, real, rem_ok, n_ns in report:
        if not a.no_junk and n_slots < CHEST_SLOTS:
            print("  ! coffre %d : %d/%d slots occupés (%d items, %d non empilables)"
                  % (c, n_slots, CHEST_SLOTS, n_items, n_ns))
        if mode == "relaxed":
            print("  ~ coffre %d : signal %d OK, mais retirer 1 item ne fait pas toujours tomber à %d"
                  % (c, real, SIGNAL - 1))
        elif mode == "fail" or real != SIGNAL:
            print("  ! coffre %d : signal %d au lieu de %d (%d items non empilables)"
                  % (c, real, SIGNAL, n_ns))
    if st["placeholders"]:
        print("  ! %d entrées item_id sont encore des nombres : remplacées par l'item poubelle %s. "
              "Remplace-les par de vrais IDs%s puis relance."
              % (st["placeholders"], junk,
                 " (menu déroulant du fichier %s)" % os.path.basename(xlsx_created or xlsx_local)
                 if (xlsx_created or xlsx_local) else ""))


if __name__ == "__main__":
    main()
