# Programme après le recompte du 22 octobre 2026

Décision de l'utilisateur, 22 octobre 2026 : « on part sur le 1 et le 2, puis on termine avec le 3, mais avec une étude approfondie ».
Les trois groupes sont ceux proposés le même jour, après le recompte vérifié de `palier70.md` §2 (71 % des 87 lignes, 59 % des 119
lignes de l'inventaire élargi). Ce document ordonne le travail et dit, pour chaque élément, **la décision de conception à prendre avant
d'écrire une ligne de code** — c'est elle qui coûte, pas le code.

## 0. Deux corrections à mon propre classement

Je les sors du groupe où je les avais mises le 22 octobre, après avoir regardé ce qu'elles touchent :

- **La corbeille n'est pas une petite ligne.** Une suppression douce change **toutes les lectures** du moteur (`Query` filtre partout),
  les scénarios de fuite obligatoires (`test_query_leak.py`), `document_in_use` (un document à la corbeille retient-il encore ses
  liens ?), l'historique et l'unicité (`xdt_unique` : une valeur à la corbeille est-elle libre ?). Elle passe en fin de groupe 2.
- **L'éditeur de DocType n'est pas du groupe 2.** Il pose une question que rien dans le dépôt ne tranche : *où vivent les définitions
  créées à l'écran ?* Aujourd'hui une définition est un YAML **appartenant à un plugin**, chargé à `on_load`, qui porte le `module` d'où
  les grants sont déduits. Une définition créée dans le Desk n'a pas de plugin propriétaire. Il passe en tête du groupe 3, avec l'étude.

## 1. Groupe 1 — petites, visibles, sans risque pour le cœur

Dans cet ordre : chacune est indépendante des autres, la première est la plus isolée.

| # | Élément | Décision à prendre | Ligne d'inventaire |
|---|---|---|---|
| 1 | ~~**Filtres sur les choix d'un Lien**~~ **FAIT le 22 oct. (D29, voir §1.1)** | tranché : dynamiques ET vérifiés à l'écriture | angle mort → faite |
| 2 | ~~**Onglets de formulaire**~~ **FAIT le 24 oct. (voir CLAUDE.md « Form tabs »)** | tranché : un `tab` par section, les mêmes règles pour le YAML et l'habillage, qui peut lui aussi ranger en onglets ; ce qu'une disposition ne place pas ferme le premier onglet | angle mort → faite |
| 3 | ~~**Étiquettes**~~ **FAIT le 26 oct. (voir §1.2)** | tranché : lire le document suffit pour voir ses étiquettes, il faut l'ÉCRIRE pour en poser ou en retirer ; filtre `_tag` dans `Query` | une des 20 → faite |

### 1.1 D29 — les filtres d'un champ Link (fait le 22 octobre 2026)

```yaml
- { fieldname: entrepot, fieldtype: Link, options: Entrepot,
    link_filters: { pays: "$pays", actif: true } }
```

Ce qui a été décidé, et qui vaut pour la suite :

- **Une valeur, ou `$champ`** : la valeur d'un autre champ du **même conteneur** — le document, ou la LIGNE pour un champ de table
  (`{genre: "$genre"}` dans une ligne lit le genre de cette ligne). `parent_…` n'est pas pris en charge : une ligne ne lit pas son
  parent ici, contrairement aux conditions.
- **Le serveur l'exige à l'écriture** (`document._check_link_filters`), pas seulement le Desk : un client d'API se fait refuser la
  même valeur, avec le type d'erreur `link_filtered` (422), distinct de `link_not_found`. C'est l'écart assumé avec Frappe, où
  `link_filters` n'est qu'une aide d'interface.
- **Un champ source vide ne restreint rien.** On ne refuse pas ce qu'on n'a pas restreint ; le Desk fait pareil (`resolveLinkFilters`).
- **Un lien INCHANGÉ n'est pas rejugé**, comme pour le contrôle des liens : fermer un entrepôt n'empêche pas de corriger la référence
  d'une livraison qui le citait déjà.
- **Les fautes échouent au chargement** (`registry._check_link_filters`) : champ absent chez la cible, littéral du mauvais type (il
  passe par le `coerce_filter` de la cible, soit exactement le contrôle d'un filtre de liste), ou champ source d'un autre type.
- **Un seul interprète** : les filtres sont typés par `coerce_filter` puis appliqués par `memory.select`, la version Python des
  filtres SQL, déjà tenue en parité par les tests. L'autocomplétion (`/search?filters=…`) applique les mêmes.
- `DynamicLink` en est exclu : sa cible change d'un document à l'autre, rien ne serait contrôlable au chargement.

Preuves : `tests/unit/test_link_filters.py` (18 cas), `ui/tests/form.spec.ts` et `ui/tests/lists-links-api.spec.ts`.

### 1.2 Les étiquettes (fait le 26 octobre 2026)

Ce qui a été décidé :

- **Autour du document, comme la collaboration.** Table `xdt_tag` (tenant, type, document, forme repliée, écriture, auteur, date), jamais une
  clé de `data` : poser une étiquette ne modifie pas le document (ni version, ni historique, ni règle de notification), un document **soumis
  ou annulé s'étiquette encore**. Elles **suivent un renommage** et **disparaissent avec le document** (un document qui reprend le nom
  n'hérite de rien).
- **Lire pour voir, écrire pour poser.** Voir les étiquettes d'un document demande de le LIRE (hors périmètre `if_owner` : « introuvable ») ;
  en poser ou en retirer demande le périmètre d'ÉCRITURE de CE document (`_can_write`, comme joindre ou assigner) : une étiquette change
  ce que les autres trouvent en filtrant. Aucun grant nouveau.
- **Une étiquette, quelle que soit la casse.** La clé est la forme repliée (`str.casefold`, calculée en Python : le `lower()` de SQLite ne
  connaît que l'ASCII), l'écriture affichée est celle déjà en usage dans le type — mais prise **seulement sur un document que l'appelant lit**
  (sinon l'écriture trahirait l'étiquette d'un document invisible). Un nom : forme composée NFC (« é » composé ou décomposé : une seule
  étiquette), 1 à 50 caractères, blancs réduits (classe écrite un à un : `\s` n'a pas le même sens en Python et en JavaScript), ni virgule,
  ni contrôle, ni invisible (catégories Cc, Cf, Cs : « Urgent » suivi d'une espace sans chasse serait un sosie qui partagerait les filtres
  en deux). Vecteurs communs au serveur et au Desk : `tests/vectors/tag_cases.json`.
- **20 au plus par document**, comptées APRÈS la pose, sous le verrou du document (`FOR UPDATE` sur PostgreSQL, prouvé par un test de
  concurrence ; SQLite n'a qu'un écrivain) : une demande refusée ne garde rien, retraits compris.
- **Jamais d'étiquette orpheline** (constat de la relecture) : une pose qui croise une suppression ou un renommage relit le document
  APRÈS sa première écriture (sur SQLite, c'est elle qui prend le verrou de la base ; sur PostgreSQL, le verrou de ligne fait attendre la
  suppression, qui emporte alors l'étiquette) ; disparu, la pose est défaite (introuvable). Sans cela, le prochain document du même nom
  héritait de l'étiquette posée sur l'ancien.
- **Filtrables dans `Query`**, jamais après coup : `{"_tag": "Urgent"}`, `["!=", …]` (ne l'a pas, y compris sans aucune), `["in", […]]`,
  un `EXISTS` corrélé au document, donc valable partout où passent les filtres de la liste (liste, agrégats, recherche, vues enregistrées,
  blocs d'un espace) et toujours dans le périmètre de lecture. Le soulignement le sépare des champs. Refusé sur un document unique ou un
  type virtuel (ses documents ne sont pas dans la table), et dans `link_filters` (le contrôle à l'écriture se fait en mémoire).
- **Comptes** : `GET /tag-counts/{type}` donne les étiquettes en usage parmi les documents lisibles que les filtres retiennent (barre
  latérale, propositions de saisie) ; `GET /tags-used/{type}` (un `EXISTS`) dit seulement s'il y en a, ce que la liste demande à chaque
  ouverture.
- **Ce qu'elles ne font pas, exprès** : poser ou retirer une étiquette n'écrit ni historique ni événement (aucune règle de notification ne
  la voit, un retrait ne laisse pas de trace) ; `amend` ne recopie pas les étiquettes du document annulé, qui les garde (il compte encore
  dans les filtres et les comptes, comme tout document annulé que la liste montre).

Desk : barre d'étiquettes sous le titre d'une fiche (posée tout de suite, sans « Enregistrer » ; un changement à la fois, le focus passe à
l'étiquette suivante après un retrait), pastilles des lignes de liste (une requête par page) qui filtrent au clic, filtre tenu hors de la
barre de filtres (une pastille retirable qui dit « Urgent », « sauf Archivé » ou « A ou B » : un bloc d'espace ou une vue enregistrée peut
porter les trois formes, la liste qu'il ouvre les applique), groupe « Étiquettes » de la barre latérale, « Étiqueter… » en lot. Pas fait : couleurs d'étiquette, renommer ou fusionner une
étiquette dans tout un type, étiquettes dans les cartes de la liste sur téléphone.

## 2. Groupe 2 — ce qui rend le produit utilisable par quelqu'un qui n'est pas développeur

| # | Élément | Décision à prendre | Ligne |
|---|---|---|---|
| 4 | ~~**Permissions utilisateur + Partage d'un document**~~ **FAIT le 26 oct. (voir §2.1)** | tranché le 26 oct. : comme Frappe pour les restrictions, « qui écrit partage » pour le partage | 2 des 20 → faites |
| 5 | ~~**Import CSV**~~ **FAIT le 26 oct. (voir §2.2)** | tranché : une transaction PAR LIGNE (comme l'action en lot), 1000 lignes au plus par import | 1 des 20 → faite |
| 6 | **Clés d'API** | **Dépend d'xauth**, qui est hors du dépôt : la clé est-elle un jeton xauth à longue vie (c'est xauth qui la crée et la révoque) ou une clé propre au moteur ? Je ne touche pas à `app/auth` sans accord. | 1 des 20 |
| 7 | ~~**Corbeille**~~ **FAIT le 2 nov. (voir §2.3)** | tranché : PAS de colonne d'état sur xdt_document — une table à part, et les questions du §0 disparaissent | 1 des 20 → faite |

### 2.3 La corbeille (fait le 2 novembre 2026)

**Le choix.** Le §0 craignait une suppression douce : une colonne « supprimé » sur `xdt_document` aurait obligé CHAQUE lecture à
l'exclure, et posé trois questions (un document à la corbeille retient-il ses liens ? sa valeur unique est-elle libre ? que devient
son historique ?). On a fait autrement : **supprimer reste supprimer**, et le document part, tel qu'il était, dans une table à part
(`xdt_trash`), dans la MÊME transaction. Aucune lecture, aucun lien, aucune valeur unique du moteur n'a donc à savoir qu'une corbeille
existe : la suppression libère son nom et ses valeurs uniques comme avant, et refuse comme avant un document encore cité.

**Restaurer est une CRÉATION ordinaire** (`DocumentService.restore` → `_create`) : la définition d'aujourd'hui, les liens, les valeurs
uniques, les hooks du type. Si le monde a changé, c'est refusé proprement et le document reste à la corbeille : nom repris (409
`already_exists`), document cité disparu depuis (422 `link_not_found`), valeur unique reprise (422), une suppression plus récente du
même nom (409 `trash_superseded`). Le document revient sous son NOM, à son PROPRIÉTAIRE, dans son état de workflow, ses secrets
recopiés chiffrés tels quels (jamais relus ni re-scellés), ses liens non rejugés sur l'état de leur cible (comme un amendement).
L'historique s'écrit `restore`, et une suppression immédiatement suivie d'un `restore` ne ferme plus de génération : le document
retrouve son historique d'avant (`Query._deletions`).

**Droits** : voir la corbeille = avoir pu LIRE le document (le périmètre, `if_owner` et permissions utilisateur compris, jugé EN SQL
sur le document tel qu'il était, par le même `_permission_clause` paramétré par table ; les partages, partis avec le document, n'y
jouent plus) ; restaurer = pouvoir le CRÉER (périmètre de création jugé sur son propriétaire d'origine) ; purger = pouvoir le
SUPPRIMER. Aucun grant nouveau.

**Fichiers** : ceux des champs Image/Attach restent jusqu'à la purge (une restauration les retrouve) ; les commentaires, assignations,
pièces jointes, étiquettes et partages partent avec le document, comme avant — ils ne sont pas restaurés.

**Rétention** : aucune automatique. « Supprimer définitivement » par document (Desk), et l'action d'opérateur `ops.trash.purge`
(`{tenant, before, doctype?}`, mêmes deux verrous que `ops.history.purge`) à planifier par l'opérateur.

**Hors corbeille** : les documents uniques (`single`) ne se suppriment pas, les DocTypes virtuels sont supprimés par leur source.

Preuves : `tests/unit/test_trash.py` (SQLite et PostgreSQL, chaque règle vérifiée par mutation), `tests/integration/test_trash.py`
(HTTP, IPC, purge d'opérateur sur un vrai hôte), six scénarios de fuite dans `test_query_leak.py`, `ui/tests/trash.spec.ts`.

### 2.1 Permissions utilisateur et partage (fait le 26 octobre 2026)

Décisions de l'utilisateur, 26 octobre : « comme Frappe » pour les restrictions, « qui écrit partage » pour le partage, clés d'API par un
jeton xauth longue vie (à faire là où le code d'xauth est disponible), permissions et partage d'abord.

```
périmètre(utilisateur, action) = (rôles ET permissions utilisateur) OU documents partagés avec lui
```

- **Deux clauses de plus dans `Scope`** (`permissions.py`), et les deux interprètes qui restent équivalents : le SQL de `Query`
  (`_restriction_conds`, `_shared_cond`, sous-requêtes, aucun cache : une restriction ajoutée vaut à la requête suivante) et le Python de
  `Scope.allows`, qui juge une valeur pas encore en base avec les faits chargés par l'appelant (`Facts`, `Query.permission_facts`) et
  REFUSE de répondre sans eux. L'oracle indépendant de `test_permissions_matrix.py` les compare sur 4 variantes × 42 cas (rôles seuls,
  restrictions, partages, les deux), sur SQLite et PostgreSQL.
- **Une permission utilisateur** est un document `User Permission` (plugin `system`, espace Administration ; grants `system:user_permission:*`) :
  membre (e-mail, traduit en identifiant par l'annuaire : un hook), type, valeur permise, et `applies_to` facultatif. Elle RESSERRE ce que les
  rôles donnent (`if_owner` compris) sur le type lui-même (par le nom) et sur tout champ Lien de premier niveau vers lui ; un lien vide passe ;
  plusieurs lignes = plusieurs valeurs permises. Elle vaut à la lecture (liste, recherche, agrégats, contrôle des liens : on ne lie pas ce
  qu'on ne voit pas) comme à l'écriture (on ne crée ni ne déplace hors de ce qu'on voit). Un hook refuse un type inconnu ou non stocké, une
  valeur qui n'existe pas, un `applies_to` qui ne cite pas le type.
- **Un partage** (`xdt_share`) ouvre UN document à un membre, en lecture ou en lecture + écriture, **même sans rôle sur le type et malgré
  ses restrictions** ; jamais la suppression, la soumission ni l'annulation. Seul qui peut ÉCRIRE le document partage (et retire) ; le membre
  peut renoncer au sien ; il est prévenu (cloche). Il suit le renommage, disparaît avec le document.
- **Conséquence voulue sur les réponses** : lire, modifier, l'historique ou ce qui entoure UN document nommé ne répond plus 403 faute de
  rôle (un partage pourrait l'ouvrir) : sans partage, c'est « introuvable » (404), comme un nom qui n'existe pas. La liste, la création, la
  suppression gardent le 403. Sans rôle mais avec un partage, `/meta` donne de quoi ouvrir la fiche (`read`/`write` « restricted ») et la page
  « Partagés avec moi » en est l'entrée (la liste du type reste fermée).
- **Relecture adversariale** (cinq trous reproduits, tous corrigés avec leur test, chacun vérifié par mutation) : un partage écrit pendant
  une suppression survivait et ouvrait le PROCHAIN document de ce nom (verrou + relecture après l'écriture, comme les étiquettes) ; un
  utilisateur borné par une permission passait pour « tout lire » (`level == "all"`) et pouvait écrire une règle de notification diffusant
  ce qu'il ne voit pas, ou poser les règles de formulaire de l'organisation (`Query.restricted` dans les trois portes, et `/meta` dit
  « restricted ») ; il créait un document du type restreint sous un nom interdit et sondait les noms cachés par le 409 (le nom CHOISI est
  jugé avant l'insertion) ; un annuaire indisponible gardait une adresse comme identité, qui ne restreignait personne (refusée) ; un partage
  en écriture laissait renommer (ce qui réécrit les documents qui citent) et repartager de proche en proche (il faut un RÔLE d'écriture pour
  renommer, partager ou retirer le partage d'un autre). Les fichiers d'un document partagé s'ouvrent à son membre.
- **Pas couvert** (choix ou limite) : les liens dans les lignes de table enfant et les `DynamicLink` ne sont pas restreints ; un DocType
  virtuel, unique ou enfant n'a ni restrictions ni partages ; les faits d'une écriture sont lus juste avant elle (une restriction ajoutée
  entre les deux ne vaut que pour la suivante) ; le grant `system:user_permission:write` est un droit d'administrateur (il retire aussi ses
  propres restrictions, et la vérification de `for_value` dit si un nom existe) ; chaque lecture paie deux sous-requêtes par champ Lien,
  sans index sur `data->>'user'` (sans effet mesurable à l'échelle d'aujourd'hui).

### 2.2 Import CSV (fait le 26 octobre 2026)

`POST /import/<Type>` `{content, mode: insert|update}` (action `doc.import`), `csv_import.py`, et « Importer… » dans le menu « ⋯ » d'une liste.

- **Jamais un chemin d'écriture parallèle.** Le module ne fait que LIRE le fichier et traduire chaque cellule ; chaque ligne passe ensuite
  SEULE par `DocumentService.create` (ou `get` puis `update` avec les données enregistrées fusionnées) : droits, permissions utilisateur,
  schéma strict, conditions, règles de formulaire de l'organisation, liens et leurs filtres, unicité, numérotation, hooks, historique, règles
  de notification — exactement ce que subit le formulaire. **Une transaction par ligne** : une ligne refusée ne retient pas les autres, et la
  réponse dit, ligne par ligne (numéro dans le fichier, en-tête = 1), ce qui est passé et pourquoi le reste a été refusé. Le droit de créer
  (ou d'écrire, pour mettre à jour) est exigé une fois d'abord, comme pour l'action en lot.
- **L'en-tête est compris en entier ou refusé en entier**, avant la première ligne (422 `csv_columns`, colonne par colonne) : une colonne
  est le nom d'un champ ou son libellé (casse ignorée ; un libellé porté par deux champs doit s'écrire par le nom) ; une colonne inconnue,
  en double, ou d'un champ qui ne s'importe pas (table, mot de passe, fichier, `fetch_from`) refuse tout. `name` (ou « Nom ») désigne le
  document : obligatoire pour mettre à jour, permis à la création d'un type `naming: prompt` seulement. Un champ passe avant le nom ; deux
  « Nom » (le nom du document puis un champ libellé « Nom », comme l'export l'écrit) : le premier est le nom. Les colonnes système de
  l'export (propriétaire, dates, statut) sont ignorées : **un fichier exporté se réimporte tel quel en mise à jour.**
- **Les cellules** : vide = non envoyée (le défaut s'applique à la création, la valeur enregistrée reste à la mise à jour). Nombres et
  dates à la française acceptés (`1 234,5`, `31/12/2026`, `oui`/`non`, durée `1:30:00`) ; jamais d'arrondi ni de devinette (virgule ET point :
  refusé ; un décimal de trop : refusé ; une date-heure sans fuseau : refusée ; un nombre infini : refusé). L'apostrophe que l'export pose
  devant une formule est retirée au retour. Séparateur `;`, `,` ou tabulation lu sur l'en-tête ; BOM retiré. Le Desk lit le fichier en
  UTF-8, à défaut en Windows-1252 (ce qu'Excel écrit en « CSV » simple), et propose un modèle (les libellés des champs importables).
- **Bornes** : 1000 lignes, 300 colonnes, 2 millions de caractères par import ; un import ne part PAS en tâche de fond (il attend
  l'ordonnanceur et ses travaux identifiés, §3.1 et §3.4) : au-delà, on découpe le fichier. Après 120 s de traitement, les lignes restantes
  ne sont pas écrites et le rapport les marque `not_processed` (des hooks `action:` lents ne font pas durer une requête des heures).
- **Relecture adversariale** (cinq défauts reproduits, tous corrigés avec leur test, chacun vérifié par mutation) : une date-heure hors
  bornes une fois en UTC ou un JSON trop profond faisait tomber TOUT l'import en erreur interne (c'est maintenant l'erreur de sa ligne) ;
  la mise à jour renvoyait les clés d'un champ retiré du YAML ou d'une extension disparue et TOUTES les lignes étaient refusées (seuls les
  champs déclarés aujourd'hui sont renvoyés, comme le fait le formulaire) ; un en-tête de centaines de milliers de colonnes bloquait le
  serveur (temps quadratique ; compté une fois, borné à 300) ; les libellés donnés par l'habillage de l'organisation, ceux que le Desk
  montre et exporte, n'étaient pas compris (ils le sont, en plus de ceux du YAML). Aussi : chiffres ASCII seulement (`١٢` n'est plus 12),
  une date-heure à microsecondes refusée au lieu d'être tronquée, les numéros du rapport sont ceux des lignes du FICHIER (lignes vides
  et cellules sur plusieurs lignes comprises), une cellule de plus de 131 072 caractères est lue, et le modèle du Desk écrit le nom du
  champ quand son libellé serait compris autrement par le serveur. Depuis les champs personnalisés (§3.5), l'import lit le type tel que l'ORGANISATION le
  voit : ses champs ajoutés s'importent, et une mise à jour ne les efface pas.

## 3. Groupe 3 — l'étude avant le code

Rien ne commence ici avant une étude écrite qui réponde, pour chaque élément, à sa question structurante :

- **Éditeur de DocType dans le Desk** (déplacé ici) : étude faite, voir §3.5.
- **Workflow** : étude faite, voir §3.2 (et §3.3 : `xflow` ne le couvre pas, il est complémentaire).
- **Tâches planifiées et webhooks** : étude faite, voir §3.1 — **et largement répondue par `xflow`, voir §3.3**.
- **Temps réel** : canal (SSE ou WebSocket), autorisation par tenant, et ce qu'on pousse (jamais le contenu d'un document, comme pour
  les événements du bus).
- **Formats d'impression et PDF** : étude faite ET en cours de réalisation, voir `process/impression.md` (moteur PlutoPrint en
  dépendance optionnelle, vocabulaire de blocs fermé, rendu HTML pur, et la surface d'attaque fermée par deux verrous : aucune URL
  externe au chargement, et un récupérateur de ressources qui refuse tout à l'exécution). Fait : les étapes 1 à 3 de son §11.

### 3.1 Étude — l'ordonnanceur (22 octobre 2026)

Tout ce qui suit est **vérifié dans les paquets installés** (xcore 2.9.1, xcdk 0.2.0), pas supposé.

#### Ce qui existe déjà, et que nous croyions à bâtir

**1. xcore a un ordonnanceur**, `xcore/services/scheduler/service.py` : APScheduler en AsyncIO, `enabled: true` par défaut,
déclencheurs `cron`, `interval`, `date`, jobs déclarables en YAML (`services.scheduler.jobs`) ou par décorateur.

**2. Le multi-processus y est déjà traité — à une condition.** `SchedulerConfig.backend` vaut `memory` (défaut), `redis` ou
`database`. En `redis`, le service pose un **verrou distribué** `xcore:sched:lock:<job_id>` (jeton, TTL, prolongé tant que le job
tourne) : un seul processus exécute, les autres passent en silence. **En `memory` — le défaut — il n'y a aucun verrou** : chaque
worker uvicorn exécute le job. Une facture récurrente serait créée autant de fois qu'il y a de processus. C'est le piège, et il est
dans la configuration par défaut.

**3. xcdk expose ces jobs aux plugins** : `@cron("0 9 * * MON-FRI")`, `@interval(seconds=30)`, `ScheduledMixin`. Le module
s'importe **`sdk`** et non `xcdk` (la distribution s'appelle `xcdk`) : c'est pour ça qu'on le croyait absent. Ce n'est pas une
dépendance optionnelle, elle est dans `pyproject.toml`.

**4. xcore a DÉJÀ une intégration Celery** — la réponse à la question posée. `services.xworker` (et l'alias `services.celery` :
s'il est présent et que `xworker` n'est pas activé, il le remplace) construit l'app Celery depuis `integration.yaml` :
`broker_url` (Redis par défaut), `result_backend`, `queues`, `concurrency`, `task_soft_time_limit`/`task_time_limit`,
sérialisation JSON, `modules` (les modules de tâches importés au démarrage). Côté code : décorateur `@task(queue=…, bind=True,
max_retries=…)`, `task_registry`, `WorkerService.send(nom, …, queue=…)` et `get_result(task_id)`. L'app est construite **à
l'import** (`_bootstrap`) pour que `celery -A …` démarre un worker séparé : c'est le déploiement prévu.

**Mais Celery n'est pas installé ici** (`import celery` échoue) : le service journalise `celery not installed — uv add
'celery[redis]'` et passe en FAILED ; broker injoignable = DEGRADED, jamais fatal. Il faut donc **ajouter `celery[redis]` et un
Redis** pour s'en servir.

#### Les deux pièges que l'étude met au jour

**Les jobs tournent sur le event loop de l'application.** Le service le dit et le mesure : au-delà de 250 ms sans `await`, il
journalise « scheduler job blocked the event loop ». Un import CSV, un lot de PDF, un rapport sur dix mille documents n'ont rien à
y faire — ils y gèleraient les requêtes HTTP. L'ordonnanceur sert à *déclencher*, pas à *travailler longtemps*.

**Un worker Celery est un AUTRE processus, qui ne connaît pas le moteur.** `WorkerService` importe les `modules` de tâches, rien
de plus : pas de plugins chargés, donc pas de `doctype_registry`, pas de `doctype_hooks`, pas de `RequestContext`, pas de
périmètre de tenant. Or nos travaux (documents récurrents, règles de notification datées, import CSV) sont **des écritures du
moteur**. Trois façons d'en sortir, et il faut en choisir une :

| | Comment | Ce que ça coûte |
|---|---|---|
| **A. Le worker démarre xcore** | le worker boote l'hôte complet (plugins, base, registre) avant de traiter ses tâches | un second boot complet à maintenir, deux jeux de hooks vivants, un registre à garder en phase ; à vérifier : xcore sait-il démarrer hors uvicorn ? |
| **B. Le worker rappelle l'application** | la tâche Celery fait un appel IPC (`/ipc/…`, clé du plugin) ; l'application fait le travail | simple, un seul moteur, mais le travail revient sur le processus web — donc inutile pour ce qui est long |
| **C. Partage des rôles** | l'ordonnanceur (verrouillé) déclenche les écritures COURTES dans l'application ; Celery ne reçoit que l'EXTERNE : e-mail, webhook HTTP, génération de PDF | deux chemins à comprendre, mais chacun fait ce pour quoi il est bon |

#### Ce que je recommande

**C.** Celery est excellent là où il y a un réseau à affronter — réessais, backoff, file morte : exactement les webhooks et les
e-mails, qui sont justement les lignes non faites de l'inventaire. Il est mal placé pour écrire des documents, parce qu'écrire un
document ici veut dire *tout* le moteur (droits, hooks, liens, unicité, historique) et qu'un second boot de l'hôte est un coût
permanent pour un gain nul : créer une facture récurrente prend quelques millisecondes.

Donc : **`services.scheduler.backend: redis` dès qu'il y a plus d'un processus** (le verrou existe déjà, il ne manque que Redis),
les déclenchements et les écritures courtes dans l'application, et **`celery[redis]` + un worker séparé pour l'externe**. Redis
devient une dépendance d'exploitation des deux côtés : c'est le prix, il faut le dire à l'opérateur plutôt que de le découvrir sur
un doublon de facture.

#### Décisions prises (22 octobre 2026)

**D30 — Redis obligatoire, et refus de démarrer sans lui.** Les jobs s'activent par `doctype.jobs.enabled` (défaut **false** :
aujourd'hui le moteur n'en planifie aucun). Quand ils sont activés, `on_load` exige un service `scheduler` dont le backend n'est
PAS `memory` ; sinon il lève une `ConfigurationError` et **le plugin refuse de se charger**, comme `ensure_rls` refuse de démarrer
sur une base qui n'est pas PostgreSQL. Dans le doute aussi : xcore n'expose pas publiquement son backend (seul `_config.backend`
existe, attribut privé ; `WorkerService`, lui, a un `status()`), donc **si on ne peut pas le lire, on refuse**. Demande déposée à
xcore : `process/xcore-issues.md` §7.

Ce que ça achète : il devient impossible de créer une facture récurrente en double parce qu'un opérateur a lancé deux workers
uvicorn avec la configuration par défaut. Ce que ça coûte : Redis devient obligatoire pour qui veut des tâches planifiées, et
l'opérateur l'apprend au démarrage, par un message qui dit quoi changer — pas six mois plus tard sur un doublon.

**D31 — Journal d'exécution `xdt_job_run`.** Une table système, pas un DocType (rien à valider, rien à historiser) :
`job_id`, `tenant_id` (nul pour un job global), `started` / `finished` (Datetime UTC), `status` (`ok` | `error` | `timeout`),
`error_code` et un message **borné** (jamais de SQL, jamais un payload, jamais le contenu d'un document), `written` (combien de
documents le job a écrits), `duration_ms`.

- **On ne journalise que ce qui s'exécute** : un processus qui trouve le verrou tenu passe en silence et n'écrit rien, sinon
  chaque tick produirait autant de lignes que de workers.
- **Lecture** : une action d'opérateur en contexte système, comme `balances.verify` — pas une route publique. Un DocType virtuel
  pourra l'afficher dans le Desk plus tard (`source:`, la mécanique existe), ce n'est pas le sujet maintenant.
- **Rétention** : `doctype.jobs.keep_runs` (défaut 30 jours), purgé à l'écriture d'une nouvelle ligne du même `job_id`, dans la
  même transaction — exactement ce que `purge_versions` fait déjà pour l'historique. Pas de job pour purger le journal des jobs.

**Mise à jour du 25 novembre 2026 — les tâches récurrentes sont livrées, sans D30.** D30 date d'avant `doctype_jobs` (24 nov.,
traoreera/doctype#71), qui a apporté ce que cette étude voulait obtenir de Redis : un bail en base, une clé d'unicité tranchée par
la base, la reprise après un arrêt. Il manquait le DÉCLENCHEUR, et la liste des organisations pour qui déclencher. Les deux sont
dans le moteur (`jobs.py`, `presence.py`, CLAUDE.md « Recurring jobs ») : `register(…, daily_at="02:30" | every=900)`, une tâche
par organisation qui a des documents du plugin et par période, la période prise par une écriture conditionnelle dans la
transaction qui dépose la tâche. Deux processus, ou dix, déposent donc UNE tâche : il n'y a ni Redis à exiger ni démarrage à
refuser, et l'ordonnanceur d'xcore n'est pas employé. D31 (un journal d'exécution) est tenu par les tâches elles-mêmes : état,
message, essais, dates, purgées après `keep_days`. Les deux « décisions proposées » ci-dessous sont celles qui ont été retenues :
pas de dédoublement (une clé par tâche et par organisation), des écritures rejouables par un nom déterministe.

#### Décisions proposées, non confirmées

- **Un job qui déborde sur son exécution suivante** : `max_instances=1` et `coalesce=True`. Une exécution qui dure plus longtemps
  que la période ne se dédouble pas, et les ticks manqués se fondent en un seul au retour.
- **Idempotence** : un nom déterministe plutôt qu'un verrou applicatif. Rejouer une tâche échoue alors en 409 `already_exists`,
  comme le journal de stock le fait déjà avec `<voucher>.<ligne>.in|out`. C'est la base qui tranche, donc c'est vrai même en
  concurrence.
- **L'auteur d'une écriture planifiée** : un contexte système nommé par sa raison, et `owner = "job:<job_id>"` — jamais
  l'identifiant d'un utilisateur. Conséquence voulue : les règles de notification, qui ne préviennent jamais l'auteur d'un
  changement, préviennent ici **tout le monde**, puisque l'auteur n'est personne.

### 3.2 Étude — le Workflow (22 octobre 2026)

Rien n'existe dans le dépôt (aucun code, aucun champ) : le mot n'apparaît que dans les contrats de palier. Mais trois choses déjà
construites contraignent entièrement sa forme, et c'est là qu'est le sujet — pas dans les états ni les transitions, qui sont faciles.

#### Ce que le Workflow devra épouser

**1. `docstatus` EST déjà un automate.** Brouillon → soumis → annulé, avec tout ce qui s'y accroche : `Query.transition` (UN
`UPDATE` conditionnel sur l'état ET la version, donc idempotent et sûr en concurrence, exécuté EN PREMIER dans la transaction),
des grants `submit`/`cancel` distincts de `write`, des hooks transactionnels (`on_submit`, `before_cancel`, `on_cancel`,
`on_update_after_submit`) qui écrivent d'autres documents, le gel du document soumis (`allow_on_submit` près), l'amendement,
l'historique (`submit`/`cancel`), les événements du bus et un `docstatus` filtrable et triable. Un Workflow qui ignorerait cet
automate en créerait un second sur le même document.

**2. Les rôles ne comptent pas, ici.** `PermissionEntry._not_a_role` refuse `role:…` avec un message explicite (« citez un
grant »), parce qu'un nom de rôle est du texte libre, propre à chaque organisation, chez xauth (`context.py` : « Noms de rôle :
informatifs. Aucune règle de DocType ne s'y fie »). Or **un Workflow de Frappe est défini par des rôles** : « l'approbateur est le
rôle Responsable ». C'est l'écart central à combler : ici une transition sera ouverte par un **grant**.

**3. Il y a un précédent, et il contredit le contrat de 40 %.** `palier40.md` §13 disait : « Rapports et workflows sont définis en
YAML, jamais écrits en code par DocType ». Depuis, la phase C4 a fait des **règles de notification des DOCUMENTS** éditables par
l'organisation dans le Desk, bornés par une garde (l'auteur d'une règle doit pouvoir lire TOUS les documents du type) et des
limites écrites noir sur blanc. Les deux voies existent donc dans le dépôt, et il faut choisir pour le Workflow.

#### Le vrai sujet : un automate, ou deux ?

| | Ce que ça donne | Ce que ça coûte |
|---|---|---|
| **A. Un seul** — chaque état du workflow déclare son `docstatus` ; une transition fait `Query.transition` ET écrit le nouvel état | une seule vérité sur « où en est ce document » ; les hooks, le gel, l'historique, l'amendement continuent de marcher sans rien changer | il faut décider ce que deviennent `/submit` et `/cancel` sur un type à workflow (je dis : refusés, 409, en nommant la transition à employer) |
| **B. Deux, superposés** — un champ d'état avec ses transitions, orthogonal à `docstatus`, certaines transitions appelant la soumission | le moins intrusif à écrire | deux vérités, donc des combinaisons absurdes : « Approuvé » sur un document annulé. C'est le genre d'incohérence qu'on découvre en production |
| **C. Le workflow pour les types NON soumettables seulement** | aucun recouvrement, rien à arbitrer | le besoin réel (faire approuver une facture) est précisément sur les types soumettables |

**Je recommande A.** Un document a un état, pas deux.

#### Les questions qui restent, et ce que j'en pense

1. **Qui a le droit de faire une transition ?** Pas un rôle (voir ci-dessus). Soit on réutilise les grants existants quand la
   transition change le `docstatus` (`…:facture:submit`), soit chaque transition ouvre son propre grant
   (`…:facture:workflow_approuver`), ce qui multiplie les grants mais dit exactement qui fait quoi. Je penche pour le second, avec
   le premier en secours pour les transitions qui soumettent ou annulent.
2. **Séparation des pouvoirs.** « Le demandeur ne peut pas approuver sa propre demande » est le besoin le plus courant d'un
   workflow. Le moteur a déjà `if_owner` dans `Scope` : une transition portera un drapeau du même genre (`not_owner: true`), et
   c'est le même interprète qui tranchera.
3. **Où vit l'état ?** Une vraie colonne `workflow_state` (comme `docstatus`, ajoutée au démarrage par la migration additive qui
   existe déjà), parce que la transition doit être un `UPDATE` conditionnel sur l'état : sans ça, deux approbations simultanées
   passeraient toutes les deux. Un champ de `data` serait filtrable mais ne donnerait pas cette garantie aussi proprement.
4. **Où vit la DÉFINITION ?** C'est le choix politique. En **YAML du plugin** : une seule source, validée au chargement, aucune
   surface d'attaque — mais un administrateur ne peut pas ajouter une étape d'approbation sans développeur, ce qui est exactement
   ce que le palier 70 % cherchait. En **document par organisation** (comme les règles de notification) : configurable sans code,
   mais une personne qui édite le workflow peut supprimer l'étape d'approbation qui la gêne, et les hooks du plugin s'accrochent à
   des transitions qu'elle renomme. Je recommande **YAML d'abord**, et une couche par organisation seulement quand les permissions
   par champ (groupe F) existeront pour la borner.
5. **Ce qui arrive aux documents en vol** quand le workflow change (un état disparaît) : le même problème qu'une règle de
   notification devenue invalide. Au minimum : ne jamais bloquer un document dans un état inconnu, le dire au chargement.

#### Ce qui a été fait (27 octobre 2026)

A, avec les points 1, 2 et 3 tranchés comme ci-dessus. S'y ajoutent, le 27 octobre :

- **l'état est une colonne comme `docstatus`** : filtrable (`builder.SYSTEM_FILTERS`), triable (`query.SYSTEM_SORTABLE`),
  groupable dans un agrégat ; un type sans workflow le refuse (`no_workflow`). Le Desk montre l'état métier dans la colonne
  d'état et son sélecteur offre les ÉTATS du workflow au lieu de « Brouillon / Soumis / Annulé » — jamais les deux à la fois.
- **une condition par transition** (`condition:`, le langage `expr.py`) : une règle MÉTIER, pas un droit. Elle est compilée une
  fois (`CompiledDocType.transition_conditions`), jugée sur le document STOCKÉ par un seul interprète
  (`DocumentService._transition_open`) aux DEUX portes : `/transitions` n'offre pas l'action (sinon l'utilisateur apprendrait la
  règle par un échec) et l'écriture la refuse (422 `transition_condition`). L'écriture conditionnelle sur (version, état) ferme
  la course : un document modifié entre la lecture et l'écriture rend un conflit de version, jamais une transition jugée sur un
  contenu que personne n'a lu. Mêmes refus au chargement que `depends_on` (champ inconnu, Table, Password/JSON, Decimal).

Reste le point 4 : la couche par organisation, toujours en attente de la même décision.

#### Ce que je ne ferai pas sans décision

Rien. Les points 1 et 4 changent la nature de ce qu'on écrit ; les autres sont des détails d'implémentation que je peux trancher
seul si tu me laisses faire.

### 3.3 xflow — ce qu'il couvre, ce qu'il ne couvre pas (23 octobre 2026)

L'utilisateur signale un moteur existant : `../orchestra-backend/app/xflows` (plugin xcore `xflow`, 4 700 lignes, documenté,
avec migrations et exemples). Lu avant toute conclusion.

#### Ce que c'est

Un **orchestrateur d'actions IPC**, pas un automate de documents. Son modèle : un *trigger* (bus d'événements, cron, webhook,
IPC, manuel) déclenche une suite de *steps* — `action` (appeler l'action d'un autre plugin), `condition`, `switch`, `foreach`,
`parallel`, `wait`, `transform`, `template`, `ai` — avec retry exponentiel, timeout, file morte et reprise après crash, le tout
journalisé par run. Son exemple `relance_facture.yaml` dit tout : cron à 9 h → `billing.overdue_list` → `foreach` →
`mail.send` avec 2 réessais.

Il n'a **aucune notion de document, d'état porté par un document, d'approbation, ni de bouton sur une fiche**. Ce n'est donc pas
le « Workflow » de l'inventaire Frappe, et ça ne remplace pas §3.2.

#### En revanche, il répond à §3.1 mieux que ce que je proposais

Déclencheur cron, réessais, file morte, webhooks entrants ET sortants, journal des exécutions, reprise après crash : c'est
l'ordonnanceur, les webhooks, une partie des documents récurrents et des rapports par e-mail — **quatre lignes de l'inventaire**,
déjà écrites, dans l'écosystème de l'utilisateur. D30 et D31 (le cadre de jobs et la table `xdt_job_run`) deviennent en grande
partie inutiles : le moteur n'aurait pas à planifier, mais à **exposer des actions** que xflow orchestre — ce qu'il fait déjà
(`doc.create`, `doc.submit`, `doc.list`, `doc.aggregate`… sont des actions xcore depuis le palier 20 %).

#### Le seul vrai obstacle : l'identité

`WorkflowEngine` appelle `self.plugin.call_plugin(plugin_name, action, payload)` — **sans principal et sans tenant**. Or :

- `RequestContext.from_ipc` lève `unauthenticated` (401) quand il n'y a pas de principal. Un step xflow qui appellerait
  `doc.create` échoue donc immédiatement — c'est le bon comportement (fermé par défaut), pas un bogue à contourner.
- Et une règle dure de ce moteur l'interdit de toute façon : **`tenant_id` et `owner` ne viennent JAMAIS d'une charge utile**
  (D3, D17, D20). Élargir `doc.*` pour accepter un tenant dans le payload reviendrait à démonter le cloisonnement.

Le précédent qui marche existe déjà dans le dépôt : **`balances.verify`** (plugin `stock`) est une action d'OPÉRATEUR qui prend
`{"tenant": …}`, s'exécute en **contexte système nommé par sa raison**, et n'est joignable que par la clé du plugin — une porte
étroite, explicite et traçable, pas un élargissement des actions ordinaires. C'est la forme que doit prendre la jonction.

Restent à trancher : **quelles écritures** un workflow peut faire (créer un document récurrent, oui ; soumettre à la place d'un
humain, c'est autre chose), **au nom de qui** (`owner = "xflow:<workflow>"`, jamais l'identifiant d'un utilisateur), et **par
tenant** (un run par organisation, ou un run qui reçoit l'organisation en entrée — xflow a déjà un `tenant_id` sur ses runs,
mais ne le propage pas aux appels).

#### Conclusion

Deux moteurs, deux métiers, une couture nette :

- **xflow orchestre** : cron, webhooks, réessais, enchaînements entre plugins — §3.1 est répondu par lui, pas par du code neuf ici.
- **xcore-doctype garde l'état du document** : états, qui a le droit de transiter, gel, boutons de la fiche — inséparables de
  `docstatus`, des grants et du périmètre de lecture (§3.2 reste entier).
- **La couture** : une transition du moteur émet déjà un événement sur le bus (`doctype.<type>.after_submit`), et xflow sait
  justement se déclencher sur un événement (`TriggerType.EVENT`). Le moteur dit *ce qui est arrivé* ; xflow décide *ce qu'on en
  fait*. Aucun des deux n'a besoin de connaître l'intérieur de l'autre.

**Fait le 5 novembre 2026.** xflow est livré AVEC le moteur (`src/xcore_doctype/platform/xflow`, posé par `install`) et une
transition le nomme (`flow:` dans le YAML, `flows.py`) : lancé après le commit, au nom de l'acteur, sans jamais défaire la transition
(`docs/guide.md` §3.8 ; preuve de bout en bout sur un vrai hôte : `tests/integration/test_xflow_host.py`, l'étape écrit avec
`owner = l'approbateur`). En le faisant tourner hors d'`app/xflows`, sept défauts d'xflow sont apparus et ont été corrigés : sa chaîne
Alembic importait `app.xflows` (refus de démarrer en production ailleurs) ; ses permissions nommaient `xflow.trigger` &co alors que
ses actions s'appellent `trigger`… (TOUTES refusées) ; deux `@action` empilés n'enregistraient qu'un nom (`trigger`, `deploy`,
`list_runs`, `pause` n'existaient pas) ; `allowed_callers: [xform]` refusait le moteur ; la charge utile choisissait l'organisation
(un plugin lançait les flux d'une autre) ; `deployed_by` pouvait venir du corps (un run planifié au nom de n'importe qui) ; un run
d'ÉVÉNEMENT partait sans identité. Restent : l'attente non durable (`wait` en mémoire, `wait_for_event` non implémenté).

### 3.4 Rendre `xflow` multi-tenant et identifié (23 octobre 2026)

Décision de l'utilisateur : « je veux un moteur générique et général au lieu de tout refaire ». L'examen donne raison à cette
direction — l'écart est beaucoup plus petit qu'il n'y paraissait.

#### Ce qui marche déjà, et que personne n'avait vu

**`call_plugin` d'xcore propage DÉJÀ le tenant et le principal** (`xcore/kernel/api/contract.py`) :

```python
tenant_id = _current_tenant_id.get(None) or self.ctx.tenant_id
return await self.ctx.caller(..., caller=self.ctx.name, tenant_id=tenant_id, principal=get_current_principal())
```

Il les lit dans les ContextVar de la requête en cours. Donc un step xflow exécuté **pendant** une requête (déclenchement manuel
par son API) transmet déjà l'organisation et l'utilisateur : `doc.create` marcherait tel quel, avec les droits du déclencheur.

**Et xflow est déjà multi-tenant dans son stockage** : `tenant_id` indexé sur les flows, les runs, les secrets de webhook et les
composites, avec des contraintes d'unicité par `(tenant_id, name)`. Le modèle est là.

**Le trou est donc étroit et nommable** : l'exécution **hors requête** — cron, file d'attente, reprise après crash, réessai
différé. Là, `_current_tenant_id` est vide (repli sur `ctx.tenant_id`, figé à « default » au chargement) et
`get_current_principal()` rend `None` : notre `from_ipc` lève `unauthenticated` (401). Ce n'est pas l'IPC qui manque d'identité,
c'est l'exécution différée qui l'a perdue.

#### Ce qu'il faut changer dans xflow

1. **Passer l'identité explicitement au lieu de la deviner.** `WorkflowEngine` appelle aujourd'hui
   `self.plugin.call_plugin(plugin, action, payload)` — la signature étroite. Il doit appeler
   `self.plugin.ctx.caller(plugin, action, payload, caller=…, tenant_id=run.tenant_id, principal=run.principal)` : le run connaît
   déjà son organisation, il ne la donne simplement à personne.
2. **Décider qui est « on » dans un run.** Deux cas, deux réponses :
   - déclenchement **manuel, webhook ou IPC** : l'identité du déclencheur, capturée au déclenchement ;
   - déclenchement **cron** : il n'y a pas d'utilisateur. Il faut une **identité de service** déclarée par le workflow, dont les
     droits viennent d'xauth — jamais fabriqués par xflow.
3. **Ne JAMAIS stocker de permissions dans un run.** Un principal stocké est une capacité stockée : un run rejoué trois jours plus
   tard agirait avec les droits qu'avait son déclencheur, même parti depuis. Stocker `sub` + `tenant_id`, et **re-résoudre les
   droits à l'exécution** (xauth expose déjà `xauth.get_user`, `xauth.has_permission`). Un run qui ne peut plus résoudre son
   identité échoue — il ne se rabat pas sur un contexte système.
4. **Des grants, pas des rôles.** Notre moteur refuse les noms de rôle par construction (`PermissionEntry._not_a_role`), parce
   qu'ils sont du texte libre par organisation. xauth compose déjà rôles → grants : l'identité portée par un run doit donc
   contenir des **permissions**, exactement ce que `from_ipc` attend. xflow n'a rien à savoir des rôles.
5. **Les droits sur le workflow lui-même existent déjà** : `xflow:workflows:read|write`, `xflow:runs:read|write`, `xflow:admin`,
   tous `tenant_grantable` sauf l'admin. C'est le même modèle que le nôtre, rien à inventer.

#### Ce que ça achète, au-delà de notre moteur

L'identité de service du point 2 est **le même besoin que les clés d'API** (groupe 2, élément 6, laissé en suspens parce qu'il
dépend d'xauth). Un compte de service xauth, avec ses grants, sert les deux : les workflows planifiés et les intégrations
externes. Une mécanique, deux lignes de l'inventaire.

#### Essayé pour de vrai (23 octobre 2026)

`xflow` copié dans `app/xflows`, chargé sur l'hôte de développement (`loaded=10`), un workflow d'essai déployé et déclenché avec
le jeton de l'administrateur. Trois résultats :

1. **Le tenant passe** : le run porte `tenant_id = 97fdc93a-…` (la vraie organisation), plus « default ». La propagation
   explicite fait son travail.
2. **L'identité ne passe pas — et pas seulement pour le cron.** Le step échoue sur `unauthenticated`. La raison est plus large
   que prévu : le déclenchement HTTP rend `{"status": "pending"}` **immédiatement** et exécute le run en tâche de fond. Il n'y a
   donc **jamais** de requête en cours quand un step tourne, même pour un déclenchement « manuel ». L'identité de service n'est
   pas un confort pour les tâches planifiées : elle est nécessaire à tout.
3. **Deux défauts de portabilité corrigés dans la copie** : le chemin `app.xflows` codé en dur pour Alembic (le dossier doit
   garder ce nom, même si le plugin s'appelle `xflow`), et `get_service("ext.websocket")` qui **lève** au lieu de rendre `None`
   sur un hôte sans WebSocket — ce qui faisait échouer tout le chargement.

Trois façons d'en sortir, par coût croissant :

| | Comment | Limite |
|---|---|---|
| **A. Le principal voyage avec la tâche** | capturé au déclenchement, passé à la file **en mémoire**, jamais persisté | un run repris après un crash n'a plus d'identité : il échoue (fermé par défaut), ce qui est acceptable |
| **B. Stocker `sub`, re-résoudre à l'exécution** | durable, survit au crash | `xauth.get_user` ne rend PAS les permissions : il faudrait une action xauth nouvelle (`xauth.principal`) — donc toucher à xauth |
| **C. Comptes de service** | la seule réponse pour le cron, où il n'y a aucun déclencheur humain | xauth encore, et c'est la même mécanique que les clés d'API (groupe 2, élément 6) |

**Les trois limites sont levées** (23 octobre), et prouvées sur l'hôte de développement.

Le principe retenu : **ne jamais stocker de permissions, stocker un identifiant, re-résoudre les droits à chaque exécution**.

- **xauth** gagne UNE action additive, `xauth.user.permissions` — elle enveloppe `PermissionService.get_permissions_for_user`,
  déjà servi en HTTP à qui détient `rbac:read`. Elle rend une liste de grants, rien d'autre : aucune décision, aucun effet de
  bord, et elle n'est joignable que par les plugins nommés dans `allowed_callers` (xflow y a été ajouté).
- **Un run retient `context._actor_sub`** (colonne JSON déjà existante : pas de migration) et ses droits sont redemandés à xauth
  une fois par run. Un compte désactivé ou un grant retiré arrête le travail, au lieu de le laisser courir avec les droits
  d'hier. Rien de capable ne reste en mémoire, donc un autre processus fait aussi bien.
- **Un cron n'a personne derrière lui** : le run s'exécute au nom de **celui qui a déployé le workflow** (`deployed_by`, retenu
  au déploiement, relu à chaque exécution).

Mesuré : quatre exécutions déclenchées par le planificateur, sans que personne n'y touche, toutes `success`, toutes dans la
bonne organisation, toutes avec l'identité du déployeur, chacune rendant le vrai agrégat du moteur.

**Quatre défauts de xflow trouvés en chemin, et corrigés dans la copie.** Le déclenchement planifié ne pouvait pas fonctionner
sur cette version d'xcore : `SchedulerService.add_job` s'appelle `trigger=` (pas `trigger_type=`), nomme son identifiant
`job_id` (pas `id`), pose lui-même `args` (xflow en passait d'autres, d'où « multiple values for keyword argument »), et il est
**synchrone** (xflow l'attendait). S'y ajoute un cinquième défaut, de cloisonnement : le run planifié partait en organisation
« default » et l'identifiant de job ignorait le tenant — deux organisations déployant le même workflow s'écrasaient.

Enfin, une règle de méthode, apprise deux fois : **l'identité ne passe jamais par la charge utile d'une action**. `@schema`
jette les clés non déclarées (c'est ainsi que `deployed_by` disparaissait en silence), et une charge utile est forgeable par
l'appelant. Les routes HTTP passent donc leur `AuthPayload` authentifié à une méthode interne ; les actions IPC lisent la
ContextVar du superviseur.

#### Ce qui reste vrai malgré tout

xflow identifié et multi-tenant **orchestre** ; il ne porte toujours pas l'état d'un document. Les approbations (§3.2) restent
dans le moteur : un état sur le document, un `UPDATE` conditionnel pour la concurrence, le gel, les boutons de la fiche. Ce que
xflow devient, c'est l'exécuteur des conséquences — et le déclencheur planifié dont nous avions besoin.

#### Avant d'y toucher

`orchestra-backend` est un dépôt voisin, en lecture seule pour moi jusqu'ici. Rien n'y sera modifié sans accord explicite.

### 3.5 Étude — l'éditeur de DocTypes : où vit une définition faite à l'écran ? (27 octobre 2026)

La question que le §0 avait laissée ouverte, et sans laquelle aucun écran ne peut être dessiné.

#### Trois contraintes, vérifiées dans le code

1. **Le registre est GLOBAL au processus** (`DocTypeRegistry._items`), pas par organisation. Un DocType est le même pour tout le
   monde. Une définition créée par une organisation serait donc visible par toutes.
2. **Les habillages, eux, sont par organisation** : `xdt_layout_override`, clé `(tenant_id, kind, target)`. Et les règles de
   formulaire qu'ils portent sont APPLIQUÉES à l'écriture par le serveur — il existe donc déjà un chemin où la validation d'un
   document dépend de l'organisation.
3. **Les grants se déclarent au démarrage, par plugin, en UN appel** (`rbac.declare` ; auth désactive ce qui manque de la liste).
   Rien ne permet aujourd'hui d'ajouter un grant à 14 h parce qu'une organisation vient de créer un type.

#### La réponse à « où résident les fichiers » : nulle part

**Une définition faite à l'écran ne doit pas être un fichier.** Un fichier n'a ni organisation ni propriétaire ; le moteur
n'écrit jamais sur le disque ; un conteneur peut avoir un système de fichiers en lecture seule ; et comme le registre est global,
le YAML déposé par une organisation créerait le type pour toutes les autres. Les fichiers ne reviennent que comme **export** —
télécharger un type pour le rejouer ailleurs — jamais comme source de vérité.

Elle vit donc **en base, par organisation**. Reste à savoir ce qu'on y met.

#### Deux ambitions, très différentes

| | Ce que l'utilisateur fait | Ce que ça coûte |
|---|---|---|
| **A. Champs personnalisés** | ajouter un champ à un type existant, depuis « Personnaliser » | l'habillage `form` existe déjà, par organisation, avec application serveur ; le type garde ses grants (un champ n'en demande pas) ; pas de registre par organisation à construire |
| **B. Types personnalisés** | créer un type entier depuis le Desk | le registre doit devenir **par organisation** (couche tenant au-dessus de la couche plugin, avec son cache et son invalidation) ; il faut une histoire de **grants dynamiques** (soit un jeu générique figé déclaré par `system`, soit une déclaration dynamique côté xauth) ; pas de hooks (aucun code derrière) ; un type de plugin ne pourra jamais citer un type d'organisation (il se charge avant) ; et la livraison ne l'emporte pas |

#### Ce que je recommande

**A d'abord, B seulement s'il le faut.** « Un non-développeur ajoute un champ » est le besoin réel derrière l'éditeur, et il
tient dans une mécanique qui existe : l'habillage de formulaire, déjà par organisation, déjà appliqué à l'écriture. Créer des
types entiers est un autre produit — il demande un registre par organisation et une refonte de la déclaration des grants, et il
amène des types qu'aucune livraison ne transporte.

Conséquence pour le front, qui est ta question suivante : **il n'y a pas d'« éditeur de DocType » à dessiner**, mais un onglet de
plus dans l'écran « Personnaliser » qui existe déjà — ajouter un champ, son type, son libellé, son caractère obligatoire —, avec
les mêmes garde-fous que les règles de formulaire actuelles (périmètre d'écriture total exigé, taille bornée, types opaques
refusés).

#### Le Desk : le Form Builder (27 octobre 2026)

Décision de l'utilisateur : « à la manière de Frappe ». La boîte « Habiller » (un JSON à éditer et un tableau de cases) devient une
page, `#/customize/<Type>` (« Personnaliser le formulaire », menus « ⋯ » de la fiche et de la liste) : à gauche les champs non placés
et « Ajouter un champ » ; au centre le formulaire tel qu'on le verra — onglets, sections, colonnes, champs en CARTES qu'on glisse ; à
droite les propriétés de ce qu'on a choisi. Elle écrit EXACTEMENT le même habillage qu'avant (`layout`, `fields`, `added`) : aucune
règle nouvelle côté serveur, deux ajouts seulement —

- la disposition de l'organisation peut **placer les champs qu'elle ajoute** (avant, ils tombaient toujours dans le dernier bloc, quoi
  qu'on fasse) ; leurs propriétés restent dans leur propre définition (`added`), jamais dans `fields` ;
- `GET /override/form` rend `labels`, le libellé de chaque champ selon l'APPLICATION, que le panneau montre à côté de celui de
  l'organisation (`/meta` ne sert plus que le second).

Les règles du serveur sont tenues AVANT l'enregistrement par le modèle pur (`lib/formbuilder.ts`) : une colonne ou une section vide
n'est jamais envoyée, 1 à 4 colonnes, des onglets pour toutes les sections ou aucune, nommés et distincts. Le glisser-déposer est le
natif du navigateur (sans dépendance) et a son équivalent au clavier dans le panneau (monter, descendre, colonne, section, placer,
retirer) ; un champ déposé sur le TITRE d'un onglet va à la fin de cet onglet. Preuve dans Chromium : `ui/e2e/formbuilder.e2e.mjs`
(un vrai glisser-déposer, un champ ajouté, la fiche qui suit la nouvelle disposition, téléphone, thème sombre, retour à l'application).

#### Le Desk : le mode développeur (27 octobre 2026)

Le même constructeur, pour un type ENTIER, à la manière du DocType de Frappe en developer mode — et la même réponse au « où vit une
définition faite à l'écran ? » : **dans un plugin, jamais en base**. On bâtit le type, le serveur le juge, on télécharge le YAML et on
le pose dans le dossier `doctypes/` du plugin. Rien n'est enregistré : §3.5 option A tient.

- **Fermé par défaut** : `doctype.desk.developer_mode: true` dans le manifeste (une ligne commentée l'y montre), servi au Desk par
  `config.json` (`developer`). Fermé, les deux routes répondent 404 `developer_mode_off`, comme une route qui n'existe pas.
- **Deux routes, aucune écriture** (`devtools.py`) : `GET /devtools/doctype/<Type>` rend la définition D'ORIGINE (le YAML du plugin,
  sans extension D26 ni champ d'organisation ; il faut pouvoir lire le type) ; `POST /devtools/check` (et l'action `doc.devtools.check`)
  juge une définition COMME AU CHARGEMENT — schéma, compilation, puis liens, tables, `fetch_from`, filtres et unités dans un registre
  d'essai qui contient tous les autres types (enfants d'abord) — et rend son YAML (sans les valeurs par défaut, dans l'ordre du schéma)
  et les grants que le plugin devra déclarer ; un refus est rendu ligne par ligne (`fields.1.options : …`).
- **Le Desk** (`#/dev/doctype/<Type>?`, `DoctypeBuilderView`) : la palette des 24 types de champ, le canevas partagé avec
  « Personnaliser » (`FormCanvas`, `SectionPanel`), le panneau de TOUTES les propriétés d'un champ (`DevFieldPanel` : type, valeurs,
  cible d'un lien, conditions, `fetch_from`, unique, fixé à la création…) et celui du type (nom, module, nommage, champ titre, table
  enfant, soumettable…). Renommer un champ le renomme partout (disposition, titre, nommage, `fetch_from`, DynamicLink) ; masquer un champ
  le retire du formulaire (le schéma refuse un champ masqué placé). Ce que le constructeur n'édite pas — hooks, permissions, workflow,
  vues — voyage tel quel. Entrées : la palette de commandes (« Nouveau type de document ») et le menu « ⋯ » d'une liste (« Modifier le
  type »).
- **Preuve de bout en bout** (`ui/e2e/devbuilder.e2e.mjs`) : un type bâti dans Chromium (une liste de choix, un lien vers `Customer`
  glissé dans une nouvelle section), téléchargé, puis CHARGÉ par `xcore-doctype check` comme un plugin le chargerait ; un refus lu ligne
  par ligne ; `Customer` rouvert garde son bloc `permissions`.

#### Ce qui reste à trancher si on vise B un jour

Le nom du module d'un type d'organisation (et donc le premier segment de ses grants), qui déclare ces grants à auth et quand, ce
qu'il advient d'un type quand l'organisation qui l'a créé est supprimée, et comment on exporte/réimporte pour passer d'une
organisation à l'autre.

#### Réalisé — l'option B, autrement (types d'organisation, fin décembre 2026)

L'option B a été faite, avec des réponses différentes de celles esquissées ci-dessus :

- **La contrainte 1 est levée par clonage, pas par un second registre** : `DocumentService.for_context(ctx)` repart du registre des
  plugins et y enregistre les définitions de l'organisation, lues dans les overrides `doctype_definition`
  (`features/tenant_doctypes.py`). Chaque requête a SON service (`TenantDocumentProxy`) ; le registre des plugins reste global et
  intangible, un plugin ne peut jamais citer un type d'organisation (il n'existe que dans le clone du tenant).
- **Module et grants** : `module` est forcé à `custom`. Les grants dynamiques n'existent pas — un type d'organisation cite des
  grants EXISTANTS : `system:system_settings:write` par défaut sur chaque action, ou ceux choisis à l'écran (« Droits » du
  constructeur : `@authenticated`, ou une permission délégable du tenant, avec `if_owner`). Les hooks, `source` virtuel et tables
  imbriquées restent refusés ; la structure se fige à la première fiche (`doctype_in_use`), les droits et libellés/disposition
  restent modifiables.
- **Cycle de vie** : `PUT/GET/DELETE /doctype-definitions` (grant `system:system_settings:write`), suppression refusée si des
  documents existent ou si un autre type de l'organisation le référence. La suppression de l'organisation emporte ses overrides
  avec elle ; l'export reste le YAML de `devtools.check` ou de l'aperçu, à rejouer dans un plugin.
- **Le Desk** : `/custom-doctypes` (liste, création, édition, suppression) partage le même constructeur que le mode développeur
  (`DoctypeBuilderView`, prop `organization`) — champs, sections, conditions, nommage, flags, et désormais les droits. Preuves :
  `tests/unit/test_tenant_doctypes.py`, `tests/integration/test_tenant_doctypes_api.py`, `ui/tests/customdoctypeview.spec.ts`.

### 3.6 La couche par organisation d'un workflow (27 octobre 2026)

Le point 4 du §3.2 était resté en attente : « l'automate vit dans le YAML, une couche par organisation seulement quand on saura
la borner ». Voici la borne, et ce qu'elle permet.

#### Ce qui interdit de rendre l'automate entièrement modifiable

Trois obstacles, dont le premier est rédhibitoire et n'a rien d'une préférence de style :

1. **Les grants sont déclarés au CHARGEMENT du plugin.** Une transition s'ouvre par un grant (`hr:leave_request:workflow_approuver`)
   que le plugin annonce à xauth une fois, au démarrage, et qu'xauth distribue aux rôles. Une transition qu'une organisation
   inventerait porterait un grant qu'xauth n'a jamais entendu : personne ne pourrait le détenir, donc personne ne pourrait faire
   cette transition. Elle serait morte à la naissance.
2. **Les hooks s'accrochent aux états.** `on_submit` / `before_cancel` / `on_cancel` tournent parce qu'un état impose un
   `docstatus`. Renommer ou supprimer un état d'une organisation ferait tourner — ou plus tourner — du code du plugin sans que le
   plugin le sache.
3. **Les documents en vol.** Un état qui disparaît laisse des documents dans un état que l'automate ne connaît plus : ni
   transition possible, ni retour en arrière.

#### Ce qu'une organisation peut faire : RESSERRER, jamais inventer

Exactement la doctrine des règles de formulaire (`form_rules` : « ils ne font que RESSERRER »). Sur une transition que le YAML
déclare déjà, une organisation peut :

| Retouche | Ce que ça dit | Pourquoi c'est sûr |
|---|---|---|
| `closed: true` | cette transition n'existe pas chez nous | ferme un chemin, n'en ouvre aucun |
| `condition: <expr>` | en plus de la condition du YAML (ET, jamais OU) | une condition ne peut que refuser davantage |
| `not_owner: true` | l'auteur ne fait pas cette transition | ajoute une séparation des pouvoirs, ne l'enlève jamais |

Et rien d'autre : **pas de nouvel état, pas de nouvelle transition, pas de renommage, pas de changement de `docstatus`, pas de
desserrage** (on ne retire pas le `not_owner` du YAML, on ne vide pas sa condition). Les trois obstacles ci-dessus tombent
d'eux-mêmes : les grants restent ceux que le plugin a déclarés, les états et leurs `docstatus` sont intacts donc les hooks aussi,
et aucun document ne se retrouve dans un état inconnu.

Ce que ça ne permet donc pas : **ajouter une étape d'approbation qui n'est pas dans le YAML**. C'est le prix du point 1, et il est
assumé — ajouter une étape suppose un grant, donc un passage par le plugin. Une organisation peut en revanche *durcir* la chaîne
que le plugin lui donne, ce qui est la demande courante (« chez nous, un congé de plus de dix jours n'est approuvé que par
quelqu'un d'autre que le demandeur, et seulement s'il porte un motif »).

#### Les décisions d'implémentation

- **Un genre d'habillage à part** (`kind: workflow`, cible = le nom du type), jamais PERSONNEL : un automate est partagé, une
  « vue personnelle de l'approbation » n'a aucun sens. Il se range dans `xdt_layout_override` comme les autres, aucune migration.
- **Jamais fusionné dans la définition.** Les champs ajoutés (§3.5) repassent par `parse_definition` ; un workflow, non. Retirer
  une transition d'une `WorkflowDef` peut rendre un état injoignable, donc faire ÉCHOUER la validation du schéma : un habillage
  stocké casserait alors toutes les requêtes du type. Les retouches vivent dans un objet à part (`builder.WorkflowRules`, comme
  `FormRules`) que les DEUX portes consultent — `/transitions` et l'écriture — par le même interprète.
- **Pas de cul-de-sac** : un état qui avait une sortie doit en garder une. Fermer la dernière transition qui part d'un état est
  refusé à l'enregistrement (`workflow_dead_end`, en nommant l'état), sinon un document s'y échouerait sans recours. Une
  *condition* qui ne serait jamais vraie produirait le même blocage, mais ça ne se vérifie pas sans évaluer des données : c'est
  une règle métier, elle est de la responsabilité de qui l'écrit.
- **Qui l'écrit** : qui peut modifier TOUS les documents du type (`scope.level == "all"`, 422 `workflow_reserved`), comme les
  règles de formulaire et les champs ajoutés. Une chaîne d'approbation lie tout le monde ; quelqu'un qui n'écrit que ses propres
  documents ne lève pas l'approbation qui le gêne.
- **Lecture tolérante**, comme tout habillage : une retouche qui vise une transition disparue du YAML, ou dont la condition ne
  compile plus, est ignorée — le YAML reprend la main pour celle-là, jamais une page cassée ni un type inutilisable.

#### Le Desk : l'éditeur en graphe (27 octobre 2026)

Décision de l'utilisateur : « à la manière de Frappe », graphe + resserrement seulement (pas d'état ni de transition inventés par une
organisation), dessiné avec Vue Flow (`@vue-flow/core`, MIT, la bibliothèque du Workflow Builder de Frappe).

- **Une page, plus une boîte** : `#/workflow/<Type>` (`WorkflowBuilderView.vue`), ouverte depuis le menu « ⋯ » de la liste et de la
  fiche, et depuis « Personnaliser ». Les états sont des cartes (`components/workflow/StateNode.vue` : nom, état de document par une
  bordure colorée, « Départ », « Fin », « Bloqué »), les transitions des flèches dont l'étiquette dit l'action et ce qui la resserre
  (filtre = condition, cadenas = pas par l'auteur, barrée et en pointillés = fermée). À droite, les propriétés de ce qu'on a choisi :
  pour une transition, ce que l'APPLICATION exige (le droit — `grants` de `GET /override/workflow`, celui du YAML sinon la convention —,
  sa condition, `not_owner`) puis ce que l'ORGANISATION y ajoute ; pour un état, ses transitions entrantes et sortantes, cliquables.
- **Tout lecteur du type voit le circuit** ; seul qui modifie tous ses documents (`rights.write === 'all'`) y change quelque chose.
  Un cul-de-sac se signale sur la carte et dans un bandeau, et l'enregistrement est grisé (la règle de `lib/workflowedit.deadEnds`,
  la même que le serveur). Rouvrir tout ce qui était fermé RETIRE l'habillage au lieu d'enregistrer un habillage vide.
- **Placement** (`lib/workflowgraph.ts`, pur, testé) : de gauche à droite, chaque état dans la colonne de sa distance au premier ; une
  flèche qui revient en arrière passe par-dessous. Les cartes se déplacent pour lire (position gardée dans CE navigateur,
  « Réorganiser » la rend), jamais ne se relient ni ne se suppriment (`nodes-connectable` faux, `delete-key-code` nul). Le graphe est
  recadré quand le canevas change de taille.
- **Clavier** : chaque carte et chaque étiquette est UN bouton ; les enveloppes focalisables de Vue Flow sont coupées (sinon deux
  arrêts de tabulation par élément, et un texte d'aide en anglais qui promettait « delete to remove it »). Le panneau liste aussi
  toutes les transitions : le graphe se parcourt sans souris.
- **Preuves** : `tests/workflowgraph.spec.ts`, `tests/workflowbuilder.spec.ts` (chaque règle vérifiée par mutation), et
  `ui/e2e/workflow.e2e.mjs` dans Chromium avec la fixture `flux` (fermer « Reprendre », la seule sortie offerte à l'auteur : offerte
  avant, plus après ; téléphone sans débordement ; recadrage ; thème sombre).

#### Ce qui reste hors de cette tranche

Ajouter un état ou une transition (point 1 ci-dessus : il faudrait qu'xauth sache déclarer un grant après le chargement), et
l'historique des retouches d'automate (qui a fermé quelle transition : `xdt_layout_override` ne garde que l'état courant et son
auteur).

### 3.7 Décision — le calcul : `compute:`, et les quantités en décimal exact (27 octobre 2026)

La question est arrivée en butant sur un fait : **une facture ne peut pas avoir de total.** Mesuré sur le jeu d'ERP —
`amount`, `net_amount`, `total`, `grand_total`, `total_taxes_and_charges`, `outstanding_amount` sont tous `read_only`, donc
l'utilisateur ne peut pas les saisir, et **aucun mécanisme de calcul déclaratif n'existe** dans le schéma (`expr.py` le dit
dans sa grammaire : « pas d'arithmétique »). `fetch_from` ne sait que COPIER la valeur d'un document lié.

Ce n'est donc pas une imprécision à corriger plus tard : c'est structurel, et cela conditionne la façon d'écrire les 136
pièces soumettables. D'où trois décisions, prises avant d'écrire le moindre hook.

**Décision 1 — les quantités passent en `Decimal`. FAIT le 28 oct.** (T14 d'`erp-doctypes.md` : 273 champs, 92 types, 27 défauts canonisés, `scripts/qty_to_decimal.py`, invariants dans `tests/unit/test_erp_doctypes.py` ; les 10 mappings à quantité vérifiés exacts par `same_number_kind`.) Le cas canonique est `amount` (Currency, 2 décimales) `= qty × rate`,
or `qty` est aujourd'hui un `Number`, un flottant (274 champs de quantité dans ce cas ; le jeu compte 915 Currency pour
663 Number). Multiplier un flottant par un décimal exact pour produire de l'argent exigerait une règle d'arrondi — et
arrondir de l'argent est une question métier, pas technique. Le moteur refusant déjà un flottant pour un montant, on ne
fait pas entrer le flottant par la porte du calcul : les quantités deviennent exactes, avec une échelle déclarée. La
migration du YAML est mécanique (même forme que les T1-T13 d'`erp-doctypes.md`). Conséquence heureuse : le « reste à
faire » du mapper (`mapper.md` §5) devient exact pour les quantités aussi, et `same_number_kind` y reste satisfait
puisque les deux côtés bougent ensemble.

**Décision 2 — un `compute:` à vocabulaire FERMÉ, et non une arithmétique dans `expr.py`. FAIT le 28 oct.** (`compute.py` : 62 tests purs, 13 contre une base ; jeu d'ERP : T15, 44 champs.) `expr.py` vaut par deux
choses : il est minuscule, et il est JUMELÉ au navigateur (même arbre, même sémantique, vecteurs partagés). Y ajouter
l'arithmétique, ce serait la grammaire, l'évaluateur Python, son jumeau TypeScript, les vecteurs, et des règles de
promotion numérique — en risquant d'embrouiller la sémantique volontairement stricte des conditions (`1 == true` est
faux). Or le besoin n'est pas un langage, c'est **trois formes** :

    compute: qty * rate              # produit de champs voisins (sur la ligne)
    compute: sum(items.amount)       # somme d'une colonne de lignes (sur le parent)
    compute: grand_total - paid_amount   # somme ou différence de champs voisins

Fermé, donc testable exhaustivement, et le Desk le reflète à peu de frais — il prévisualise déjà `fetch_from` en direct.
Un champ `compute:` est écrit par le SERVEUR à chaque écriture, comme `fetch_from`, et reste `read_only` pour le client.
À préciser à l'implémentation : l'échelle du résultat (celle du champ qui reçoit), le refus au chargement d'un `compute:`
qui mélange des genres numériques (la règle existe déjà : `mapping.same_number_kind`), et ce qu'une somme fait d'une
table vide (zéro, pas null).

**Décision 3 — les états à deux dimensions sont une affaire de moteur.** `aggregate` ne regroupe que sur UN champ
(`query.py` : un `select(key, *cols).group_by(key)`), or une balance générale est une matrice compte × période et une
balance de stock une matrice article × entrepôt. Trois modules en ont besoin — `accounts`, `stock`, `manufacturing` — et
leur faire écrire trois extensions JavaScript serait l'erreur qu'on vient d'éviter avec le mapper : trois moteurs de
rapport dans du code de confiance chargé chez chaque utilisateur. On ajoute donc un second axe de regroupement et un type
de vue « rapport mesuré » déclaré en YAML, avec une borne sur le PRODUIT des cardinalités (`MAX_GROUPS` vaut 400 pour un
seul axe). Resteront en JavaScript trois écrans, et non trois plugins : le lettrage des paiements, l'explosion de
nomenclature, la téléphonie.

**État au 12 déc. 2026 — décision 3 faite** : `/aggregate` accepte `group_by2` (un seul axe temporel, `periods` comblé pour
chaque valeur de l'autre axe, `limit` borné à 5000 sur le produit des cardinalités, parité SQL/mémoire), `views.matrix`
déclare le rapport mesuré en YAML et le Desk le dessine (tableau croisé, totaux, export CSV). Les balances du plan ERP
sont du YAML ; restent en JavaScript le lettrage des paiements, l'explosion de nomenclature et la téléphonie.

**Ordre imposé par ces décisions.** La migration des quantités (1) précède `compute:` (2), qui précède les hooks de
comptabilisation — sinon les 136 pièces s'écrivent deux fois. Le rapport mesuré (3) est indépendant.

**État au 28 octobre** : (1) et (2) sont faites. Une facture de `doctypes/` a désormais son total, exact et prouvé sur
la vraie définition. Les trois points que cette décision laissait « à préciser » sont tranchés et vérifiés dans
`compute.py` : l'échelle du résultat est celle du champ qui reçoit ; un PRODUIT arrondit (`ROUND_HALF_UP`, le seul
arrondi du moteur — c'est ce que déclarer `decimals: 2` veut dire) tandis qu'une ADDITION ne perd jamais de précision
(refusée au chargement) ; une somme de table vide vaut zéro. Et une chose que la décision n'avait pas prévue : un calcul
LIT un autre calcul (`grand_total = total + taxes` où `total = sum(items.amount)`), donc l'ordre se calcule par tri
topologique et seule la BOUCLE est refusée — l'interdire aurait rendu `compute:` inutile pour le cas qui l'a fait naître.
Reste (3), le rapport mesuré, et surtout les hooks eux-mêmes, qui attendent encore un plugin de module pour les héberger.

## 4. Ce qu'on vise

Les sept éléments des groupes 1 et 2 valent **7 lignes** de l'inventaire élargi (4 des 87, 3 des angles morts) : de 59 % à ~65 %. Le
pourcentage n'est pas le but (`palier70.md` §1 : l'inventaire est subjectif, chaque ligne vaut 1) ; le but est que les éléments 4 et 7
existent, parce que sans eux un administrateur ne peut ni restreindre ce qu'un collègue voit, ni défaire une suppression.
