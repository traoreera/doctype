# Dépenses et trésorerie : ce que le moteur doit fournir (traoreera/doctype#103)

21 décembre 2026. Les règles de remboursement, de caisse, de banque et de comptabilisation restent dans `traoreera/erp`. Ici, seulement les
capacités génériques, avec la preuve de chacune.

## 1. Ce qui existe, et sert tel quel

| Besoin | Capacité du moteur | Preuve |
|---|---|---|
| Justificatifs | pièces jointes, champ `Attach` | `test_treasury_needs.py`, `test_collaboration_scope.py` |
| Approbation par un autre | `workflow:` avec `not_owner` | `test_treasury_needs.py`, `test_workflow.py` |
| Coordonnées bancaires réservées | `permissions:` sur un champ | `test_treasury_needs.py`, `test_field_permissions.py` |
| Montants exacts | `Currency`, `sum(..., by=...)` | `test_treasury_needs.py`, `test_one_pass_reads.py` |
| Prévision mois × sens, mois × compte | `/aggregate` avec `group_by2`, vue `matrix` | `test_treasury_needs.py`, `test_aggregate.py` |
| Appel entrant d'un tiers | clés d'API (`/api-keys`, `Bearer xdtk_…`) | `test_apikeys.py` |
| Écran à jour | temps réel | `test_realtime.py` |
| Tâches et reprises | `doctype_jobs` | `test_jobs.py`, `test_recurring_jobs.py` |

## 2. Ce qui manquait : la période

Le moteur n'accepte qu'UN filtre par champ, et aucun opérateur ne disait « du … au … ». L'ERP le contournait en écrivant la même date dans
deux champs du grand livre (`posting_date` et `transaction_date`, `erp/accounts/reads.py`). L'opérateur `["between", [de, à]]` le dit :
bornes comprises, sur tous les types ordonnés (nombres, décimaux, dates, heures, durées), dans la liste, `find`, `sum`, les agrégats, les
vues sauvegardées, les blocs et les lignes de table ; bornes à l'envers refusées. La barre de filtres du Desk le propose. L'ERP peut
abandonner le champ doublé quand il le voudra ; rien ne l'y oblige.

## 3. Le volume, mesuré

`python -m scripts.bench_treasury --rows 100000 [--url <base PostgreSQL jetable>]`, 100 000 documents de l'organisation et 10 000 d'une
autre, médiane de trois lectures sur un poste de développement (8 cœurs, PostgreSQL local sans `fsync`) :

| Lecture | PostgreSQL | SQLite |
|---|---|---|
| matrice mois × sens, 24 mois | 96 ms | 172 ms |
| totaux par sens, sur un mois | 26 ms | 70 ms |
| somme exacte de tout | 89 ms | 157 ms |
| somme exacte par compte (200) | 166 ms | 229 ms |
| somme exacte d'un mois | 25 ms | 68 ms |
| les documents d'un mois | 82 ms | 122 ms |
| une page de 50, triée par échéance | 37 ms | 80 ms |

**Décision : pas d'index sur les champs JSON** (rouverte et REMPLACÉE le 22 décembre 2026 : un DocType déclare ses index,
`process/index-declares.md`). Chaque lecture parcourt les documents du type : le coût croît avec leur nombre. À
100 000, il ne se voit pas. À rouvrir, avec ce script, quand un client approche le million, avec les tables dédiées (phase B).

## 4. Limites

- **L'agrégat additionne en SQL** : exact sous PostgreSQL, en double sous SQLite. Un montant qui fait foi se calcule avec `sum`.
- **La matrice** a un seul axe de temps et 5 000 cases au plus.
- **Les webhooks d'xflow** partent une fois, sans signature ni nouvel essai : une notification, pas une remise garantie. Une banque ou un
  mobile money demande une remise signée, inscrite et rejouée : le plugin `integrations` de l'ERP la fait, sur `doctype_channels`. Ne pas
  en écrire une seconde ici ; la remonter dans le moteur seulement si un autre produit en a besoin.
- **Une clé d'API** porte les droits de son propriétaire : lui créer un compte de service aux droits étroits.
