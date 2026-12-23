# Architecture cible du moteur (9 décembre 2026)

Le moteur a grandi jusqu'à saturation de sa structure plate : **60 modules Python à la racine** de
`src/xcore_doctype/`, dont `document.py` (3770 lignes), `query.py` (1717), `schema.py` (1609), `registry.py` (1239),
`plugin.py` (1184), `overrides.py` (978) et `printing.py` (955). Chaque feature N1/N2 ajoute un fichier racine de plus.
Ce document fixe l'arborescence cible **et** les budgets de taille qui l'empêchent de dériver à nouveau.

Il ne change **aucun comportement** : c'est un plan de déplacement et de découpe, validé par `make check` à chaque étape.

## 1. Le contrat

Trois règles, dans l'ordre d'importance :

1. **`store/` est le seul endroit qui construit du SQL.** `Query` (filtres, périmètre de permissions, agrégats)
   reste l'unique producteur de requêtes ; rien d'autre n'importe `sqlalchemy` pour lire ou écrire `xdt_*`.
2. **La définition est la source** : `core/` (schéma → modèle → catalogue) ne connaît ni HTTP ni base de données.
   `builder.py` produit les modèles Pydantic, `registry.py` le catalogue — inchangé.
3. **Un fichier `.py` ne dépasse pas 800 lignes**, et un service par domaine. Au-delà, le split est obligatoire
   avant merge (voir §3 le garde-fou).

## 2. Arborescence cible

```
src/xcore_doctype/
├── core/                        # LE CONTRAT : définition → modèle → types
│   ├── schema/                  # schema.py (1609) découpé : fields.py, permissions_def.py,
│   │                            #   doctype_def.py, workflow_def.py, blocks.py, automations.py, field_rules.py :
│   │                            #   chaque famille de règles est une fonction rangée près de ce qu'elle juge
│   ├── builder.py               # create_model par DocType (589 → ~500)
│   ├── registry/                # registry.py (1239) découpé : catalog.py + channels.py (sources virtuelles)
│   ├── expr.py                  # AST des conditions (partagé serveur/client, 358)
│   ├── compute.py               # calculs déclaratifs (313)
│   ├── naming.py · decimals.py · fieldtypes.py · integrity.py · mapping.py
│
├── store/                       # PERSISTANCE — le seul SQL du moteur
│   ├── access.py · rls.py       # (aujourd'hui db/access.py, db/rls.py)
│   ├── indexes.py               # les index déclarés par les DocTypes, posés en tâche de fond
│   ├── tables.py                # les 19 tables système (xdt_document, xdt_api_key, xdt_job…)
│   └── query/                   # query.py (1717) découpé : builder.py (SQL) + filters.py
│                                #   + aggregates.py + scope.py (permissions en ligne) — chacun ≤ 600
│
├── security/                    # DROITS & IDENTITÉ — le cluster qui a le plus grossi
│   ├── context.py               # RequestContext + http_context + registre des résolveurs (apikeys)
│   ├── permissions.py           # Scope SQL/Python — 10 actions (read…email)
│   ├── grants.py                # grants conventionnels → rbac.declare
│   ├── user_permissions.py      # restrictions par valeur de lien
│   ├── apikeys.py               # clés d'API (service + résolution HTTP)
│   ├── directory.py             # annuaire des membres (xauth.users.list.tenant)
│   ├── sealing.py               # Fernet des Password
│   └── sharing.py               # partage de documents (extrait de collaboration si besoin)
│
├── document/                    # LE CYCLE DE VIE — l'ex-document.py (3770) découpé
│   ├── service.py               # DocumentService : façade publique, orchestrateur (≤ 700)
│   ├── lifecycle.py             # draft → submitted → cancelled → amend, checks Tree (≤ 600)
│   ├── hooks_exec.py            # exécution sandboxée des hooks (≤ 400)
│   ├── links.py                 # Link : existence, lisibilité, fetch_from (≤ 500)
│   ├── children.py              # tables enfants, istable (≤ 500)
│   ├── trash.py                 # corbeille (≤ 400)
│   └── single_tree.py           # Single + tree (≤ 400)
│
├── features/                    # FONCTIONNALITÉS TRANSVERSES — un sous-paquet par domaine
│   ├── collaboration/           # commentaires, assignations, mentions (627 → service + store ≤ 500)
│   ├── files/                   # files.py, file_service, file_library, blobs, uploader
│   ├── notifications/           # notifier, notification_rules (513), channels, realtime, presence
│   ├── printing/                # printing.py (955) + print_service + print_document + pdf + qrcodes
│   │                            #   → blocks.py (vocabulaire) + render.py + templates.py, ≤ 600 chacun
│   ├── workflows/               # flows.py, flownodes.py, flow_nodes_service
│   ├── jobs/                    # jobs.py (704) → scheduler.py + store.py, ≤ 500 chacun
│   ├── overrides/               # overrides.py (978) → form.py + list.py + workflow.py + store.py
│   ├── automations/             # LE `automations:` d'Odoo (N2, à venir — place réservée)
│   ├── editor/                  # L'éditeur de DocType : tenant_doctypes.py (N2, voir §7)
│   ├── csv_import.py (312) · tags.py · dashboards.py · aggregation.py
│   ├── preferences.py · translations.py · workspaces.py · devtools.py
│
├── api/                         # TRANSPORT — déjà sain (8 routeurs, ~1355 l.), on le garde
│   ├── http.py                  # l'assemblage des routeurs de l'API, un module par domaine :
│   │                            #   meta · definitions · reports · flow_nodes · lists · trash · views · overrides · documents · devtools
│   ├── apikeys.py               # /api-keys
│   ├── files.py · collab.py · print.py · jobs.py · desk.py (routes) + desk_build.py (fichiers servis sous leurs gardes)
│   └── actions/                 # les @action de plugin.py (1184) sortis par domaine :
│                                #   meta.py · doc.py · print.py · collab.py · flow.py — agrégés par actions.py
│
├── platform/                    # INCHANGÉ — xflow, xlicense, xpulse, xprint embarqués dans le wheel
├── ext/                         # INCHANGÉ — pubsub, xpay, xstorage, xwebsocket
├── cli.py                       # xcore-doctype check, new-desk-extension (482 → ~400)
├── plugin.py                    # MINCE : on_load (wiring) + on_unload + dispatch — cible < 400 l.
└── plugin_dir/ + system_plugin_dir/   # shims générés, chemins figés par pyproject include + check_dist.py
```

## 3. Budgets de taille et le garde-fou

### 3.1 Les limites

| Palier | Lignes `.py` | Règle |
|---|---:|---|
| **Cible** | ≤ 400 | Un module = une responsabilité lisible d'une traite |
| **Plafond dur** | ≤ 800 | Au-delà, le split est **obligatoire** avant merge |
| **Exception** | aucune par défaut | Un fichier > 800 vit dans la liste blanche datée du test, jamais pour du nouveau code |

Côté Desk (`ui/`) : **600 lignes pour un `.ts`, 1200 pour un `.vue`** — les composants Vue dépassent
légitimement mais le même principe s'applique, avec son test vitest.

`ListView.vue` et `FormView.vue` ne gardent que le plan de la page ; chaque sujet (filtres, colonnes, enregistrement, workflow…)
est un composable ou un morceau de gabarit dans `ui/src/views/list/` et `ui/src/views/form/`.

La feuille de style du Desk (`ui/src/theme/desk.css`) n'est que la liste **ordonnée** des `@import` de
`ui/src/theme/desk/*.css`, un fichier par écran ou par domaine (`tokens.css` : les couleurs, par
thème). L'ordre EST la cascade : on ajoute un fichier, on ne trie ni ne regroupe.

### 3.2 Le test de garde

Comme le reste du projet, la limite s'applique **par un test**, pas par convention :
`tests/unit/test_module_size.py` scanne `src/xcore_doctype/**/*.py` et échoue sur tout fichier
dépassant 800 lignes hors liste blanche. La liste blanche (`WHITELIST`) est **fermée** : on n'y ajoute
qu'en déplaçant un fichier déjà > 800 (migration), jamais pour du nouveau code — chaque entrée porte
la raison et la date de split prévue, et sort dans le commit qui découpe le fichier.

Même mécanique côté `ui/tests/` pour les limites TS/Vue.

### 3.3 Pourquoi 800

`schema.py` et `query.py` sont denses mais cohérents : les couper trop tôt multiplie les imports
croisés sans gain. 800 force le split des vrais monolithes (`document.py`, `overrides.py`,
`printing.py`, `plugin.py`) sans fragmenter le reste. Un module entre 600 et 800 doit se justifier
dans sa docstring d'en-tête.

## 4. Fichiers au-dessus du plafond — plan de découpe

| Fichier | Lignes | Découpe (chacune ≤ 800) |
|---|---:|---|
| `document.py` | 3770 | `document/service.py` + `lifecycle.py` + `hooks_exec.py` + `links.py` + `children.py` + `trash.py` + `single_tree.py` |
| `query.py` | 1717 | `store/query/` : `builder.py` + `filters.py` + `aggregates.py` + `scope.py` |
| `schema.py` | 1609 | `core/schema/` : `fields.py` + `permissions_def.py` + `doctype_def.py` + `workflow_def.py` + `validators.py` |
| `registry.py` | 1239 | `core/registry/` : `catalog.py` + `channels.py` |
| `plugin.py` | 1184 | `api/actions/` par domaine + `plugin.py` réduit au wiring (< 400) |
| `overrides.py` | 978 | `features/overrides/` : `form.py` + `list.py` + `workflow.py` + `store.py` |
| `printing.py` | 955 | `features/printing/` : `blocks.py` + `render.py` + `templates.py` |

Le split se fait **par responsabilité**, jamais par numéro de ligne : `document.py` se coupe en
lifecycle/hooks/links, pas en `document_part1.py`. `DocumentService` reste la façade publique :
les imports existants (`from xcore_doctype.document import DocumentService`) survivent via ré-export.

*Note (9 déc.) : les shims racine de transition ont été supprimés une fois la migration terminée —
tous les imports visent les chemins canoniques ; il n'y a plus de double chemin.*

## 5. Ce qui ne change pas

- **`store/query.py` reste le SEUL producteur de SQL** — la règle d'architecture la plus importante.
- **`platform/` et `ext/`** : déjà modulaires, dans le wheel.
- **`schema.py`/`builder.py`/`registry.py` → `core/`** : le contrat définition → modèle.
- **`plugin_dir/`/`system_plugin_dir/`** : shims générés, chemins figés par `pyproject include` +
  `scripts/check_dist.py` — tout déplacement les préserve ou met à jour les deux.
- **La frontière métier** : ce dépôt = moteur + Desk ; les plugins ERP vivent dans `traoreera/erp`.

## 6. Migration — ÉTAT (9 déc. 2026, branche `arch/refonte`)

Étapes 1 à 3 **faites** :

- `test_module_size.py` posé dès le premier commit (`fe89829`), liste blanche **vide** depuis
  `644f1d1` — plus aucun `.py` > 800 lignes hors `platform/` et `ext/` (vendor, exemptés).
- Déplacements mécaniques avec shims racine (`5648ba4`, `0dd274d`, `37bb629`, `66cc91a`),
  **shims supprimés ensuite** : les 52 ré-exports + `db/` + `features/printing/printing.py` ont été
  retirés et tous les imports (src, tests, scripts, vendor xlicense via `sync_vendor.py`) visent
  les chemins canoniques.
- Les 7 découpes du §4 sont faites, dans l'ordre prévu : `document/service.py` → 9 mixins
  (`6ffd99a`), `store/query.py` → `Query` + 13 mixins `q_*.py` (`ba535af`), `core/schema.py` →
  paquet (`11afddc`), `core/registry.py` → paquet (`cc8d1ca`), `plugin.py` → 76 `@action` en
  mixins `api/actions/` (`a913677`, plugin.py : 494 lignes de wiring), `features/overrides.py`
  → paquet (`644f1d1`), `features/printing/printing.py` → `template.py` + `render.py` (`644f1d1`).
- Correctifs de privés oubliés par les `import *` : `7480bb6`.

Reste : **étape 4, l'UI** — le garde est posé (`ui/tests/module-size.spec.ts` : 600 `.ts`,
1200 `.vue`, `i18n/` exempté comme les dictionnaires, liste blanche datée des 4 `.ts`
pré-existants ; il en reste deux depuis que `lib/types.ts` et `stores/session.ts` sont découpés par domaine :
`lib/api.ts`, l'inventaire des routes, et `lib/flowgraph.ts`). Aucun `.vue` ne dépasse ; la découpe des `.vue` > 1200 n'a pas été nécessaire.

## 7. Place réservée pour la suite (N2/N3)

- `features/automations/` : le `automations:` à vocabulaire fermé (Odoo `base.automation`).
- `features/tenant_doctypes.py` : les DocTypes d'organisation (persistés en overrides, servis par `for_context`) — l'éditeur vit dans le Desk (`TenantDocTypesView`, `DoctypeBuilderView` en `organization`), pas dans un paquet `editor/` à part.
- `security/apikeys.py` : déjà en place ; un écran Desk « Mes clés » viendra dans `features/` ou `api/`.
- `features/overrides/` : le moteur d'habillage par organisation, déjà extrait de la racine.

Règle pour la suite : **un nouveau module naît dans son paquet**, jamais à la racine — la racine
ne garde que `plugin.py`, `cli.py`, `__init__.py` et les paquets (`core/`, `store/`,
`security/`, `document/`, `features/`, `api/`).
