#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Met à jour items/<version>.json : liste de tous les items de Minecraft Java avec leur taille
de stack (1 / 16 / 64) et la DataVersion, pour chaque version.

    python tools/update_items.py --all              # toutes les versions de tools/sheets.json
    python tools/update_items.py 1.21.4 26.1        # certaines versions (feuille si elle existe, sinon minecraft-data)
    python tools/update_items.py --all --mcdata     # + toutes les versions minecraft-data >= --min

Le script principal sait aussi récupérer minecraft-data tout seul pour une version sans feuille ;
il n'est donc pas nécessaire de les commiter dans items/.

Sources, par ordre de priorité :
  1. tools/sheets.json : feuilles Google Sheets de la communauté (colonnes "Id" et "Stackability"),
     lues via leur export CSV public ("Toute personne disposant du lien" suffit) ;
  2. PrismarineJS/minecraft-data (items + stackSize) pour les autres versions.
La DataVersion vient du manifeste officiel Mojang. Le résultat est déterministe (pas de date) : relancer sans nouvelle version
ne modifie aucun fichier. Bibliothèque standard uniquement.
"""
import argparse
import csv
import io
import json
import os
import re
import sys
from urllib.error import HTTPError, URLError
from urllib.parse import quote
from urllib.request import Request, urlopen

MCDATA = "https://raw.githubusercontent.com/PrismarineJS/minecraft-data/master/data"
MOJANG_MANIFEST = "https://piston-meta.mojang.com/mc/game/version_manifest_v2.json"
OUT_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "items")


def fetch_json(url):
    req = Request(url, headers={"User-Agent": "xor-litematic-updater/1.0"})
    with urlopen(req, timeout=30) as r:
        return json.loads(r.read().decode("utf-8"))


SHEETS_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "sheets.json")
SHEET_TAB = "Item List"


def fetch_text(url):
    req = Request(url, headers={"User-Agent": "xor-litematic-updater/1.0"})
    with urlopen(req, timeout=60) as r:
        return r.read().decode("utf-8-sig")


def parse_stack(text):
    t = text.strip().lower()
    if not t:
        return None
    if "unstack" in t or t.startswith("non") or t in ("1", "no"):
        return 1
    m = re.search(r"\d+", t)
    if m and int(m.group()) in (1, 16, 64):
        return int(m.group())
    return None


def parse_sheet_csv(text):
    """CSV d'une feuille -> {'stone': 64, ...}. Lève ValueError listant les lignes douteuses."""
    rows = list(csv.reader(io.StringIO(text)))
    head = None
    for i, r in enumerate(rows):
        low = [c.strip().lower() for c in r]
        if "id" in low and any(c.startswith("stack") for c in low):
            head, hi = low, i
            break
    if head is None:
        raise ValueError("colonnes 'Id' et 'Stackability' introuvables")
    c_id = head.index("id")
    c_st = next(i for i, c in enumerate(head) if c.startswith("stack"))
    out, problems = {}, []
    for n, r in enumerate(rows[hi + 1:], start=hi + 2):
        if len(r) <= max(c_id, c_st):
            continue
        item = r[c_id].strip().lower()
        if not item:
            continue
        if item.startswith("minecraft:"):
            item = item[len("minecraft:"):]
        size = parse_stack(r[c_st])
        if not re.fullmatch(r"[a-z0-9_]+", item) or size is None:
            problems.append("ligne %d : id=%r stackability=%r" % (n, r[c_id], r[c_st]))
            continue
        if item in out and out[item] != size:
            problems.append("ligne %d : %s en double avec des tailles différentes" % (n, item))
        out[item] = size
    if problems:
        raise ValueError("%d ligne(s) invalide(s) :\n    " % len(problems) + "\n    ".join(problems[:15]))
    if not out:
        raise ValueError("feuille vide")
    return out


def download_sheet(entry):
    urls = []
    if entry.get("csv_url"):
        urls.append(entry["csv_url"])
    else:
        sid = entry["id"]
        tab = entry.get("tab", SHEET_TAB)
        urls.append("https://docs.google.com/spreadsheets/d/%s/gviz/tq?tqx=out:csv&sheet=%s" % (sid, quote(tab)))
        urls.append("https://docs.google.com/spreadsheets/d/%s/export?format=csv&gid=%s" % (sid, entry.get("gid", 0)))
    last = None
    for u in urls:
        try:
            return parse_sheet_csv(fetch_text(u))
        except (HTTPError, URLError, TimeoutError, OSError, ValueError) as exc:
            last = exc
    raise RuntimeError(last)


def mcdata_sizes(paths, version):
    p = paths.get(version, {}).get("items")
    if not p:
        return None
    return {it["name"]: it["stackSize"] for it in fetch_json("%s/%s/items.json" % (MCDATA, p))
            if it.get("name") and it.get("stackSize") in (1, 16, 64)}


def compare(sheet, ref):
    only_sheet = sorted(set(sheet) - set(ref))
    only_ref = sorted(set(ref) - set(sheet))
    diff = sorted(k for k in set(sheet) & set(ref) if sheet[k] != ref[k])
    return only_sheet, only_ref, diff


def vtuple(v):
    return tuple(int(x) for x in v.split("."))


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("versions", nargs="*", help="versions Java (ex. 1.21.4)")
    ap.add_argument("--all", action="store_true", help="toutes les versions qui ont une feuille")
    ap.add_argument("--mcdata", action="store_true", help="avec --all : ajoute aussi les versions minecraft-data")
    ap.add_argument("--min", default="1.13", help="version minimale avec --all --mcdata (défaut 1.13)")
    ap.add_argument("--no-sheets", action="store_true", help="ignore tools/sheets.json (minecraft-data seul)")
    a = ap.parse_args()

    paths = fetch_json(MCDATA + "/dataPaths.json")["pc"]
    known = fetch_json(MCDATA + "/pc/common/versions.json")
    releases = [v for v in known if re.fullmatch(r"\d+(\.\d+)+", v)]
    sheets = {}
    if os.path.isfile(SHEETS_FILE) and not a.no_sheets:
        with open(SHEETS_FILE, encoding="utf-8") as f:
            for v, entry in json.load(f)["sheets"].items():
                for target in [v] + entry.get("applies_to", []):
                    sheets[target] = (v, entry)
    if a.all:
        extra = {v for v in releases if vtuple(v) >= vtuple(a.min)} if a.mcdata else set()
        versions = sorted(extra | set(sheets), key=vtuple)
    else:
        versions = a.versions
    if not versions:
        ap.error("donne des versions ou --all")

    try:
        manifest = {v["id"]: v["url"] for v in fetch_json(MOJANG_MANIFEST)["versions"]}
    except (HTTPError, URLError, TimeoutError, OSError) as exc:
        print("! manifeste Mojang injoignable (%s) : data_version laissée à null" % exc)
        manifest = {}

    os.makedirs(OUT_DIR, exist_ok=True)
    for v in versions:
        source = "PrismarineJS/minecraft-data"
        flat = None
        if v in sheets:
            sheet_ver, entry = sheets[v]
            try:
                flat = download_sheet(entry)
                source = "google-sheet:%s" % (entry.get("id") or "csv_url")
                ref = mcdata_sizes(paths, v)
                if ref:
                    o_s, o_r, d = compare(flat, ref)
                    print("  %s : feuille vs minecraft-data -> %d seulement dans la feuille, %d seulement dans "
                          "minecraft-data, %d tailles différentes" % (v, len(o_s), len(o_r), len(d)))
                    for lbl, lst in (("feuille seule", o_s), ("mc-data seul", o_r), ("taille", d)):
                        if lst:
                            print("      %s : %s%s" % (lbl, ", ".join(lst[:6]), " ..." if len(lst) > 6 else ""))
            except (RuntimeError, ValueError) as exc:
                print("! %s : feuille inutilisable (%s)%s" % (v, exc, " -> fichier existant conservé"
                      if os.path.isfile(os.path.join(OUT_DIR, v + ".json")) else ""))
                if os.path.isfile(os.path.join(OUT_DIR, v + ".json")):
                    continue
                flat = None
        if flat is None:
            flat = mcdata_sizes(paths, v)
            if flat is None:
                print("- %s : absente de minecraft-data et sans feuille, ignorée" % v)
                continue
        sizes = {"1": [], "16": [], "64": []}
        for n, sz in flat.items():
            sizes[str(sz)].append(n)
        for k in sizes:
            sizes[k].sort()

        data_version = None
        if v in manifest:
            try:
                data_version = fetch_json(manifest[v]).get("world_version")
            except (HTTPError, URLError, TimeoutError, OSError):
                pass
        # conserve une data_version déjà connue si le réseau Mojang est indisponible
        out = os.path.join(OUT_DIR, v + ".json")
        if data_version is None and os.path.isfile(out):
            with open(out, encoding="utf-8") as f:
                data_version = json.load(f).get("data_version")

        doc = {"minecraft_version": v, "data_version": data_version,
               "source": source, "stack_sizes": sizes}
        text = json.dumps(doc, indent=0, separators=(",", ":"), ensure_ascii=False) + "\n"
        if os.path.isfile(out) and open(out, encoding="utf-8").read() == text:
            print("= %s : inchangé" % v)
        else:
            with open(out, "w", encoding="utf-8", newline="\n") as f:
                f.write(text)
            print("+ %s : %d items (%d non empilables, %d à 16), data_version=%s"
                  % (v, sum(map(len, sizes.values())), len(sizes["1"]), len(sizes["16"]), data_version))


if __name__ == "__main__":
    main()
