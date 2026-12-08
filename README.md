# XOR-encoder-script
Tools to get XOR mapping for XOR encoder.

## Générer le litematic

```
python xor_litematic_versioned.py <bits> [--patterns default|no-adjacent] [--version 1.21.4] [--signal 2] [--refresh]
```

Sortie : `<bits>_bit_XOR.litematic` (observers + double coffres configurés, comparateur = 2).

### Jeu de patterns (`--patterns`)

| Valeur | Patterns | Fichiers | Sortie |
|---|---|---|---|
| `default` (défaut) | patterns d'origine | racine du dépôt (`8 bit XOR - Encoder.csv`...) | `8_bit_XOR.litematic` |
| `no-adjacent` | deux patterns consécutifs n'ont jamais un 1 dans la même colonne | dossier `no-adjacent/` (8, 9, 10 et 11 bits) | `8_bit_XOR_no-adjacent.litematic` |

```
0011        1100
1100   OK   1000   interdit (colonne 1 : deux 1 l'un derrière l'autre)
```

Chaque jeu a ses propres CSV et son propre classeur `.xlsx` (`<bits> bit XOR - Mapping (no-adjacent).xlsx`) :
les deux ne se mélangent jamais. Le script vérifie l'absence de 1 superposés en mode `no-adjacent`.

### Contenu des coffres

Chaque item choisi occupe **un seul slot** par coffre. Les slots restants **et** les codes pas encore choisis
dans le mapping sont remplis avec l'**item poubelle** : `minecraft:stone` renommée **« dummies »** par défaut.
Une vraie stone choisie dans le mapping reste une stone normale (sans nom). Les quantités des items empilables
(poubelle comprise) sont ajustées pour que le comparateur lise exactement le signal demandé (2 par défaut) et
retombe au signal inférieur si on retire 1 item.

| Option | Effet |
|---|---|
| `--junk cobblestone` | change l'item poubelle (défaut `stone`) |
| `--junk-name "autre nom"` | change son nom (défaut `dummies`) ; `--junk-name ""` retire le renommage |
| `--no-junk` | laisse les slots restants vides |

Les valeurs par défaut se règlent aussi en haut du script (`JUNK_ITEM`, `JUNK_NAME`).

### Choisir les items avec un menu déroulant (.xlsx)

Quand les CSV sont téléchargés (premier lancement, ou `--refresh`), le script crée dans ton dossier courant
`<bits> bit XOR - Mapping.xlsx` (aussi possible à la demande avec `--xlsx`) :

- feuille **Mapping** : le CSV tel quel ; dans la colonne A, chaque code a un **menu déroulant** pour choisir
  l'ID d'item (tu peux aussi taper pour filtrer) ;
- feuille **Items** : la liste des IDs de la version choisie avec `--version` (stack 64 / 16 / 1).

**Un item déjà choisi n'est plus proposé** et ne peut plus être retapé : la liste du menu vient de la colonne E de la
feuille *Items*, recalculée par formules à partir des items encore absents de *Mapping*. Un doublon collé
(le collage contourne la validation) est surligné en rouge. Pour un item modé, ajoute son ID en bas de la
colonne A de la feuille *Items*. Une case vidée redevient un placeholder (item poubelle).

Enregistre en `.xlsx` puis relance le script : s'il trouve ce fichier, il le lit **à la place du CSV**.
Un item choisi deux fois est aussi signalé par le script. Un `.xlsx` existant n'est jamais écrasé par
`--refresh` ; `--xlsx` le **reconstruit en gardant tes choix** (une sauvegarde « (sauvegarde).xlsx » est créée),
utile pour récupérer une nouvelle version du classeur ou changer de `--version`. Pour mettre le mapping rempli
dans le dépôt, exporte la feuille *Mapping* en CSV (même format que l'original).

### Installation : deux façons, au choix

**1. Un seul fichier** — télécharge uniquement `xor_litematic_versioned.py`. Au premier lancement, le script
récupère tout seul ce dont il a besoin depuis ce dépôt (CSV du nombre de bits demandé, liste d'items de la
version demandée) et le garde en cache (`~/.cache/xor-litematic/`). Les lancements suivants sont instantanés
et fonctionnent hors ligne.

**2. Cloner le dépôt** — `git clone` une fois, puis `git pull` pour mettre à jour.

Dans les deux cas, un fichier présent en local (dossier courant ou dossier du script) est toujours utilisé en
priorité : tu peux donc modifier ton `Mapping.csv` (remplacer les nombres par de vrais IDs d'items) sans rien
d'autre à faire. `--refresh` force le re-téléchargement depuis GitHub (ignore le cache).

### Listes d'items par version

`items/<version>.json` contient, pour une version Java, tous les items classés par taille de stack (`1`, `16`,
`64`) ainsi que la DataVersion. C'est le seul format que le script lit.

Deux sources, par ordre de priorité (voir `tools/update_items.py`) :

1. **Les feuilles Google Sheets de la communauté**, listées dans `tools/sheets.json` (version -> ID de la feuille).
   L'outil lit l'onglet `Item List` (colonnes `Id` et `Stackability`) via l'export CSV, qui fonctionne tant que
   la feuille est partagée en lecture avec « Toute personne disposant du lien ».
2. **[PrismarineJS/minecraft-data](https://github.com/PrismarineJS/minecraft-data)** pour les versions sans feuille :
   le script principal le récupère tout seul au moment de l'utilisation (puis le garde en cache), donc rien à
   commiter pour ces versions.

Quand les deux existent pour une version, l'outil affiche aussi les différences entre la feuille et minecraft-data
(items manquants, tailles de stack divergentes). Une feuille illisible ne remplace jamais un fichier existant.

Pour ajouter une version : ajoute une ligne dans `tools/sheets.json` (`"applies_to": ["1.21.1"]` pour réutiliser
la même feuille pour d'autres versions), puis lance le workflow ou la commande ci-dessous.

```
python tools/update_items.py --all          # toutes les versions de tools/sheets.json
python tools/update_items.py 1.21.4 26.3    # certaines versions (feuille si elle existe, sinon minecraft-data)
python tools/update_items.py --all --mcdata # + toutes les versions minecraft-data (optionnel)
```

Mise à jour automatique chaque semaine par `.github/workflows/update-items.yml` (ou à la main : onglet *Actions* ->
*Update item lists* -> *Run workflow*). Une liste maison au même format, déposée dans `items/`, prend le dessus sur
celle téléchargée.
