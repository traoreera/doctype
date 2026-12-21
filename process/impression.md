# Impression et PDF : spécification

**Spécification, 27 oct. 2026.** Ce fichier est le contrat à tenir.

**Fait à ce jour :** le vocabulaire des blocs et le rendu HTML pur (`printing.py`, §3/§4), les refus au
chargement (§8), le gabarit FABRIQUÉ (§2), le chargement des gabarits livrés par un plugin
(`registry.load_print_templates`, exposé au canal `doctype_registry`), la validation de l'habillage
d'organisation (`overrides.validate_print_override`, `KIND_PRINT`), **les trois routes et les trois actions
IPC** (`print_service.py`, `api/print.py`, §7) avec la résolution des images en `data:`, le papier à en-tête
(`Letter Head` lu en contexte système, fond PDF superposé) et la couche mince du moteur (`pdf.py`). Tests :
`tests/unit/test_printing.py` (le pur), `tests/unit/test_print_service.py` (la base), et
`tests/integration/test_print_api.py` (un vrai hôte, un vrai plugin qui livre ses gabarits).

Et l'étape 4 : les extras `[pdf]` et le test fumigène (`tests/unit/test_pdf_engine.py`), que la CI installe
toujours pour qu'il tourne au moins là.

Et l'étape 5 : le Desk (`PrintDialog.vue`, entrée « Imprimer… » du menu « ⋯ » de la fiche), avec sa preuve en
Chromium (`ui/e2e/print.e2e.mjs`).

Et les étapes 6 et 7 : le DocType `Letter Head` livré avec le plugin `system`, et l'éditeur de gabarits
(`#/print/<Type>`), devenu le 29 oct. un éditeur FAÇON TRAITEMENT DE TEXTE avec images placées librement (§12).

**Depuis le 4 nov. (§14), le papier à en-tête est UN PDF de fond, et rien d'autre** : celui de l'organisation
(Paramètres › Général), ou celui d'un gabarit qui en a un. Le DocType `Letter Head` décrit plus bas (§5, étape 6)
a été RETIRÉ ; ce qui en est dit reste pour l'histoire.

Et le 4 nov. (§13) : le TÉLÉVERSEMENT du fond PDF depuis l'écran, la galerie des STYLES DE TABLEAU, et un
allègement de l'éditeur, du code et du PDF. La question qui bloquait le fond — « à quoi le fichier est-il
rattaché ? » — a reçu la réponse que les images de §12 avaient déjà donnée : ni à `Letter Head`, ni à un champ de
document, mais au TYPE, par le champ réservé `_print` (§13).

Une facture qu'on ne peut pas imprimer n'est pas une facture — elle ne sort pas de l'entreprise, et les mentions
obligatoires n'existent nulle part. Le besoin est réglementaire, pas cosmétique. Il ne figurait dans aucune de nos
listes (ni les 7 points d'`erp-doctypes.md`, ni le chemin d'`etat.md`), seulement à l'état de projet dans
`palier70.md` (« Formats d'impression », « Impression PDF », phases F/L). C'était un trou de cadrage.

## 0. Ce qui a été vérifié avant de concevoir

Mesuré, pas supposé — et deux de ces points corrigent ce que je croyais :

| Fait | Source |
|---|---|
| `frappe/frappe` est **MIT**, `frappe-ui` est **MIT** | API GitHub (`repos/…/license`) |
| `erpnext` est **GPL-3.0** : rien à en reprendre | idem |
| wkhtmltopdf **n'est plus une option** chez Frappe | `frappe/utils/pdf.py` |
| Chromium est le défaut (`pdf_generator="chrome"`), **PlutoPrint** l'alternative | idem + `print_settings.json` |
| **PlutoPrint** : MIT, wheels binaires précompilés, `pip install`, Python ≥3.10 | PyPI |
| PlutoPrint ne sait pas : **CSS grid**, **JavaScript**, codes-barres | `frappe/utils/pdf_generator/pluto.py` (`plutoprint_blockers`) |
| Notre schéma n'a **aucune** propriété d'impression par champ, ni papier à en-tête | le dépôt |
| `pypdf` : **BSD-3**, **Python pur**, superpose des pages | PyPI |

**Et PlutoPrint a été ÉPROUVÉ**, le 27 oct., sur une facture écrite comme notre générateur l'écrirait (flux et
tableaux, aucun CSS grid) — pas seulement lu dans la documentation de Frappe :

| Question | Résultat mesuré |
|---|---|
| Installation sur notre Python | wheel **`cp314`** manylinux, `pip install` sans build — **20,5 Mo** (moteur embarqué), `pypdf` 409 Ko |
| Répétition de l'en-tête de tableau | **oui** : 300 lignes, 11 pages, en-tête présent sur les 10 pages de tableau et sur elles seules |
| Saut de page explicite (`page-break-before`) | **oui** |
| Interdiction du réseau | **oui**, par `Book.custom_resource_fetcher` : notre `fetch_url` lève, PlutoPrint avertit et **continue le rendu sans la ressource** (et le 28 oct. : **sans** ce récupérateur le moteur fait vraiment la requête — voir §6) |
| Superposition d'un fond PDF (`pypdf`) | **oui** : fond sous le contenu, sur toutes les pages, pied du fond conservé |

**Deux mesures de plus, le 28 oct.**, faites en écrivant les routes (plutoprint 0.23.0, pypdf 6.21.3) — les deux
changent la conception, c'est pourquoi elles sont ici et pas seulement dans `pdf.py` :

| Question | Résultat mesuré | Conséquence |
|---|---|---|
| `@page{size:…;margin:…}` de NOTRE feuille de style est-il suivi ? | **oui**, format et marges (A5, Letter, `landscape`, et 5 pages contre 7 selon la marge) | `Book()` n'a aucun réglage de géométrie : `printing.py` reste la SEULE source de la mise en page. Piège : `Book.get_page_size()` rend le défaut du livre et non la taille résolue — seuls `get_page_size_at(0)` et la `mediabox` du PDF disent vrai |
| une URL `data:` passe-t-elle par le récupérateur de ressources ? | **non** : PlutoPrint la décode lui-même, `fetch_url` n'est jamais appelé | refuser TOUT dans `fetch_url` et incorporer les images **cohabitent**. Ce n'était pas acquis : le verrou de §6 aurait pu interdire le logo du papier à en-tête |

Et surtout, le 28 oct., **le HTML que NOTRE générateur produit** (plus une facsimilé écrite à la main comme le
27) a été imprimé pour de vrai : une facture de 139 lignes groupées en 3 dépôts avec sous-totaux, un bloc
`totals`, un `page_break` et un pied de page. Résultat : **6 pages A4**, l'en-tête du tableau répété sur les
**5** pages de tableau et **pas** sur la 6e (celle d'après le saut), les sous-totaux par groupe, le pied présent,
et **aucune ressource externe demandée** (`fetch_url` jamais appelé). La chaîne complète est donc vérifiée, pas
seulement ses morceaux.

Le code du framework étant MIT, en reprendre est permis en conservant la notice de copyright dans les portions
reprises. Ce n'est pourtant pas ce qui est proposé ici : voir §9.

## 1. Décision — le moteur est PlutoPrint, en dépendance OPTIONNELLE

`pip install plutoprint` : MIT, wheels précompilés, aucun binaire système, pas de Chromium dans l'image. C'est
ce qui rend l'arbitrage léger, alors qu'il paraissait lourd.

Ses limites tombent juste :

- **pas de JavaScript** — c'est déjà notre position partout (vocabulaire fermé, code confiné aux plugins) ;
- **pas de CSS grid** — contrainte d'écriture, et c'est NOUS qui produisons la feuille de style à partir des
  blocs : on écrit en flux et en tableaux, point ;
- **pas de codes-barres** — hors périmètre v1 (§8).

Optionnelle, et déclarée comme telle : absente, les routes d'impression répondent `503 pdf_engine_missing`
nommant le paquet, et l'APERÇU HTML continue de fonctionner. Un repli Chromium reste possible plus tard, comme
chez Frappe, mais **n'est pas livré** : une seule voie à tenir.

**Seconde dépendance optionnelle : `pypdf`** (BSD-3, **Python pur**, vérifié sur PyPI), pour le fond PDF de §5.
Elle ne sert qu'à superposer des pages ; absente, un gabarit à fond PDF répond `503 pdf_engine_missing` et les
autres impriment normalement.

Réserve assumée : PlutoPrint est en **0.23.0**, un projet jeune. La dépendance optionnelle et la séparation
HTML/PDF (§3) sont la précaution — pas un accident. D'où l'épinglage au MINEUR dans `pyproject.toml`
(`>=0.23.0,<0.24.0`) : chaque 0.x+1 doit être re-mesuré, pas adopté à l'aveugle, parce que trois faits dont la
conception dépend sont des comportements du moteur et non des garanties contractuelles.

**L'extra, et pourquoi la CI l'installe toujours** (étape 4). `pip install "xcore-doctype[pdf]"` ou
`make install-pdf` ; hors de `make install` à dessein (le moteur embarqué pèse une vingtaine de méga-octets, et
une instance qui n'imprime pas ne les porte pas). Mais la CI fait `poetry install --extras pdf` : un test
fumigène qui s'ignore PARTOUT ne vérifie rien, et celui-ci est précisément ce qui détectera qu'une version du
moteur a changé un de ces comportements.

**Ce que le test fumigène a attrapé en s'écrivant**, et qui justifie sa forme :

- un PNG tapé à la main était **invalide** (libpng le refusait) et l'image était perdue **silencieusement** :
  PlutoPrint avertit et continue, donc le PDF amputé sort quand même. La vérification « le PDF avec image est
  plus gros » l'avait laissé passer — à six octets près, le document sans image était même plus gros. Le test
  lit maintenant l'**XObject image** du PDF produit, par le dictionnaire `/Resources` et non par `page.images`
  (qui exigerait Pillow). Leçon générale : contre un moteur qui dégrade au lieu d'échouer, une mesure indirecte
  ne prouve rien.
- un `page_break` en **dernier** bloc n'ouvre **aucune** page — il n'y a rien à y mettre. C'est le bon
  comportement (pas de page blanche à la fin d'une facture), et il est désormais écrit comme tel.
- `pdf.overlay` **plantait** sur un fond illisible (vide ou tronqué), parce que le garde-fou venait après la
  lecture. Un fond abîmé rend maintenant le contenu inchangé : la règle du papier à en-tête absent, pour la
  même raison. Le contenu, lui, vient de notre moteur — son illisibilité serait un défaut et remonte.

## 2. Décision — un gabarit vit sur DEUX niveaux, comme un formulaire

Exactement la séparation déjà en place pour les formulaires et les espaces (§3.5) :

- **livré par un plugin** : `<plugin>/print/*.yaml`, chargé par
  `doctype_registry.load_print_templates(self.ctx.name, dir)` APRÈS `load_dir` (les blocs visent ses champs).
  Non modifiable à l'écran, versionné avec le plugin.
- **celui de l'organisation** : un habillage en base, nouveau `kind` `print` de `xdt_layout_override`, cible
  `<DocType>:<nom du gabarit>` (une seule orthographe : voir la précision 1 de §7). Il PRIME sur celui du
  plugin, à nom de gabarit égal ; sous un autre nom, les deux niveaux coexistent dans le menu.

Et **à défaut, un gabarit est FABRIQUÉ** à partir du `layout` du DocType, comme le moteur fabrique déjà un
espace de travail ou un tableau de bord : aucun document n'est jamais inimprimable.

Pourquoi en base pour l'organisation : un gabarit de facture est propre à l'entreprise (ses mentions, son
ordre, son en-tête), pas au plugin ; et le registre est global au processus, donc un fichier déposé par un
tenant servirait à tous (le raisonnement de §3.5).

## 3. Décision — la génération du HTML est PURE, le PDF est une étape mince

`printing.py` reçoit un DocType compilé, les données d'un document, un gabarit et un papier à en-tête ; il rend
une **chaîne HTML**. Il ne touche ni la base, ni les droits, ni PlutoPrint.

C'est le découpage de `mapping.py` (la logique pure) contre `document.py` (ce qui exige la base), et il se
justifie pareil : l'HTML se teste sur des dictionnaires, à la ligne près, sans binaire ni instance. Le PDF
devient une fonction d'une ligne utile, testée par un seul test fumigène qui s'ignore si le paquet est absent.

## 4. Le vocabulaire des blocs — FERMÉ, et sans code

Sept blocs, qui couvrent une facture, un reçu, un bon de livraison. Aucun n'exécute quoi que ce soit.

```yaml
# doctypes/accounts/print/sales_invoice.yaml   (ou habillage d'organisation)
schema_version: 1
doctype: Sales Invoice
name: standard                 # plusieurs gabarits par type : « standard », « duplicata »…
label: Facture
letterhead: default            # un `Letter Head`, ou `none`
page: {size: A4, orientation: portrait, margins: {top: 20, bottom: 20, left: 15, right: 15}}
blocks:
  - {type: title, text: "Facture {{ doc.name }}"}
  - {type: fields, columns: 2, fields: [customer, posting_date, due_date, company]}
  - type: table
    field: items
    style: bordered          # bordered | ruled | plain
    density: normal          # compact | normal
    repeat_header: true      # l'en-tête se répète à chaque page
    group_by: warehouse      # facultatif : regroupe les lignes
    subtotal: [qty, amount]  # facultatif : un sous-total par groupe, sur ces colonnes
    columns:
      - {field: item_code, width: 40}
      - {field: qty, align: right, width: 15}
      - {field: rate, align: right, width: 20}
      - {field: amount, align: right, width: 25, label: Montant}
  - {type: totals, fields: [total, total_taxes_and_charges, grand_total]}
  - {type: text, text: "{{ doc.printing_terms }}"}
  - {type: spacer}
  - {type: page_break}
```

**La substitution est celle qui existe déjà**, celle des règles de notification : vocabulaire clos
(`{{ doc.<champ> }}`, `{{ doctype }}`, `{{ name }}`), motif linéaire, valeurs rendues en **texte échappé**,
bornées, et **jamais** un champ Password, Table, JSON, TextEditor ni un fichier. On réutilise le code testé ;
on n'ouvre pas Jinja. C'est la même décision que pour `compute:` (§3.7) : le besoin est un gabarit, pas un
langage.

**Les sous-totaux sont un calcul FERMÉ, pas une expression.** `group_by` nomme un champ de la LIGNE et
`subtotal` des colonnes numériques : le rendu somme en `decimal.Decimal`, donc exactement, et rend la valeur à
l'échelle du champ (la règle de `compute:`, §3.7 du programme — on ne fait pas entrer un flottant dans un
montant). Aucune autre agrégation, aucune expression : ni moyenne libre, ni condition. `group_by` sur un champ
Decimal, Table ou fichier est refusé au chargement.

**La répétition de l'en-tête vient du CSS paginé** (`thead` en `table-header-group`), pas de notre code, et
elle est **vérifiée** (§0 : 11 pages, en-tête partout où le tableau passe). Le cumul reporté (« à reporter » en pied de page, « report »
en tête de la suivante) est un autre problème : il exige de savoir OÙ le moteur coupe, ce qu'un HTML généré
ignore. Il demanderait un rendu en deux passes ou un moteur qui rappelle à chaque saut — donc une étude, pas
une option (§9).

**Pas de nouvelles propriétés de champ.** Frappe a besoin de `print_hide` parce qu'il génère tout
automatiquement ; nos blocs **nomment** ce qu'ils impriment, donc la question ne se pose pas. Seul le gabarit
FABRIQUÉ (§2) doit choisir, et il le fait par TYPE : il saute les Password, Image, Attach, JSON, TextEditor et
les champs `hidden`. Aucun ajout au schéma.

## 5. Le papier à en-tête

Un DocType `Letter Head` du plugin `system` (comme `Notification Rule`) : `name`, `image` (un fichier
`xdt_file`), `footer_text`, `is_default`, `disabled`. C'est de la donnée par organisation, donc un DocType et
pas un fichier. Un gabarit le désigne par son nom ; `default` prend celui marqué par défaut.

**Et il peut être un PDF** — c'est le « template importé en PDF » : l'entreprise fournit le PDF de son papier à
en-tête ou d'un formulaire préimprimé, et nos blocs s'impriment PAR-DESSUS.

```yaml
letterhead:
  pdf: lettre_entete.pdf       # un fichier xdt_file du tenant, jamais une URL
  pages: first                 # first | all : le fond sur la 1re page, ou sur toutes
  offset: {top: 45, bottom: 25}  # les zones (en mm) que le fond occupe : le contenu s'y interdit
```

Mécanique : on rend notre HTML en PDF (PlutoPrint) avec des marges qui réservent `offset`, puis on superpose le
fond avec `pypdf` (page fusionnée). Le fond est LU comme un fichier du tenant par le service de fichiers — pas
une URL, pas un chemin (§6). Un PDF de fond à plusieurs pages avec `pages: all` se répète ou s'aligne page à
page : à préciser à l'implémentation (le cas d'usage réel est une page unique répétée).

Ce qui est écarté : **déduire un gabarit depuis un PDF** (lire sa mise en page et en reconstruire les blocs).
L'analyse de mise en page n'est pas fiable par nature, et rendrait un gabarit approximatif à refaire
entièrement à la main (§9).

## 6. Droits, et ce que l'impression ne doit pas devenir

**Imprimer exige deux droits.** Il faut pouvoir LIRE le document dans son périmètre et posséder le grant `print`
du DocType. Une absence de lecture ou un document hors périmètre reste indistinguable d'un document absent ; sans
le grant `print`, un lecteur reçoit `403`. L'éditeur de gabarits requiert en plus le droit `write`.

**Le rendu n'accède pas au réseau.** C'est le point de sécurité central : un moteur HTML qui suit les URL d'un
gabarit est une faille SSRF, et le gabarit vient de l'organisation.

Deux verrous — et **l'ordre d'importance que j'avais écrit était faux**, la mesure du 28 oct. l'a renversé :

1. toute URL externe est refusée au CHARGEMENT du gabarit (§8), et une image est résolue par NOUS — seulement
   un fichier `xdt_file` du même tenant, lu par le service de fichiers ;
2. et à l'exécution, `Book.custom_resource_fetcher` donne la main sur CHAQUE résolution : notre `fetch_url`
   refuse tout ce qui n'est pas déjà incorporé.

J'avais présenté le second comme « une ceinture en plus de la bretelle ». **C'est l'inverse : c'est lui la
barrière.** Mesuré en écrivant l'étape 4 — le binaire de PlutoPrint embarque **libcurl** et toute sa pile TLS
(openssl, krb5, nghttp2, libpsl, libssh…), et **sans** notre récupérateur il effectue réellement la requête :
un serveur d'essai sur `127.0.0.1` la reçoit. Avec lui, aucune. Le refus au chargement est un contrôle STATIQUE
sur ce qu'un gabarit déclare ; le récupérateur voit chaque URL que le HTML contient au moment du rendu. Les deux
restent, mais c'est le second qu'il ne faut jamais retirer, et il est désormais prouvé par un test qui COMPTE
les requêtes reçues par un serveur local (`test_pdf_engine.TestTheRendererHasNoNetwork`, rien ne sort de la
machine : on ne sonde pas un hôte distant pour vérifier une règle de sécurité).

**Conséquence de licence, et deuxième bénéfice imprévu de la dépendance optionnelle.** Ce binaire embarque des
bibliothèques sous copyleft faible (libidn2 et libunistring en LGPL-3+, libssh en LGPL-2.1) à côté des MIT/BSD.
Nous n'en redistribuons **rien** : notre wheel ne contient pas plutoprint, il déclare l'extra, et c'est
l'opérateur qui l'installe depuis PyPI (vérifié dans les métadonnées du wheel : `Provides-Extra: pdf`,
`Requires-Dist: plutoprint … ; extra == "pdf"`). Notre posture de licence est donc inchangée — ce qui n'était
pas la raison du choix optionnel, mais en est un effet heureux.

**Rien n'est écrit.** `GET` ne stocke pas. L'archivage du PDF (obligation légale sur une facture) est un geste
distinct, explicite, et reste dehors en v1 (§8).

## 7. Les routes

- `GET /print/{doctype}/{name}?template=&letterhead=` → `{html}`. L'aperçu : fonctionne sans PlutoPrint.
- `GET /print/{doctype}/{name}/pdf?template=&letterhead=` → le PDF (`application/pdf`, en pièce jointe).
  Sans le paquet : `503 pdf_engine_missing`.
- `GET /print-templates/{doctype}` → les gabarits disponibles pour ce type (livrés + organisation + fabriqué),
  filtrés par les droits, pour que le Desk peuple son menu « Imprimer ».
- Actions IPC jumelles : `doc.print`, `doc.print.pdf`, `doc.print.templates`.

**Trois précisions que l'écriture a imposées** (28 oct., `print_service.py`) :

1. **La cible d'un habillage est toujours `<DocType>:<nom du gabarit>`** (`print_service.target_of`), jamais
   `<DocType>` seul. §2 offrait les deux orthographes ; en garder deux voulait dire qu'une organisation ajoutant
   un « duplicata » à côté de son « standard » n'aurait plus la même cible pour les deux, donc une reprise de
   données le jour où un second gabarit apparaît. Une seule orthographe, dès maintenant.
2. **Le papier à en-tête se lit en contexte SYSTÈME, sur une liste FERMÉE de champs** (`LETTERHEAD_FIELDS`) —
   le précédent exact de `preferences.py`. Autrement, un commercial qui lit les factures mais n'a aucun grant
   sur `Letter Head` imprimerait sans en-tête : l'en-tête est de la présentation d'entreprise, pas un document
   métier. Et un en-tête absent, désactivé, ou un plugin `system` pas encore installé **n'est jamais une
   erreur** : on imprime sans. Une facture ne devient pas inimprimable parce qu'une ligne d'en-tête a été
   supprimée — les mentions obligatoires sont dans les BLOCS.
3. **`name: default` est un sentinelle** (« celui que l'organisation a marqué par défaut »), avec repli sur un
   document nommé littéralement « default » s'il n'y en a aucun de marqué : le sentinelle ne crée donc pas
   d'impasse. C'est le choix déjà fait pour `login_url: auth` dans `api/desk.py`. La requête peut remplacer ce
   que le gabarit dit (`?letterhead=`), et `none` imprime sans en-tête.

## 7 bis. Le Desk (étape 5), et deux bugs que seul un vrai navigateur a montrés

`PrintDialog.vue`, ouvert par « Imprimer… » dans le menu « ⋯ » de la FICHE. Pas depuis la liste : imprimer
plusieurs documents d'un coup est un rendu MULTI-documents, donc une autre fonctionnalité (§9), pas une case à
cocher. Deux sorties, délibérément différentes :

- **« Imprimer »** passe par le navigateur (`contentWindow.print()` sur l'iframe). Il marche TOUJOURS, même sans
  le moteur serveur, parce que l'aperçu est du HTML ordinaire — c'est la promesse de §1 rendue utilisable.
- **« Télécharger le PDF »** demande le PDF du SERVEUR, et pas celui du navigateur qui saurait aussi le faire :
  une facture sort de l'entreprise, et deux utilisateurs sur deux navigateurs produiraient deux fichiers
  différents. Celui du serveur est la référence, le même qu'un traitement joindrait à un e-mail. Le bouton
  n'existe pas quand le moteur manque, et le dialogue le DIT plutôt que d'offrir un bouton qui échoue.

**Le PDF a demandé d'étendre le contrat de transport** (`HttpRequest.binary`, `HttpResponse.bytes`), parce que
ce contrat est la seule chose qui touche le réseau et qu'un portage Tauri doit servir ce cas aussi. L'autre voie
était une URL signée publique, comme pour les fichiers — écartée : une URL publique qui RESTITUE un document
rendu est une surface bien plus grande qu'un champ de plus (§6, rien n'est public).

**Deux bugs trouvés en lançant le scénario dans Chromium** (`ui/e2e/print.e2e.mjs`), invisibles au vitest parce
que jsdom n'applique pas l'isolation d'origine d'une iframe :

1. `sandbox="allow-modals"` seul donne au cadre une **origine opaque**, et `contentWindow.print` lève alors un
   `SecurityError` depuis la page parente : le bouton « Imprimer » aurait échoué sans rien dire. Le bac à sable
   est donc `allow-same-origin allow-modals`. Ce qui compte, et qui reste absent, c'est **`allow-scripts`** :
   rien ne s'exécute dans ce cadre, et le scénario le prouve en y plaçant un script.
2. Un `ReferenceError` **préexistant** dans `FormView.vue`, que l'impression n'a fait que révéler : son `watch`
   des « créer depuis » est `immediate`, donc `loadMappings` tourne pendant le `setup` et écrit `mappings.value`
   sans attendre — mais `mappings` était déclaré 460 lignes plus bas. Zone morte temporelle, à CHAQUE ouverture
   de fiche. Le `flow` juste au-dessus était, lui, déclaré correctement : la convention existait, une
   déclaration s'en était éloignée.

Leçon générale, la même que celle du test fumigène (§1) : une vérification indirecte ne prouve rien. Le premier
test de fuite de ce scénario cherchait le nom du client dans la page et trouvait le titre de la fiche ; il
mesure maintenant les classes de notre feuille d'impression, qui n'existent nulle part ailleurs.

## 8. Refus au CHARGEMENT

Comme partout : une faute de gabarit échoue au chargement, jamais à la première impression.

- `doctype` inconnu, enfant, virtuel ;
- un champ cité absent du type, ou de genre interdit (Password, Table hors bloc `table`, fichier dans une
  substitution) ;
- `table.field` qui n'est pas un champ Table ; une colonne absente du DocType de lignes ;
- deux gabarits de même `name` pour le même type et le même propriétaire ;
- une URL externe (image, feuille, police) ;
- `page.size` hors liste, marges négatives ;
- plus de `MAX_PRINT_BLOCKS` blocs (100), plus de `MAX_PRINT_COLUMNS` colonnes de tableau (12) ;
- `style`, `density` ou `pages` hors liste fermée ; une largeur de colonne hors 1-100, ou une somme de largeurs
  qui dépasse 100 ;
- `group_by` qui n'est pas un champ de la ligne, ou qui est Decimal, Table ou fichier ; `subtotal` sur une
  colonne non numérique, ou absente des `columns` ;
- `letterhead.pdf` qui n'est pas un fichier du tenant, ou un `offset` négatif.

## 9. Ce que la v1 ne fait PAS

- **Reprendre le constructeur de Frappe.** Son éditeur produit du JSON pour SON moteur (Jinja + Chromium) : pris
  seul, il rend un document que rien n'imprime ; pris avec son moteur, il importe Jinja côté serveur, ce que le
  projet a refusé deux fois. Et il attend l'API de Frappe, `frappe-ui` et Tailwind, dans un Desk PrimeVue : ce
  serait un portage, pas une intégration. On reprend la CONCEPTION — deux niveaux, blocs sans code, en-tête
  séparé — comme on l'a fait pour le Form Builder et le constructeur de workflow. La licence le permettrait ;
  l'architecture ne le conseille pas.
- **Le cumul reporté** d'un tableau sur plusieurs pages (« report » / « à reporter ») : il exige de connaître
  les coupures de pages, qu'un HTML généré ignore. Étude séparée (deux passes, ou un moteur qui rappelle).
- **Déduire un gabarit depuis un PDF** : analyse de mise en page, non fiable par nature.
- Codes-barres et QR (PlutoPrint ne les fait pas), impression brute ESC/POS pour tickets.
- Archivage du PDF dans `xdt_file`, signature électronique, filigrane.
- Droit d'impression par DocType, traduction du gabarit, plusieurs langues.
- Un gabarit PERSONNEL (par utilisateur) : imprimer est institutionnel, pas personnel. Seule la couche de
  l'organisation existe — contrairement aux espaces et aux tableaux de bord, qui ont les deux (§3.5).
- Repli Chromium.

## 10. L'éditeur de gabarits

Dans le périmètre, et pas en JSON : un éditeur visuel, de la même forme que le Form Builder — qui est le
précédent qui a marché (`FormBuilderView.vue`, modèle pur dans `lib/formbuilder.ts`).

**Quatre volets** : la palette des types de blocs | le gabarit comme pile de blocs | le panneau de propriétés du
bloc choisi | **l'aperçu**, rendu par le serveur. L'aperçu est ce qui distingue cet éditeur des autres : on
n'édite pas une disposition abstraite, on regarde la facture.

**Le modèle est PUR** (`ui/src/lib/printedit.ts`), comme `lib/formbuilder.ts` et `lib/blocksedit.ts` :
`addBlock`, `moveBlock`, `removeBlock`, `setProp`, `addColumn`, `moveColumn`, `templateProblems`. Aucune
requête, donc testable au vitest sans monter de composant. Et il tient les règles du serveur AVANT
l'enregistrement (§8) : un gabarit invalide est refusé par l'éditeur avec le même message, plutôt que par un 422
après coup.

**L'aperçu exige une route de plus** : `POST /print-preview/{doctype}/{name}` qui reçoit le gabarit en BROUILLON
(non enregistré) et rend l'HTML. Elle applique exactement les mêmes contrôles que §6 et §8 — y compris le
refus du réseau et la résolution des images par le service de fichiers. Un gabarit non enregistré ne doit pas
être un chemin d'écriture ni une porte : elle n'écrit rien, et exige le droit de LIRE le document d'exemple.

**Qui peut éditer : un périmètre d'écriture TOTAL** (`rights.write === 'all'`), comme les règles de formulaire
(§3.5) et non comme une simple disposition. **Tranché le 28 oct., et pour une raison plus solide que celle
écrite d'abord.** J'avais justifié par « un gabarit de facture engage l'entreprise » : c'est vrai et cela ne
prouve rien, puisqu'une disposition de formulaire engage aussi et ne demande qu'un droit ordinaire. Le vrai
argument : **un gabarit rend des documents que son éditeur n'a pas forcément le droit de LIRE.** Quelqu'un dont
le périmètre est `if_owner` déciderait de la présentation des factures des autres. C'est la forme exacte du
verrou des règles de notification, dont l'auteur doit pouvoir lire TOUS les documents du type — le précédent le
plus proche, bien plus que la disposition d'un formulaire. Le coût est faible : la CONVENTION donne un périmètre
total (`sales:facture:write` seul vaut « tout »), donc le verrou ne gêne pas le cas ordinaire ; il ne mord que
sur un type dont l'écriture est explicitement bornée par `if_owner`. Un lecteur voit l'éditeur en lecture seule
(`editable: false`), il n'est pas refusé.

**Le document d'exemple** : l'éditeur a besoin d'un document réel pour l'aperçu. Il prend le dernier que
l'utilisateur peut lire (un `list` à `limit=1`), et dit clairement quand il n'y en a aucun — un gabarit s'édite
alors sans aperçu, plutôt que pas du tout.

**Ce que l'éditeur ne fait pas** : placer des blocs librement en deux dimensions (le gabarit est une PILE, pas
une toile — c'est ce qui permet de garantir le rendu sans CSS grid), ni écrire du CSS, ni du HTML. *(Dépassé par
§12 : le document libre place ses IMAGES librement, mesuré au millimètre dans le moteur ; le texte reste un flux.)*

Page `#/print/<Type>` , entrée par le menu « ⋯ » de la fiche et de la liste, à côté de « Personnaliser le
formulaire ». Preuve en Chromium (`ui/e2e/`) comme pour le Form Builder et le constructeur de workflow : un
bloc déplacé, une colonne ajoutée, un aperçu qui suit, un retour à l'origine.

## 10 bis. L'éditeur en place, et le défaut que seul le navigateur a montré

`#/print/<Type>`, ouvert par « Personnaliser l'impression… » dans le menu « ⋯ » de la fiche ET de la liste.
Quatre volets : la palette (les sept blocs, le format, les marges) | la pile | les propriétés | l'aperçu.

**Ce que l'éditeur résout, et qui obligeait à écrire du YAML** : choisir les champs imprimés et leur ordre,
choisir le tableau, ses colonnes, leur titre, alignement, largeur, le regroupement et les sous-totaux.

Trois règles que le modèle pur tient pour que le serveur n'ait jamais à refuser :

- un bloc qu'on vient d'ajouter n'empêche pas d'enregistrer le reste (un tableau sans colonne n'est pas
  envoyé) — autrement l'éditeur obligerait à finir un bloc avant de pouvoir sauver le travail d'à côté ;
- retirer une colonne emporte son sous-total, et ne plus regrouper les emporte tous ;
- `columns` a DEUX sens dans le format du serveur — un nombre pour un bloc `fields`, une liste pour un
  `table`. Le modèle le dit (`tableColumns`, `fieldColumns`) au lieu de forcer la conversion, qui aurait marché
  jusqu'au jour où quelqu'un lit `.length` sur un nombre.

**Et le défaut trouvé dans Chromium, invisible partout ailleurs** : la palette DÉBORDAIT par-dessus la pile.
Un clic sur un bloc atteignait un bouton de palette — vitest ne le voit pas (jsdom ne calcule pas la mise en
page) et le typage encore moins. Cause : un enfant de grille CSS a `min-width: auto`, donc un contenu plus
large que sa piste sort de la colonne au lieu de la contraindre. Corrigé par `minmax(0, …)` sur les colonnes,
`max-content` pour la palette et `min-width: 0` sur les enfants — et le scénario CONTRÔLE désormais qu'aucun
élément cliquable n'est recouvert (`document.elementFromPoint` sur chacun), plutôt que de faire confiance.

Le diagnostic a aussi écarté une fausse piste, et c'est l'intérêt de mesurer : j'avais supposé une boucle de
rendu. Mesuré sur la page au repos : **1 aperçu demandé, 0 mutation du DOM**. La page était parfaitement stable ;
le clic était refusé pour une raison de géométrie, pas de réactivité.

## 10 ter. Refonte du 29 oct. : un éditeur de FACTURE, pas une liste de blocs

> **Remplacé le même jour par §12** (l'éditeur façon traitement de texte). Ce qui suit reste vrai pour les
> défauts trouvés ; la feuille à blocs décrite ici n'existe plus.

Le retour d'usage était sans appel : « je n'arrive même pas à bien placer les tableaux, ni à faire un glisser-
déposer ». Mesuré dans Chromium sur une vraie facture (`Invoice` du jeu d'essai, deux lignes), avant d'écrire :

- **la palette prenait toute la largeur** : `minmax(11rem, max-content)` laissait la piste s'étendre à la
  largeur de ses `Select` (format, marges), et la pile, les propriétés et l'aperçu se partageaient le reste —
  l'aperçu faisait 140 px de large ;
- **les réglages des colonnes débordaient sur l'aperçu** (titre + alignement + largeur sur une ligne, dans
  une colonne trop étroite) ;
- **la pile n'était qu'une liste de libellés** (« Tableau Lignes », « Champs (4) ») : on composait une
  facture sans la voir, et l'aperçu, rendu par le serveur, ne se manipulait pas ;
- **rien ne se glissait** depuis la palette, ni un champ, ni une colonne ; le glisser de la pile n'avait
  aucune marque de dépôt ;
- et deux défauts du modèle, trouvés en écrivant les tests : un bloc `fields` **perdait son nombre de
  colonnes** à l'ouverture (`fromTemplate` ne gardait que les LISTES), et `toTemplate` **ne l'envoyait jamais**
  — le réglage « Colonnes » n'avait donc aucun effet à l'impression.

**Ce qui change.** Le centre de la page est une FEUILLE (`PrintCanvas.vue`) aux proportions du format et à
l'échelle des marges, qui dessine chaque bloc avec les valeurs du document d'exemple (les liens par leur
titre, les montants formatés). On y glisse un bloc de la palette à sa place, on déplace les blocs, un champ
dans son bloc ou VERS un autre bloc de champs (refusé vers des totaux s'il n'est pas un nombre), les colonnes
d'un tableau par leur en-tête, et on tire le bord droit d'une colonne pour sa largeur. Les propriétés restent
à droite, une colonne dépliée à la fois. L'aperçu du serveur passe derrière une bascule « Mise en page / Aperçu
imprimé » : la feuille est un rendu d'ÉDITION, l'aperçu fait foi quand ils diffèrent.

**Ce qui ne change pas** : c'est toujours une PILE (§10), et le serveur, le format du gabarit et ses refus sont
intacts. Tout geste passe par le modèle pur : `slotIndex` (un emplacement se lit après le retrait de l'élément
déplacé), `moveBlockToSlot`, `moveFieldTo`, `insertField`, `moveColumnToSlot`, `setColumnWidth` (jamais plus de
100 % au total, puisque le serveur refuserait), `fillText` (la substitution, pour la feuille seulement).

**Le défaut que seul le navigateur a montré, encore.** La poignée de largeur ne réagissait pas.
`elementFromPoint` au centre de la poignée rendait l'en-tête VOISIN : posée à cheval sur le bord, la colonne
suivante la recouvrait, et `overflow: hidden` en coupait la moitié. Le clic attrapait donc l'en-tête voisin,
`draggable`, et Chromium lançait un glisser NATIF qui avale tous les `pointermove` (trace : `pointerdown`,
`dragstart`, `pointercancel`). La poignée est maintenant DANS son en-tête, et l'en-tête cesse d'être
`draggable` le temps du geste. Le scénario (`ui/e2e/printbuilder.e2e.mjs`) vérifie les deux : que la poignée
est le premier élément sous le pointeur, et que la largeur a réellement diminué.

**Reste vu à cette occasion, non traité ici** : l'impression du SERVEUR écrit les dates en ISO
(`2026-10-29`) et les nombres avec un point (`37.5`), là où la feuille montre `29/10/2026` et `37,5`. Pour une
facture française c'est un défaut de `printing.py` (il devrait suivre le format de date de l'organisation,
`System Settings`, et la virgule) — une décision à prendre, pas à glisser dans une refonte du Desk.

## 11. Ordre de réalisation

1. ~~`printing.py` : les blocs, le rendu HTML pur, ses refus. Testable seul, sans base ni paquet.~~ **fait.**
2. ~~Le chargement des gabarits livrés + l'habillage d'organisation, et le gabarit fabriqué à défaut.~~ **fait.**
3. ~~Les routes et les actions, avec le droit de lecture et la résolution des images en `data:`.~~ **fait** —
   et le papier à en-tête est venu avec, parce que c'est lui qui porte les images à résoudre : l'étape 6 n'a plus
   qu'à livrer le YAML du DocType `Letter Head` dans le plugin `system`, le mécanisme est écrit et testé.
4. ~~`plutoprint` et `pypdf` en extras optionnels, et le test fumigène qui s'ignore sans eux.~~ **fait** —
   extra `[pdf]` (`pyproject.toml`), `make install-pdf`, `tests/unit/test_pdf_engine.py` (21 tests). La CI
   l'installe TOUJOURS (`poetry install --extras pdf`) : un test fumigène qui s'ignore partout ne vérifie rien.
5. ~~Desk : bouton « Imprimer », aperçu, choix du gabarit.~~ **fait** — `PrintDialog.vue`, entrée « Imprimer… »
   dans le menu « ⋯ » de la FICHE seulement (imprimer plusieurs documents d'un coup est une autre affaire, qui
   demanderait un rendu multi-documents : hors périmètre, §9). Preuve en Chromium : `ui/e2e/print.e2e.mjs`.
6. ~~`Letter Head` dans le plugin `system`.~~ **fait** — le DocType livré
   (`system_plugin_dir/doctypes/letter_head.yaml`) et son raccourci dans l'espace « Administration ». Deux
   choix que l'écriture a tranchés : le nom est SAISI (`naming: prompt`) et sert d'intitulé — un champ
   « intitulé » à côté serait un second nom, alors qu'un gabarit n'en désigne qu'un ; et **pas de
   `allow_rename`**, parce qu'un gabarit cite son papier par une simple CHAÎNE de son habillage, que `rename`
   ne peut pas suivre (il réécrit les Link, pas les chaînes) — renommer casserait silencieusement les gabarits.
7. ~~L'éditeur (§10) : le modèle pur d'abord et ses tests, puis la page, puis la route d'aperçu.~~ **fait** —
   modèle pur (`ui/src/lib/printedit.ts`), serveur (ouvrir, enregistrer, retirer, l'aperçu d'un BROUILLON par
   `POST /print-preview/{dt}/{name}`, le document d'exemple, et quatre actions IPC), et la page
   `#/print/<Type>` avec sa preuve en Chromium (`ui/e2e/printbuilder.e2e.mjs`, 8 étapes). Reste le
   TÉLÉVERSEMENT du PDF d'en-tête à l'écran : le serveur le superpose déjà et le modèle porte ses réglages
   (`letterhead.pdf`, `pages`, zones réservées), il manque le champ de fichier et ses deux curseurs.

**L'ordre 1-3 avant 7 n'est pas négociable** : un éditeur édite un format qui doit exister, et il n'est
utilisable qu'avec l'aperçu. Le construire d'abord donnerait un éditeur produisant un gabarit que rien ne valide
et que personne ne peut voir.

Les étapes 1 à 3 ne dépendent d'aucune décision ouverte. L'étape 4 est le seul engagement de paquet, et il est
réversible : rien d'autre ne dépend de PlutoPrint.

## 12. Le document LIBRE, façon traitement de texte (29 oct.)

**Le retour d'usage, après §10 ter :** « ce système ne peut pas gérer des formats libres, placer une image — je
veux un éditeur à la façon de Word, qui fait le PDF ». Il avait raison sur le fond : une facture d'entreprise a
SON en-tête, son logo à un endroit précis, une adresse en deux colonnes, des mentions en petit — une pile de sept
blocs ne l'écrit pas. Deux décisions de l'utilisateur, le 29 oct. : l'éditeur façon Word **REMPLACE** l'éditeur à
blocs, et une image se place **comme dans Word** (dans le texte, habillée, ou posée librement sur la page).

**Mesuré avant d'écrire** : PlutoPrint suit `float`, `position:absolute` dans un conteneur `position:relative`,
`text-align`, couleurs, gras/italique/souligné (rendu PNG d'une page d'essai). Le choix du moteur ne bouge donc
pas ; c'est le FORMAT du gabarit qui s'élargit.

### Le format

Un gabarit a des `blocks` (la pile, inchangée : les gabarits LIVRÉS par les plugins restent ainsi) **ou** un
`content` : du HTML d'un sous-ensemble FERMÉ (`print_document.py`), exactement l'un des deux.

| Ce qu'on écrit | En HTML | À l'impression |
|---|---|---|
| texte, titres 1-3, gras, italique, souligné, barré, listes, citation, ligne | `p h1-h3 strong em u s ul ol li blockquote hr br` | tel quel, réécrit |
| couleur, surlignage, taille, interligne, alignement | `style` : `color`, `background-color`, `font-size` (6-96 pt/px), `line-height`, `text-align` | propriétés vérifiées une à une |
| tableau de mise en page (logo à gauche, adresse à droite) | `table[data-borders=all\|none]`, `td colspan/rowspan/colwidth`, `col style=width` | `table.lay` |
| une VALEUR du document dans le texte | `<span data-value="doc.client">Client</span>` | la valeur, comme une cellule (titre d'un lien, décimal à l'échelle), ÉCHAPPÉE |
| le tableau des lignes, les totaux, une grille de champs | `<div data-block='{…bloc du vocabulaire…}'>` | LE rendu existant (`_render_block`), sous-totaux exacts compris |
| une image : dans le texte, habillée, devant le texte | `<img data-file="<32 hex>" data-wrap="inline\|left\|right\|front" style="width;left;top">` (mm) | `data:` résolu par le service |
| saut de page | `<div data-page-break>` | `.pb` |

**Refusé, jamais nettoyé** (la règle de `fieldtypes.rich_text`) : toute balise, tout attribut, toute propriété de
style hors liste est une FAUTE dite à l'enregistrement, toutes les fautes d'un coup. Et le rendu ne recopie JAMAIS
l'entrée : il réécrit l'arbre analysé, attribut par attribut, depuis des valeurs vérifiées — un `style` est une
liste de couples reconstruits, pas une chaîne qu'on laisse passer. Pas de `src`, pas de `href`, pas de `class` :
aucune URL n'a d'attribut où se loger, ni de propriété (`url(` n'est la valeur d'aucune propriété permise).

Le Desk NETTOIE ce qu'un collage apporte (« font-family: Calibri », une taille en `em`) avant d'envoyer
(`lib/printdoc.normalizeHtml`), parce que TipTap recopie les styles collés : c'est le seul endroit où un document
écrit à l'écran pourrait être refusé sans qu'on sache pourquoi. Le serveur reste l'autorité, et les deux côtés
jouent les MÊMES cas (`tests/vectors/print_style_cases.json`, 25 cas).

### Les images

Une image de gabarit est un fichier `xdt_file` au champ RÉSERVÉ `_print` (comme `_attachment`), déposé par
`POST /print-image/{doctype}` sous le verrou de l'enregistrement du gabarit (périmètre d'écriture total), PNG,
JPEG, GIF ou WebP reconnus à leurs octets, 5 Mo au plus. **À l'impression, seule une image `_print` de CE type
s'incorpore** (`FileService.print_image`) : l'identifiant vient d'un gabarit, donc d'un client, et sans ce
contrôle un auteur de gabarit pourrait faire sortir sur papier n'importe quel fichier du tenant dont il connaît
l'identifiant (une pièce jointe de la paie). Mutation-vérifié : retirer le contrôle du champ, ou celui du type,
fait échouer son test. Qui LIT le type voit les images dans l'éditeur (`_may_read`).

Ce qui ne marche pas, et c'est voulu : une image absente, effacée, ou qui n'est pas une image de gabarit de ce
type est simplement OMISE — une facture ne devient pas inimprimable parce qu'un logo a disparu. Les images
`_print` ne sont jamais libérées (aucun document ne les « cite » au sens de `release`) : un gabarit qui retire son
logo laisse le fichier. Le téléversement est HTTP seulement (pas d'action IPC jumelle : le corps est binaire).

**« Devant le texte », au millimètre.** Le document est enveloppé dans `div.doc{position:relative}`, papier à
en-tête compris, et une image `front` s'y place en `left`/`top` (mm) depuis le coin haut-gauche de la zone
imprimable de la PREMIÈRE page — la même origine que la feuille de l'éditeur. Mesuré dans le vrai moteur
(`test_pdf_engine.TestAFreeDocumentPlacesItsImagesExactly`, sur la matrice `cm` du flux PDF) : posée à
`left:120mm;top:30mm` avec des marges de 15/20 mm, l'image sort à **135,0 × 50,0 mm**. Le premier essai donnait
**54,2 mm** : la marge haute du premier paragraphe « traversait » le conteneur (fusion des marges) et décalait
TOUTES les images. `display:flow-root` l'aurait empêché — PlutoPrint l'ignore, mesuré aussi — d'où un
`padding-top:0.01mm`, qui suffit (le test échoue sans lui : 53,0 mm).

### L'éditeur (Desk)

`PrintBuilderView` + `components/printdoc/` : TipTap (déjà employé pour les champs `TextEditor`), plus trois
extensions OFFICIELLES sous MIT — `@tiptap/extension-table`, `-text-style` (couleur, surlignage, taille,
interligne ; la police est retirée), `-text-align` — et quatre nœuds à nous : le champ inséré (`ValueToken`),
l'image (`PrintImage`), le bloc incorporé (`EmbeddedBlock`) et le saut de page. Chaque nœud ne produit dans
`getHTML()` que ce que le serveur accepte ; ce qui s'AFFICHE (la valeur « Durand », l'image elle-même, l'aperçu du
tableau des lignes) vient de leurs vues Vue.

- **La feuille** a les dimensions du format en millimètres CSS, marges comprises, réduite à l'écran par un
  `transform: scale` ; un trait pointillé marque chaque hauteur de page. Elle reste BLANCHE en mode sombre.
- **Insérer** (à gauche) : image, tableau des lignes (un par champ Table), totaux, grille de champs, tableau de
  mise en page, saut de page ; puis les VALEURS du document, qu'on CLIQUE (au curseur) ou qu'on GLISSE dans le
  texte (le bouton porte le HTML du champ inséré en `text/html`, que l'éditeur sait recevoir).
- **Propriétés** (à droite) : pour une image, l'habillage, la largeur et la position ; pour un bloc incorporé, le
  panneau existant (`BlockPanel` : colonnes, largeurs, regroupement, sous-totaux), branché sur le nœud.
- **Un gabarit à blocs s'ouvre CONVERTI** (`lib/printdoc.blocksToContent`) : titre et texte deviennent du texte,
  leurs jetons `{{ … }}` des champs insérés, le reste des blocs incorporés tels quels. Enregistrer écrit un
  document libre ; le gabarit livré, lui, ne change pas, et « Revenir à l'original » le rend.

**Trois défauts que seul le navigateur a montrés**, comme pour chaque éditeur avant celui-ci :

1. **Le contexte des vues n'était pas réactif.** TipTap RECOPIE l'objet de stockage d'une extension au premier
   niveau (`{ ...addStorage() }`) : un `reactive` posé là perdait sa réactivité et les vues ne recevaient jamais le
   document d'exemple. Le contexte vit un niveau plus bas (`storage.printDoc.ctx`), où la copie garde la référence.
2. **Insérer REMPLAÇAIT la sélection.** Cliquer « Totaux » avec le tableau des lignes sélectionné le faisait
   disparaître — le comportement de base d'un éditeur, qui surprend ici. Un nœud sélectionné n'est jamais
   remplacé (on insère après), et tant que l'utilisateur n'a pas posé son curseur, on insère à la FIN.
3. **Une image passée « devant le texte » sautait** au coin de la page, souvent hors de la vue ; elle garde
   maintenant la place qu'elle occupait à l'écran, convertie en millimètres. Et on ne peut plus la poser hors du
   papier (bornée aux bords de la feuille, marges comprises).

Preuve en Chromium : `ui/e2e/printbuilder.e2e.mjs` — ouvrir par le menu, le gabarit converti avec les valeurs
réelles, écrire un paragraphe centré avec une valeur en gras, téléverser un logo, le passer devant le texte SANS
qu'il saute, vérifier qu'il n'est recouvert par rien, le DÉPLACER à la souris, enregistrer, puis lire le HTML
imprimé (texte, mise en forme, image et sa position) et le PDF, l'aperçu, le retour à l'original, le sombre, le
téléphone.

### Ce que le document libre ne fait pas (encore)

- Une zone de texte « devant le texte » (seules les IMAGES se posent librement ; le texte est un flux).
- Un en-tête/pied RÉPÉTÉ à chaque page écrit dans l'éditeur (c'est toujours le travail du fond PDF, §5).
- Les polices : une seule famille (`sans-serif`), parce que le moteur ne charge aucune police distante (§6) et
  qu'une police incorporée est une autre étude (taille, licence).
- La fidélité exacte des coupures de ligne : la feuille de l'éditeur et le PDF n'emploient pas la même police
  `sans-serif` (celle de Chromium contre celle de PlutoPrint) ; les mesures et les marges sont les mêmes, les fins
  de ligne peuvent différer d'un mot. L'« Aperçu imprimé » fait foi.
- Les nombres et les dates du SERVEUR restent en `2026-10-29` / `37.5` (l'éditeur montre `29/10/2026` /
  `37,5`) : c'est un défaut de `printing._cell`, noté au §10 ter, à trancher à part.

## 13. Allègement, fond PDF à l'écran, galerie de styles (4 nov.)

Trois demandes de l'utilisateur, dans cet ordre : « allège au maximum le système d'impression », « on doit pouvoir
téléverser le PDF de fond », « termine par le choix des styles du tableau ». « Alléger » a été précisé en quatre
sens : l'éditeur, le code, le PDF (poids et vitesse) et les dépendances.

### Le fond PDF se dépose à l'écran

- **Rattachement.** Un fond est un fichier `xdt_file` au champ réservé `_print` du TYPE, exactement comme une image
  de gabarit (§12) : `POST /print-background/{doctype}` (multipart, HTTP seulement comme l'image), `%PDF-` reconnu
  aux OCTETS (un PNG renommé `.pdf` : 415), 5 Mo au plus (`PRINT_BACKGROUND_MAX_MB`), sous le verrou de
  l'enregistrement du gabarit (périmètre d'écriture total). `Letter Head` ne change pas : §5 met `pdf`/`pages`/
  `offset_*` dans le gabarit, et c'est là qu'ils restent.
- **Faille fermée.** Avant, l'impression lisait `letterhead.pdf` par `FileService.content` : N'IMPORTE QUEL PDF du
  tenant dont on connaissait l'identifiant (un bulletin de paie joint à un autre document) sortait en fond de
  facture. Le fond passe désormais par `FileService.print_file` (ex-`print_image`) : seulement un fichier `_print`
  de CE type, et seulement un PDF. Prouvé par `test_print_service.TestThePdfBackground` (PDF d'ailleurs, d'un autre
  type, image du gabarit : tous ignorés).
- **Voir le fond.** Il n'existe qu'au PDF : ni la feuille ni l'aperçu HTML ne le montrent. `POST
  /print-preview/{dt}/{name}/pdf` (et l'IPC `doc.print.preview.pdf`) rend le PDF d'un BROUILLON avec son fond ; le
  Desk le TÉLÉCHARGE (« Aperçu PDF »), parce que la CSP du Desk n'autorise aucun cadre `blob:`.
- **Desk.** Le panneau de droite, quand rien n'est choisi, est la PAGE (`PagePanel.vue`) : format, orientation,
  marges, puis « Fond PDF » — déposer, première page ou toutes, zones réservées haut/bas, aperçu PDF, remplacer,
  retirer. À l'ouverture TipTap sélectionne souvent le dernier bloc (les totaux) : un bouton « Page et fond PDF »
  reste donc toujours en haut du panneau. Un fond remplace un `Letter Head` nommé (le serveur refuse les deux).

### La galerie des styles de tableau

Six styles, une liste FERMÉE et PARTAGÉE (`print_document.TABLE_STYLES`, `lib/tablestyles.ts`, vecteur commun
`tests/vectors/table_styles.json`) : `bordered` (Quadrillé), `ruled` (Filets), `plain` (Sans bordure), `striped`
(Zébré), `accent` (En-tête foncé), `boxed` (Encadré). Le tableau des lignes (`TableBlock.style`) ET un tableau de
mise en page (`<table data-style>`) choisissent dans la même galerie et s'impriment par les mêmes règles
(`print_document.table_css()`) : l'« en-tête » est la ligne de `th` du tableau des lignes, la PREMIÈRE ligne d'un
tableau de mise en page (TipTap n'y met pas de `thead`). PlutoPrint suit `:first-child` et `:nth-child` — mesuré
avant d'écrire, et les six styles rendus en image par le vrai moteur. L'ancien `data-borders` (`all`/`none`) se LIT
toujours (`table_style`, `layoutTableStyle`) : un gabarit d'avant imprime pareil ; l'éditeur n'écrit plus que
`data-style`. À l'écran, `components/printdoc/table-styles.css` est le jumeau de `table_css()` (tout ce qui porte
`.print-sheet` est du papier : la feuille et les vignettes) ; couleurs `--desk-paper-stripe|accent|accent-ink`.
`TableStyleGallery.vue` est un groupe radio (flèches, un seul arrêt de tabulation) de vignettes dessinées avec
ces règles.

Deux défauts que seul Chromium a montrés (`ui/e2e/printbuilder.e2e.mjs`) : la vue de tableau de TipTap ne pose
ses attributs qu'à la création (`update` ne refait que les colonnes), donc un style choisi s'imprimait mais la
feuille gardait l'ancien (`StyledTableView`) ; et `insertTable` REMPLAÇAIT le texte sélectionné — le tableau
passe maintenant par la règle d'insertion commune, puis le curseur va dans sa première cellule.

### L'allègement

- **Éditeur.** La barre au-dessus de la page ne garde que ce qu'une facture emploie (style, taille, gras,
  italique, souligné, couleur, trois alignements, deux listes, annuler) ; barré, surlignage, justifié, filet et
  « rétablir » sont partis de la barre (le serveur accepte toujours ce qu'un ancien gabarit en contient). La barre
  de PAGE au-dessus de la feuille a disparu (dans le panneau), la bascule « Mise en page / Aperçu imprimé » est
  dans l'en-tête, les outils d'un tableau de mise en page sont dans le panneau de droite (`TablePanel.vue`).
- **Code.** `print_service` n'a plus qu'UN chemin de rendu (`_compose`) pour l'impression, l'aperçu et l'aperçu
  PDF — l'aperçu recopiait l'appel de rendu ; les deux dépôts passent par `_upload` ; 21 clés i18n mortes de
  l'ancien éditeur à blocs retirées ; `lib/printdoc.newEmbedded` emploie les listes de `printedit` au lieu de les
  recopier.
- **PDF.** Rendu HORS de la boucle d'événements (`asyncio.to_thread`) : PlutoPrint calcule en C et bloquait toute
  l'application pendant le rendu (une demi-seconde au premier appel). La fusion du fond recompresse les flux et
  n'écrit qu'une fois les objets identiques : une facture de 3 pages avec fond passe de 121 Ko à 28 Ko (24 Ko de
  contenu, 6 Ko de fond). Et `font-variant-ligatures:no-contextual` : avec Inter, le tiret ENTRE DEUX CHIFFRES
  devenait une variante sans correspondance Unicode — « FA-2026-00001 » s'imprimait mais ne se retrouvait plus
  en cherchant dans le PDF (c'est ce qui faisait échouer trois tests de `test_pdf_engine.py` selon la machine).
- **Dépendances.** Rien d'ajouté (ni Python, ni npm). Les deux paquets du PDF restent optionnels (`[pdf]`) ; pypdf
  ne sert qu'au fond et ne peut pas partir sans lui.

## 14. Un seul papier à en-tête : le PDF de l'organisation (4 nov.)

**La question de l'utilisateur :** « n'est-il pas plus simple de charger l'en-tête et le pied de page par le PDF, et
de supprimer tout ce qui en parle dans les DocTypes ? » Oui : deux mécanismes faisaient la même chose. `Letter Head`
(un logo en haut de la PREMIÈRE page et un texte de pied) était un sous-ensemble strict du fond PDF, qui porte
l'en-tête, le pied et les mentions sur chaque page. Décision (choisie par l'utilisateur) : **un PDF par
ORGANISATION**, employé par toutes les impressions, et un gabarit peut garder le sien.

- **Où.** `System Settings` (plugin `system`, Paramètres › Général) gagne la section « Impression » :
  `print_background` (Attach, 5 Mo), `print_background_pages` (« Toutes les pages » | « Première page
  seulement »), `print_offset_top` / `print_offset_bottom` (mm). C'est un formulaire ordinaire : aucun écran à
  écrire, le dépôt passe par `/upload/System Settings/print_background`, les droits sont ceux des réglages
  (administrateur).
- **Qui l'emploie.** Toute impression — gabarit de l'organisation, gabarit LIVRÉ par un plugin, gabarit FABRIQUÉ —
  sauf un gabarit qui a son propre fond (`letterhead.pdf`, §13), qui passe avant. `?letterhead=none` (et
  `letterhead: none` de l'aperçu) imprime sans ; c'est la seule valeur qui ait encore un sens.
- **Lu comment.** En contexte SYSTÈME, sur une liste FERMÉE (`print_service.BACKGROUND_FIELDS`), le précédent de
  `preferences.py` : un lecteur de factures sans aucun grant sur les réglages imprime sur le papier de
  l'entreprise. Le fichier lu est SEULEMENT celui de ce champ de ce document (`FileService.print_file(…,
  fieldname="print_background")`), reconnu PDF à ses OCTETS (un Attach garde le type déclaré par le navigateur).
  Absent, effacé, pas un PDF, plugin `system` non chargé : on imprime sans, jamais d'erreur.
- **Ce qui est parti.** `letter_head.yaml` (et son raccourci de l'espace Administration, ses traductions —
  `xcore-doctype install` retire le fichier d'une instance existante par `.shipped`), `printing.letterhead_markup`
  / `footer_markup` et leur feuille (`div.lh`, `div.lf`), les paramètres `letterhead_html` / `footer_html` de
  `render_html`, `print_service._letterhead_doc` / `_embedded`, le sentinelle `default`. `LetterheadRef.name`
  n'existe plus, mais un gabarit enregistré avant qui le portait reste LISIBLE (le nom est oublié, sinon le gabarit
  entier serait ignoré).
- **Desk.** Le dialogue « Imprimer » ne propose « Avec le fond / Sans le fond » que s'il y a un fond (ou qu'on
  vient de l'enlever) ; le panneau « Page » de l'éditeur parle du fond PROPRE au gabarit et renvoie à Paramètres ›
  Général pour celui de l'organisation.

Preuves : `test_print_service.TestTheOrganisationBackground` (toutes les impressions, première page seulement, le
gabarit gagne, `none`, lecteur sans grant, autre organisation, pas un PDF, fichier d'un autre champ, sans le plugin
`system`, liste fermée, ancien gabarit nommé), `test_system_plugin` (un vrai hôte : dépôt par l'API, lecteur sans
grant, autre organisation), `ui/e2e/print.e2e.mjs` (le choix « Sans le fond » dans Chromium).

## 15. `xprint` : les gabarits des pièces ERP, en YAML seul (4 nov.)

À la question « fais-moi le plugin d'impression », la réponse retenue est la plus légère : un plugin de PLATEFORME (posé par
`install` comme `xlicense`/`xpulse`) qui ne contient que des gabarits YAML pour six pièces du jeu `doctypes/` — devis, confirmation de
commande, facture, bon de livraison, bon de commande fournisseur, reçu de paiement — et dix lignes de Python pour les charger. Le
moteur d'impression, lui, reste dans le moteur (le sortir dans un plugin était l'autre option, un chantier bien plus lourd, écarté).

- **Documents libres (`content`), pas des piles de blocs** : un bloc `fields`/`totals` imprime le libellé du DocType, en anglais dans
  `doctypes/` (les traductions ne s'appliquent pas à l'impression) ; un document libre écrit « Total TTC » lui-même. Les lignes et les
  taxes restent des blocs `table` incorporés (styles de la galerie, en-tête répété, sous-totaux possibles).
- **Champs non imprimables évités** : les adresses mises en forme (`address_display`, `TextEditor`) et les conditions (`terms`) sont
  refusées par le moteur ; les gabarits citent les liens (`customer_address`, `tc_name`), imprimés par leur titre.
- **Chargement tolérant aux modules absents, intolérant aux défauts** : un dossier par DocType, `DocTypeChannel.has` (ajouté pour
  cela) décide ; un gabarit fautif fait échouer le plugin. Avec un plugin par module, la copie du manifeste doit `requires` ces modules.
- **Vu en image dans le vrai moteur** (facture, reçu, bon de livraison) : deux défauts corrigés avant de livrer — le style « Encadré »
  grise la PREMIÈRE ligne d'un tableau de mise en page (le cadre des totaux a donc une vraie ligne d'en-tête « Récapitulatif »), et un
  paragraphe vide n'a pas de hauteur (les cases de signature portent des espaces insécables).

Reste : les dates s'impriment en ISO (`2026-11-04`), le défaut de `printing._cell` déjà noté au §10 ter.


## 16. Imprimer des données qui ne sont pas un document : les états (24 nov., traoreera/doctype#61)

**Le manque.** `print_service._printable` refuse ce qu'il ne stocke pas. Un état comptable (balance, bilan, grand livre) ou un
registre (livre de paie) est CALCULÉ : l'ERP fabriquait une définition de type déduite des données (« 1234.56 » → Currency),
appelait `printing.render_html` directement, réimplémentait `template_fields_problems`, et écrivait le livre de paie en HTML à la
main. Quatorze états hors de la chaîne des pièces, donc hors de l'éditeur de gabarits.

**La décision : une source d'impression, pas un DocType de plus.** `print_data.py` (pur) : un schéma léger (`DataSchema` : champs,
types fermés `DATA_TYPES`, tables de colonnes) compilé une fois en définitions TRANSITOIRES par le même analyseur qu'un DocType
(`parse_definition` : mêmes refus, `decimals` manquant compris). `PrintSource` porte ce que le service lit d'un type compilé
(`definition`, `children`, `children_by_field`) : `render_html`, `template_fields_problems`, `generated_template` et
`validate_print_override` servent tels quels. Aucun second moteur de rendu, aucun second contrôle.

- **Nom `<plugin>.<état>`.** Le point n'existe dans aucun nom de DocType : pas de collision possible avec un type, ni pour la
  cible de l'habillage (`<source>:<gabarit>`). Le préfixe doit être le plugin qui dépose (`compile_source`).
- **Pas de `Link`.** Un lien demanderait un titre, donc une lecture, donc un droit. Un état imprime des valeurs déjà résolues.
- **Les droits.** Imprimer un état ne juge AUCUN droit : il n'y a pas de document, donc pas de périmètre que le moteur saurait
  appliquer. La route du plugin décide qui voit ces données — elle les calcule. En revanche l'éditeur de gabarits a un verrou :
  le `grant` que le schéma nomme (un grant que le plugin déclare déjà). Qui le porte ouvre, enregistre, retire, dépose une image ;
  sans lui, 403 partout ; un état sans `grant` n'a pas de gabarit d'organisation. Ce n'est pas `_check_author` (périmètre
  d'écriture total), qui n'a pas de sens sans documents.
- **Les données suivent le schéma** (`data_problems`) : une clé inconnue ou une table mal formée est refusée
  (`print_data_invalid`), jamais imprimée vide. Les valeurs ne sont pas converties (imprimer c'est lire). 5 000 lignes au plus.
- **L'aperçu de l'éditeur** montre l'`example` du schéma (validé au chargement) : un état n'a pas de « dernier document ».
  `GET /override/print/<source>` joint `data_source` (les champs, dans la forme d'un méta) et `example` ; le Desk
  (`PrintBuilderView`) s'en sert au lieu de `/meta` et de `api.get`.
- **Les routes** sont celles des types (`/override/print/…`, `/print-preview/…`, `/print-example/…`, `/print-image/…`) : pas de
  surface nouvelle. `GET /print/<source>/<nom>` répond 404 — il n'y a pas de document.
- **La porte des plugins** : le service `doctype_print` (`DataPrinters`), les deux portes de `doctype_writer` (`as_request`,
  `system`), puis `html(source, data, title=…)` / `pdf(…)`. Le PDF passe par `pdf.off_loop` comme les autres.

Preuves : `tests/unit/test_print_data.py` (même chaîne qu'une pièce, fautes au chargement, gabarit d'organisation cloisonné par
tenant, chaque porte fermée sans le grant), `ui/tests/printdoc.spec.ts` (l'éditeur ouvre un état sans `/meta` ni document).

Non fait : le menu qui mène à `#/print/<source>` (une extension du plugin le pose) ; pas de test Chromium pour un état.

## 17. Le gabarit par défaut suit la langue de l'organisation (19 déc.)

Un plugin qui livre ses gabarits dans deux langues les nomme `<nom>` et `<nom>_<langue>` (`standard`, `standard_en`) ; le réglage
« Langue » de Paramètres › Général (`System Settings.language`, le même que pour les nombres et les dates : `_formats`) suffit alors à
choisir le bon papier — l'organisation n'a rien à choisir dans « Imprimer ».

**La règle** (`PrintService._default_name`, UN seul endroit) : le gabarit PAR DÉFAUT est « standard » s'il existe, sinon le premier par
nom (inchangé) ; si la version `<ce nom>_<langue>` existe, c'est elle. Sans version dans la langue de l'organisation (ou en français,
langue d'origine), le gabarit de base, comme avant : un plugin qui ne livre pas de variante n'est pas touché.

- **Seul le choix par défaut suit la langue.** Un gabarit que la requête NOMME est exact (`?template=standard` imprime `standard` même
  en anglais) : un habillage d'organisation, un « duplicata », une impression demandée par un script ne changent pas de sens avec le
  réglage. Idem l'éditeur (`override`) : on édite ce qu'on a ouvert.
- **Un seul chemin** pour la liste (`default` de `GET /print-templates/{doctype}`, que le dialogue « Imprimer » du Desk lit), l'impression
  d'un document et celle d'un état de données : `_default_for`. La langue est réduite à son code (`en-GB` se lit `en`).
- **Coût** : une lecture de `System Settings` en plus, et seulement quand la requête ne nomme aucun gabarit.

Preuves : `tests/unit/test_print_service.py::TestWhichTemplateWins` (le défaut suit le réglage dans les deux sens, un gabarit nommé reste
exact, sans variante le gabarit de base, un défaut qui n'est pas « standard », la règle pure et la réduction `en-GB`).
