# Plan : de `doctypes/` à un ERP qui fonctionne

**Plan du 29 oct. 2026.** Il part d'un audit mesuré du même jour : `doctypes/` (704 DocTypes, 22 modules) se
charge sans erreur, mais **aucune pièce n'écrit rien** (0 hook sur 704), et quatre manques du MOTEUR empêchent
d'écrire proprement les hooks d'un ERP. Ce plan dit dans quel ordre on les comble, puis dans quel ordre on écrit
les modules. Il complète `process/erp-doctypes.md` (l'état du jeu) et `process/programme.md` §3.7 (l'ordre des
marches 1a/1b/1c, déjà tenu : 1a et 1b sont faites).

## 0. Le constat, en chiffres

| Mesuré le 29 oct. | Valeur |
|---|---|
| DocTypes qui se chargent (`test_erp_doctypes`, `test_peer_modules`) | 704/704, un plugin par module possible |
| `hooks:` dans les définitions | **0** — les 136 pièces soumises n'écrivent ni grand livre ni stock |
| `workflow:` | 0 |
| fichiers avec `depends_on` ou `fetch_from` | 4 |
| champs `Currency` sans devise | **911/911** (le moteur n'accepte qu'un code ISO fixe dans `options`) — après M3/T16b : **51/911**, sur 27 types sans source de devise |
| ce qu'un hook peut faire dans sa transaction | `get` par NOM, `create`, `ensure`, `update` — aucune recherche, aucune somme |
| ce qu'un plugin peut ÉCRIRE hors d'un hook | **rien** (`doctype_documents` lit seulement ; une action IPC exige le principal de la requête xcore) |
| annuler une pièce encore citée par une pièce soumise | **permis** (une facture payée s'annule) |
| lecture hors transaction | 200 documents par page, pas d'agrégat dans le lecteur des plugins |
| lignes par table | 500 au plus |

Un détail qui change la forme du lot M2 : `GL Entry` et `Stock Ledger Entry` sont eux-mêmes **soumis** et citent
leur pièce (`voucher_type`/`voucher_no`, DynamicLink). Un refus naïf « une pièce citée ne s'annule pas » rendrait
toute pièce comptabilisée inannulable.

## 1. Lot M — le moteur (avant tout hook)

Quatre changements, dans cet ordre : M1 et M2 décident de la FORME des hooks d'`accounts` et de `stock` ; les
écrire avant obligerait à les réécrire. Chacun suit la règle du dépôt : une règle nouvelle a un test qui échoue
sans elle (mutation vérifiée), une méthode publique de `Query` a son scénario de fuite (`test_query_leak.py`).

### M1. Chercher et sommer dans la transaction d'un hook — taille M

`event.tx` gagne :

- `find(doctype, filters, *, order_by=None, limit=500, lock=False)` → la liste des documents qui répondent aux
  filtres, lus DANS la transaction (un hook voit ce qu'il vient d'écrire) ;
- `sum(doctype, field, filters)` → un `Decimal` exact (un Decimal ou Currency seulement ; un Number refusé).
- `sum(doctype, field, filters, by=<champ>)` → `{valeur: Decimal}` en UNE lecture (ajouté le 3 déc. 2026 pour la clôture
  d'exercice de l'ERP, qui solde chaque compte de gestion : une somme par compte relisait tout le grand livre 440 fois, 20 s sous
  SQLite pour 40 000 écritures).

Mêmes filtres typés que la liste (`coerce_filter`), même tenant (`Query._scope`), périmètre système (code de
confiance, comme le reste de `tx`). `lock=True` pose `FOR UPDATE` sur PostgreSQL ; SQLite n'a pas de verrou de
ligne et compte, comme aujourd'hui, sur la première écriture de la transaction.

Ce que ça débloque : annuler une pièce en retrouvant SES écritures (`find("GL Entry", {"voucher_no": …})`), le
reste à payer d'une facture, le solde d'un compte pour un contrôle de crédit, la file de valorisation du stock.
Le contournement actuel du plugin `stock` (des noms prévisibles `<pièce>.<ligne>.in`) reste valable là où il suffit.

**Preuves** : `find` égale `list` sur les mêmes filtres ; un hook voit sa propre écriture ; rien ne fuit d'un
autre tenant (scénario de fuite) ; `sum` exact sur 0,1 + 0,2 ; un refus du hook annule tout.

### M2. Refuser d'annuler une pièce encore citée — taille M

`cancel` refuse (409 `document_cited`, qui nomme les TYPES qui citent, jamais les documents) quand une pièce
**soumise** du tenant cite celle qu'on annule par un Link ou un DynamicLink — sauf les types que la pièce déclare
ignorer :

```yaml
# accounts/sales_invoice.yaml
cancel_ignores: [GL Entry, Payment Ledger Entry, Stock Ledger Entry]   # ses propres écritures, que ses hooks annulent
```

C'est le `ignore_linked_doctypes` d'ERPNext, mais vérifié AU CHARGEMENT (types connus, soumissibles). Les
références se cherchent sans le périmètre de l'appelant (comme `document_in_use` à la suppression), après un
`FOR UPDATE` sur la pièce (la même parade que la suppression contre la course). Le sens inverse — soumettre un
paiement pendant qu'on annule sa facture — est déjà tenu par `target_status: submitted` sur les liens entre pièces.

**Preuves** : facture payée → annulation refusée ; paiement annulé → la facture s'annule ; ses `GL Entry` ne la
bloquent pas ; un type inconnu dans `cancel_ignores` est une erreur de chargement ; course sur PostgreSQL.

### M3. La devise d'un montant vient d'un champ — taille S

**Fait (moteur, Desk, impression)** : `tests/unit/test_currency_from.py`. Écart au plan : 426 des 911 montants sont dans des LIGNES, d'où la forme `parent_currency` / `parent_company.default_currency` (le préfixe des conditions de ligne), jugée sur chaque parent de l'enfant. L'impression ajoute le CODE ISO (« 12.50 USD »), le Desk le symbole. **T16b fait** : 860 montants sur 911 (`scripts/add_currencies.py`, `process/erp-doctypes.md`), l'invariant de `test_erp_doctypes.py` nomme les 27 types qui gardent des montants sans devise au lieu d'exiger zéro.

`currency_from: currency` (un champ du même conteneur) ou `currency_from: company.default_currency` (un saut par
un Link), sur le modèle exact de `unit_from` : AFFICHAGE seulement, vérifié au chargement
(`registry._check_units` en est le patron), lu par le Desk (`formatCell`, `CellValue`) et par l'impression
(`printing._cell`). `options` garde son sens (une devise fixe) ; les deux ensemble sont refusés.

Puis la transformation **T16** dans `doctypes/` : poser `currency_from` sur les 911 champs, par TABLE vérifiée
pièce par pièce comme T15 (`currency` pour les montants de la pièce, `company.default_currency` pour les `base_*`),
jamais par une règle sur les noms. Invariant ajouté à `test_erp_doctypes.py` : aucun `Currency` sans devise.

### M4. Une porte d'écriture pour les plugins — taille M

**Fait** : `src/xcore_doctype/writer.py`, service `doctype_writer` ; preuves `tests/unit/test_writer.py` (SQLite et PostgreSQL) et un vrai bouton dans le plugin d'essai `stock` (`POST …/stock/quick-receipt`). Ajouts au plan : `ensure(…, unique=|name=)` pour rejouer une tâche sans double écriture (la base tranche, jamais « lire puis créer »), `transition` et `amend` parmi les méthodes, et la limite au module ne porte que sur l'ÉCRITURE (une tâche lit la société, l'actif…).

Un service exporté `doctype_writer`, deux portes et pas une de plus :

- `as_request(request)` : depuis une route HTTP du plugin, le contexte de l'UTILISATEUR (même vérification que
  `http_context`) ; ses droits s'appliquent comme sur l'API. C'est la porte des BOUTONS serveur (« Créer le
  paiement », « Rapprocher », « Récupérer les articles ») ;
- `system(tenant, reason)` : pour une tâche planifiée (amortissements, factures récurrentes, réapprovisionnement),
  périmètre système, historisé sous un acteur nommé par la raison (D20), **limité aux types du module du plugin**
  (son propre `module`) — une tâche d'`assets` qui doit comptabiliser le fait en SOUMETTANT sa pièce, dont les
  hooks écrivent le grand livre par `tx`.

Méthodes : `create`, `update`, `submit`, `cancel`, `delete`, exactement celles de `DocumentService` (aucun chemin
d'écriture parallèle). Les tâches elles-mêmes passent par l'ordonnanceur d'xcore (`xcdk`, importé `sdk`) :
attention, son backend par défaut `memory` n'a AUCUN verrou, chaque processus uvicorn lancerait la tâche — en
production il faut `backend: redis` ou un seul processus. Ce sera écrit dans la doc du service.

**Preuves** : un bouton respecte les droits de l'utilisateur (403/404 comme l'API) ; la porte système refuse un
type d'un autre module ; une tâche lancée deux fois dans la même transaction n'écrit pas deux fois (nom prévisible
ou `ensure`).

## 2. Lot P — les plugins de module (HORS de ce dépôt)

**Décision du 29 oct. :** les modules de `doctypes/` deviennent des plugins À PART, qui ne vivent pas dans ce dépôt
et sont traités séparément. Ce dépôt garde le moteur, le Desk et le jeu de définitions qu'ils reprendront ; il
n'écrit ni plugin de module ni hook métier. Ce qui suit est donc le plan de CES plugins, gardé ici parce qu'il dit
ce que le moteur doit leur offrir.

Après le lot M. Chaque module devient un plugin de confiance : `load_dir(nom, dossier, peers=True)`, un seul
`rbac.declare` de ses grants, son espace, ses hooks enregistrés par NOM. Rien de cela ne touche au moteur.

| Étape | Contenu | Pourquoi dans cet ordre |
|---|---|---|
| **P0** | Le gabarit d'un plugin de module, et `xcore-doctype new-module <nom>` qui le pose | 22 plugins de la même forme : on l'écrit une fois |
| **P1** | `setup` + `accounts` : Société, exercice, plan comptable (arbre), centres de coût ; comptabilisation de l'Écriture de journal, des Factures de vente et d'achat, du Paiement ; extourne à l'annulation ; reste à payer mis à jour par `tx.update` (`allow_on_submit`) | tout le reste comptabilise par lui |
| **P2** | `stock` : grand livre du stock, `Bin`, valorisation, Bon de livraison, Réception, Mouvement de stock, Inventaire | s'appuie sur P1 pour la valeur comptable du stock |
| **P3** | `selling` + `buying` : Devis → Commande → Livraison → Facture, Commande fournisseur → Réception → Facture ; pourcentages livré/facturé tenus par les pièces aval | la chaîne commerciale, faite de mappings (`created_from`) qui existent |
| **P4** | `hr`, `payroll`, `assets`, `manufacturing`, `projects`, `crm`, `support`, `quality_management` | chacun comptabilise par P1/P2 |
| **P5** | Plomberie : `regional`, `communication`, `edi`, `utilities`, `bulk_transaction`, `telephony`, `maintenance`, `subcontracting`, `erpnext_integrations` | contribuent à l'espace d'un autre (D27), peu de logique |

Pour chaque module, la même preuve : un scénario métier de bout en bout sur la VRAIE définition (soumettre,
lire les écritures produites, annuler, vérifier l'extourne), et un invariant qui ne dépend d'aucun scénario —
pour `accounts` : la balance générale somme à zéro ; pour `stock` : le solde recalculé du grand livre égale le
`Bin` (le `balances.verify` du plugin d'essai en est le patron).

En parallèle des modules, sans ordre imposé : les **workflows** d'approbation là où un circuit existe (achats,
notes de frais, congés), et l'enrichissement des formulaires (`depends_on`, `fetch_from`) — du YAML seulement.

## 3. Lot B — plus tard, quand le volume le demande

Ne bloque pas le démarrage ; à mesurer sur un jeu de données réaliste avant de trancher.

- **Tables dédiées et index** pour `GL Entry`, `Stock Ledger Entry`, `Payment Ledger Entry` (la phase B de
  `palier40.md`) : aujourd'hui dans la table JSON générique, ce qui coûtera sur les états à des millions de lignes.
- **États** : agrégats dans le lecteur exporté aux plugins (`doctype_documents`), et un filtre « ce nœud et ses
  descendants » pour les arbres (un compte de regroupement et ses sous-comptes).
  **Fait en partie le 5 déc. 2026 (0.6.2, M7 du programme de l'ERP)** : `find` et `sum` (avec `by=`) dans `doctype_writer` et
  `doctype_documents`, avec les droits de qui lit. `find` lit tout ce qui répond en UNE instruction, sans compte ni décalage, et
  refuse au-delà de `MAX_SCAN` plutôt que de tronquer : relire un type page après page coûtait le carré de sa taille (16 s sous
  SQLite, 4 s sous PostgreSQL pour les 13 458 écritures du compte de caisse d'un grand livre de 100 000 ; `find` : 0,8 s et
  0,28 s). Et la clause des permissions utilisateur n'est plus bâtie que pour les cibles des permissions de l'utilisateur, lues
  une fois par transaction (créer une pièce de stock de 300 lignes : 8,4 s → 1,3 s sous SQLite). Le filtre « ce nœud et ses
  descendants » reste à faire.
- **Le plafond de 500 lignes par table** : un inventaire ou un rapprochement le dépasse ; à rendre réglable par
  type plutôt qu'à relever pour tous.

## 4. Les décisions qu'il faut prendre avant P1

Fait dans `doctypes/` le 29 oct., en préparation des plugins : T16 (`depends_on`, `fetch_from` sur les pièces et
référentiels clés) et les circuits d'approbation des quatre pièces qui en ont un (`process/erp-doctypes.md` §3-§4).


1. ~~**Où vivent les plugins de module ?**~~ **Tranché le 29 oct. : hors de ce dépôt**, traités à part (§2) — depuis le 2 nov.
   dans `traoreera/erp`.
2. ~~**La méthode de valorisation du stock**~~ **Tranché le 2 nov. : coût moyen pondéré** (une valeur par `Bin`, recalculée à
   chaque entrée ; admis par le SYSCOHADA). FIFO reste possible plus tard. Fait dans le dépôt `traoreera/erp`.
3. ~~**Le périmètre de la première version**~~ **Tranché le 2 nov. : `setup`, `accounts`, `stock`, `selling`, `buying`, et la
   comptabilité au système OHADA (SYSCOHADA révisé)**, en français et en anglais (i18n : `translations.py`, `translations/fr.yaml`
   pour ces cinq modules, garde-fou dans `test_erp_doctypes.py`). OHADA (T18 de `erp-doctypes.md`) : numéro de compte obligatoire,
   « SYSCOHADA révisé » par défaut à la création d'une société, et le plan comptable en données (`charts/syscohada.yaml`, 117
   comptes) — **à faire valider par un expert-comptable avant la production**. Reste au plugin `accounts` (hors dépôt) : créer les
   comptes d'une société depuis ce fichier, et les états financiers au format SYSCOHADA (bilan, compte de résultat, TAFIRE).
4. **La porte système de M4 limitée au module du plugin** : c'est la proposition (une tâche ne contourne pas les
   règles d'un autre module) ; à confirmer.

## 5. Ce qui n'est pas dans ce plan

La traduction, les clés d'API, la corbeille et l'authentification forte dans le Desk restent dans
`process/programme.md` : elles ne conditionnent pas l'ERP.
