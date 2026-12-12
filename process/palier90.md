# xcore-doctype : palier 90 % de Frappe

Suite de `process/palier70.md`. Le palier 70 % a été franchi le 20 octobre 2026 (phase H2, 61 lignes sur 87) ; le dernier recompte vérifié date du 22 octobre (68,5 / 87 = 79 %), et six fonctionnalités majeures sont arrivées depuis sans recompte (corbeille, permissions utilisateur, partage, import CSV, impression PDF, `compute:` et les quantités Decimal).

Ce document fixe la cible suivante : **90 % de l'inventaire des 87 lignes** (hors les ✖, exclus du dénominateur comme au palier 70). Il ne remplace rien : `palier70.md` §1 reste la règle de mesure (inventaire subjectif, chaque ligne vaut 1, « fait » = dans ce dépôt + prouvé par un test).

## 0. Le dénominateur : 87, pas 119

L'inventaire élargi de `palier70.md` (87 lignes + 32 angles morts) donne 59 % / 66 % au 26 octobre. Porter la cible à 90 % de **119 lignes** exigerait ~37 lignes de plus, dont la moitié sont des fonctionnalités que le projet a explicitement repoussées ou qui relèvent d'xauth (temps réel, rate limiting, fixtures, `permission_query_conditions`, fournisseur OAuth, outils de diagnostic, e-mail entrant…).

**Décision proposée : la cible est 90 % des 87 lignes.** Les angles morts restent suivis au §3 de `palier70.md` et ne comptent que lorsqu'une ligne des 87 en a besoin (ex. : le rapport mesuré à deux axes). À revisiter si l'utilisateur réel exige un angle mort — la règle du palier 40/70 s'applique : rien n'entre sans phase, critère et cas d'usage.

Si l'utilisateur conteste, l'alternative est écrite au §5.

## 1. Le point de départ — recompte officiel du 9 décembre 2026 (N0 fait)

Recompte adversarial exécuté (`palier70.md` §2, entrée du 9 déc.) : chaque ligne ◐, non faite et touchée depuis le 22 octobre a été
revérifiée contre le code et les tests.

| État | lignes | part de 87 |
|---|---:|---:|
| ✔ fait | 70 | 80,5 % |
| ◐ partiel | 9 | 10,3 % |
| non fait | 8 | 9,2 % |
| **Score (demi-lignes)** | **74,5** | **85,6 %** |

**Après N1 (9 déc., même jour)** : 4 lignes ◐ → ✔ (conditions dans les lignes, sections repliables, « Habiller », Tree — voir §3 N1).
**Après N2 partiel (9 déc.)** : +1 non fait → ✔ (**clés d'API**, `apikeys.py` — voir §3 N2).
**Score estimé : ~77,5-78 / 87 ≈ 89-90 %.** Il manque ~0,5-1 ligne pour 90 % ; la suite de N2 (droits par action, `Letter Head`, trio K) la franchit.

Changements depuis l'estimation initiale de ce document : le **workflow**, les **tâches planifiées** et les **webhooks sortants** sont
passés à ✔ (ils étaient encore comptés « D/E ») ; l'**éditeur de DocType** est entré en ◐ (mode développeur `devtools.py` : produit du
YAML, n'enregistre rien — par design) ; l'inventaire élargi est estimé à ~62 % / ~68 % avec demi-lignes.

## 2. Ce qu'il reste

### 2.1 Les ◐ à fermer (chacune = un critère de sortie)

| Ligne | Écart constaté | Travail |
|---|---|---|
| ~~Conditions dans les lignes~~ | ✔ 9 déc. : `read_only_depends_on` accepté dans les tables (`schema.py`, `test_row_conditions.py`) | fait |
| ~~Sections repliables~~ | ✔ 9 déc. : repli de la fiche testé (clic, `aria-expanded`, état initial — `formview.spec.ts`) | fait |
| ~~Formulaire « Habiller »~~ | ✔ 9 déc. : chemin fiche testé via `/meta` habillé (`formview.spec.ts`) | fait |
| ~~DocType arborescent (Tree)~~ | ✔ 9 déc. : boucle → `tree_cycle`, profondeur > 200 → `tree_too_deep` à l'écriture (`document.py`, `test_tree.py`, `test_tree_api.py`) | fait |
| ~~Formats d'impression et papier à en-tête~~ | ✔ : fond PDF dans `System Settings`, upload par le PrintBuilder, pages réservées et assemblage PDF ; `test_print_service.py`, `test_pdf_engine.py`, `printbuilder.e2e.mjs` | le contrat du 4 nov. a retiré le DocType `Letter Head` : le fond unique de l'organisation est le PDF de `System Settings` (`process/impression.md` §14) |
| Constructeur de rapports | pas de requête saisie | soit la requête libre bornée, soit reclassement ✖ assumé (§4, décision 2) |
| Journal d'activité | pas de journal des lectures | étendre l'historique existant ou s'appuyer sur l'audit xauth |
| Champs personnalisés | ajoutés par plugin (D26), pas par un administrateur sans code | dépend de l'éditeur de DocType (§3) ou d'un écran d'extension de site |
| Journal d'accès et d'audit | historique par document oui, pas de journal des lectures | idem ligne ci-dessus |
| Éditeur de DocType dans le Desk | L → ◐ (recompte 9 déc.) | mode développeur fait (`devtools.py` + `DoctypeBuilderView` + `check` au chargement) ; il produit du YAML, n'enregistre rien — la persistance est la décision §4.2. **Depuis : les DocTypes d'organisation existent** (`tenant_doctypes.py`, `/doctype-definitions`, écrans `/custom-doctypes` — champs, sections, conditions, nommage, permissions de base par grants existants ; hooks exclus par décision) |

### 2.2 Les non faits (hors ✖)

| Ligne | Phase du palier 70 | Note |
|---|---|---|
| Clés d'API (clé + secret par utilisateur) | M | vérifiées dans `context.py`, scopes = grants existants |
| Traductions (écran, import/export) | M | i18n fr/en existe côté Desk ; manque l'écran d'édition |
| Règles d'assignation automatique | K | dépendent des tâches planifiées (faites) |
| Documents récurrents (auto-répétition) | K | `test_recurring_jobs` existe : base présente, déclencheur déclaratif à faire |
| Rapports envoyés par e-mail | K | livraison e-mail des rapports planifiés |
| Droits d'export / import / impression / e-mail par DocType | K | grants de plus dans `permissions.py` |
| Vue Image / Galerie | I | vue Desk pure, aucun risque backend |
| Rapports requête fournis par un plugin | J | `report` YAML + route de données |

## 3. Les phases

### N0 — Recompte officiel ✅ FAIT le 9 décembre 2026

Rejoué la méthode du 22 octobre : chaque ligne vérifiée contre le code **et** les tests. Résultat : **74,5 / 87 = 85,6 %** — il manque
**3,8 lignes** pour 90 %. Détail dans `palier70.md` §2 (entrée du 9 déc.) et §1 ci-dessus. Les lignes que les phases récentes avaient déjà
fait passer à ✔ sans recompte (annulation d'un document cité — M2, workflow, tâches planifiées, webhooks) sont maintenant comptées.

### N1 — Fermer les ◐ peu coûteuses — **FAIT le 9 déc.** (4 lignes ◐ → ✔, critère « au moins 4 » atteint)

Dans l'ordre du §2.1, en commençant par ce qui n'a besoin que de tests (sections repliables, Habiller) puis les extensions AST (conditions en lignes, Tree). Chacune livre son test dans le même commit qui la fait passer ✔.

Réalisé : tests du repli et du chemin habillé (vitest), `read_only_depends_on` en lignes (serveur + Desk), Tree (refus d'écriture + borne 200), et le format code-barres (`ean13`/`upc`/`code39`/`code128` sur `Text.format`, miroir `fieldrules.ts` — l'angle mort « code-barres » ; `Html` était déjà couvert par `TextEditor`, `Signature`/`autocomplete` reportés : canvas et cosmétique).

### N2 — Les features K/L/M

Par ordre de valeur pour un utilisateur non développeur :

1. **Éditeur de DocType dans le Desk** (L) — le plus gros morceau, et la justification du palier : sans lui, un administrateur ne peut rien configurer sans écrire du YAML. L'étude `programme.md` §3.5 a tranché où vit la définition ; le chemin naturel est DocType virtuel + `schema.py` en validation + permissions existantes. À découper en sous-phases : lecture/édition des champs → sections et conditions → hooks déclaratifs limités → publication. **État : la persistance par organisation est faite** (`features/tenant_doctypes.py` : définitions en overrides `doctype_definition`, registre cloné par tenant dans `for_context`, grants = `system:system_settings:write` par défaut ou grants existants choisis à l'écran — les hooks restent dans les plugins, §4.2). Reste à trancher : l'édition des vues (kanban/calendrier) et le champ `single`/réglages à l'écran si le besoin s'en fait sentir.
2. **Clés d'API** (M) — **FAIT le 9 déc.** (`apikeys.py`, `/api-keys`, `Bearer xdtk_…` ; écran Desk de gestion à ajouter si besoin — la ligne est ✔ par le backend prouvé).
3. **Traductions** (M) — écran + import/export CSV des catalogues.
4. **Le trio K** : assignation automatique, documents récurrents, rapports par e-mail — une seule phase « planification et livraison », adossée à `jobs.py`.
5. **Droits par action** (export/impression/e-mail) — petites entrées de grant.
6. **Éditeur de gabarits d'impression + papier à en-tête** — **FAIT** : PrintBuilder et fond PDF de `System Settings` (le DocType `Letter Head` a été retiré par la décision du 4 nov. ; `process/impression.md` §14).

**Critère de sortie :** ≥ 5 lignes non faites → ✔, soit ~87-90 % officiel.

### N3 — Approfondissements sans ligne d'inventaire

Ces travaux ne font pas monter le pourcentage mais lèvent les plafonds que les lignes ✔ cachent :

- ~~`group_by` à deux axes + vue « rapport mesuré »~~ **fait le 12 déc. 2026** (`group_by2` dans `/aggregate`, `views.matrix` en YAML, écran Matrice du Desk ; prérequis des balances accounts/stock/manufacturing levé).
- Tables dédiées + migrations (phase B) — quand le volume du JSON générique le demande.
- Journal des lectures si un utilisateur réel en a besoin (sinon reste ◐ honnête).

## 4. Décisions à trancher avant N2

1. **Constructeur de rapports** : requête libre bornée (du SQL déclaré, jamais du code) ou reclassement ✖ assumé ? La vue Rapport + dashboard couvrent l'usage courant ; une requête saisie rouvre la surface d'injection que le moteur a fermée partout ailleurs.
2. **Éditeur de DocType : quel périmètre de hooks ?** Laisser éditer `hooks:` à l'écran revient à laisser saisir du code — contraire au ✖ « scripts dans le Desk ». Proposition : l'éditeur couvre champs, sections, conditions, nommage, permissions de base ; les hooks restent dans les plugins (cohérent avec D26 et la règle de sécurité du palier 70).
3. **Traductions : qui traduit ?** Catalogue par organisation (comme les overrides) ou par plugin uniquement ? La première option est un mini-système de surcharge de plus.

## 5. Alternative : 90 % des 119 lignes

Si la décision §0 est renversée, le programme change de nature : il faut ~37 lignes, dont une majorité d'angles morts « non fait » — temps réel/push, limitation de débit, fixtures par app, `permission_query_conditions`, fournisseur OAuth, outils de diagnostic (Recorder, inspecteur de permissions), en-têtes de liste personnalisables, scripts `doctype_js` complets (événements de champ, formateurs). Ordre de grandeur : **6 à 12 mois** au-delà de N2, et plusieurs lignes exigent des réponses d'xauth (sessions, politique de mot de passe) ou des choix de sécurité nouveaux. Recommandation : ne pas l'ouvrir sans utilisateur réel qui les réclame.

## 6. Inspirations Odoo (analysées le 9 décembre 2026)

Odoo fait des choses que Frappe ne fait pas, ou gère autrement. Détail complet dans la conversation ; le principe de mesure reste : ces idées ne font monter le pourcentage que si elles ferment une ligne existante — sinon elles se justifient par leur cas d'usage, pas par le score.

### 6.1 `automations:` — les automated actions d'Odoo (`base.automation`)

Aujourd'hui un automatisme métier exige un hook Python dans un plugin (`hook_unavailable` sinon). Or la majorité des cas sont triviaux : *« à la soumission, si `grand_total > 1000`, assigner et notifier »*. Vocabulaire **fermé**, comme `compute:` — jamais de code :

```yaml
automations:
  - name: relance_grande_commande
    on: [submit]                    # create, update, submit, cancel, schedule
    when: "grand_total > 1000"      # expr.py existant
    do: [set: {priority: "Haute"}, notify: {template: relance}, assign: stock_manager]
```

Effort moyen, valeur directe pour les 704 DocTypes de l'ERP qui n'ont aucun hook. **Priorité 1 des inspirations.**

### 6.2 Ce qui ferme des lignes existantes

| Idée Odoo | Ligne(s) concernée(s) | Écart à fermer |
|---|---|---|
| Followers + `track: true` par champ (le vrai `mail.thread`) | Journal d'activité ◐ → ✔ | abonnés notifiés à chaque modification ; diffs de champs suivis dans la chronologie (`track_changes` existe déjà) |
| Types `Html` (assaini), `Barcode`, `Signature`, `Priority` | angles morts « types de champ restants » | `fieldtypes.py` + un contrôle Desk chacun ; `Rating`/`Color` existent déjà |
| `migrations/` versionnées dans le plugin | angle mort fixtures/migrations | transformations de données au chargement (le `qty`→`Decimal` fait à la main devient une migration) |

### 6.3 Ce qui ne change pas le score mais change l'UX

- **Aperçu `compute:` en direct** (l'`onchange` d'Odoo) : le vocabulaire est minuscule, le répliquer en TypeScript pour prévisualiser le total pendant la saisie — `fetch_from` est déjà prévisualisé ainsi.
- **Décorations de lignes** (`decoration-danger` d'Odoo) : `decoration: {when: "outstanding > 0", style: danger}` dans le YAML → classe CSS sur la ligne de liste.
- **Boutons de stats** (les « smart buttons ») : `/connections` existe déjà ; il ne manque que le rendu — un compteur par champ Link en tête de fiche, clic → liste filtrée.
- **`active`** : booléen conventionnel d'archivage (activer/désactiver sans corbeille).
- **Dossiers dans la bibliothèque de fichiers** (Odoo Documents) : aujourd'hui un fichier vit par document, bibliothèque plate.
- **`fetch_from` chaîné** (`a.b.c`) : Odoo le permet, nous un seul saut.

### 6.4 Les deux chantiers structurels

- **DocTypes transitoires** (les wizards Odoo) : `transient: true` = DocType non persisté, réutilisant tout le moteur de formulaire pour les flux guidés (enregistrer un paiement, écriture comptable). Les dialogues actuels (`QuickEntryDialog`, `ImportDialog`) sont codés en dur ; un wizard déclaratif servirait directement les 136 pièces soumettables.
- **Héritage de vue unifié** : Odoo hérite d'une vue par xpath ; nous avons trois mécanismes proches fragmentés (D26 extensions de DocType, D27 contributions d'espace, « Habiller » par organisation). Une forme `extends: Invoice.form` avec ancres (`after: customer`) laisserait un plugin enrichir la fiche d'un DocType qu'il ne possède pas — à concevoir avec `process/extensions.md`, pas à improviser.

### 6.5 `translate: true` par champ — la traduction du contenu

Notre i18n traduit l'interface ; Odoo traduit aussi les **valeurs** (« Chaise » → « Chair »). Différenciant réel pour un ERP multilingue : adossé au mécanisme d'overrides existant, une table de traduction par champ. À évaluer : surface de complexité (quand la traduction s'applique-t-elle, qui la saisit, quel fallback).

### 6.6 Explicitement non repris d'Odoo

- **QWeb complet** : templating = code ; notre vocabulaire de blocs fermé est plus sûr (on l'enrichit, on ne l'ouvre pas).
- **Discuss/chat, portail, site web, SMS, ecommerce** : hors périmètre ou ✖ déjà assumé.
- **`ir.config_parameter`** : les Single DocTypes le couvrent mieux (typés).

### 6.7 Où caser dans les phases

| Élément | Phase proposée |
|---|---|
| `automations:` (§6.1) | N2, avant ou avec le trio K (mêmes déclencheurs planifiés) |
| followers + `track:` (§6.2) | N1 si cheap, sinon N2 — ferme une ligne ◐ |
| types de champs (§6.2) | N1 — chacun est un petit commit |
| `migrations/` plugins (§6.2) | N3, avec la phase B (tables dédiées) — c'est là que les migrations servent |
| decorations, stat buttons, preview compute, `active`, dossiers, fetch_from chaîné (§6.3) | N3 « UX », au fil de l'eau, un par commit |
| transitoires, héritage de vue (§6.4) | après N2 — le transient dépend de la stabilité du formulaire, l'héritage de vue de la décision D26/D27 |
| `translate: true` (§6.5) | après les traductions UI (N2) — même chantier, contenu en plus |

## 7. Garde-fous (hérités des paliers précédents)

- Rien n'entre sans phase, critère de sortie observable et cas d'usage (`palier70.md` §3).
- Chaque ligne ◐→✔ livre son test dans le même commit ; les lignes passing par le Desk ont leur preuve e2e Chromium.
- La règle « la configuration n'est jamais du code » reste : aucun script saisi dans le Desk, expressions du langage D22 seulement.
- `make check` vert avant chaque phase ; le recount N0 est refait en fin de N2 pour le chiffre officiel.
