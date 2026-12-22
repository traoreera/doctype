# Une seule table pour les documents, et des index déclarés

Décision du 22 décembre 2026. Elle remplace « pas d'index sur les champs JSON » (`tresorerie.md` §3) et répond à la « table dédiée » de la
phase B (`palier40.md` §4.3) : **on garde la table unique `xdt_document`, et un DocType déclare ses lectures fréquentes.**

```yaml
name: GL Entry
indexes:
  - [company, posting_date]     # une période d'une société
  - [account, posting_date]     # un compte, sur une période
  - [voucher_no]                # les écritures d'une pièce
  - [party, posting_date]       # un tiers
```

## 1. Ce que la mesure a montré

Un grand livre de 150 000 écritures (39 champs chacune) au milieu de 100 000 autres documents, millisecondes par lecture, SQL seul.
A : la table telle qu'elle était. B : la même, avec des index d'expression. C : une table par type, mêmes index. D : C, avec des colonnes générées.

PostgreSQL 18 :

| Lecture | A | B | C | D |
|---|---|---|---|---|
| la première page de la liste | 27,7 | 0,21 | 0,16 | 0,16 |
| un compte, un mois | 37 | 0,09 | 0,13 | 0,16 |
| les écritures d'une pièce | 30 | 0,04 | 0,04 | 0,06 |
| le solde d'un tiers | 30 | 0,29 | 0,33 | 0,47 |
| ce document est-il encore cité ? | 26,7 | 0,03 | 0,04 | 0,06 |
| un mois entier de la société | 60 | 24 | 27 | 32 |
| un groupe de la barre latérale | 68,6 | 60 | 27 | 24 |
| le nombre total de la liste | 6,1 | 6,5 | 6,1 | 12,8 |
| écrire un document | 0,12 | 0,07 | 0,07 | 0,13 |
| taille | 360 Mo | 320 Mo | 192 Mo | 220 Mo |

SQLite :

| Lecture | A | B | C | D |
|---|---|---|---|---|
| un compte, un mois | 214 | 0,30 | 0,03 | 0,96 |
| les écritures d'une pièce | 2 502 | 0,08 | ~0 | 0,02 |
| le solde d'un tiers | 1 127 | 18,8 | 1,4 | 6,5 |
| ce document est-il encore cité ? | 2 639 | 0,04 | ~0 | 0,01 |
| un mois entier de la société | 484 | 541 | 57 | 938 |
| un groupe de la barre latérale | 433 | 98 | 181 | 1 955 |
| taille | 343 Mo | 360 Mo | 222 Mo | 222 Mo |

- **L'index fait tout le gain des lectures choisies.** Sous PostgreSQL, B, C et D se valent. Sous SQLite, la table séparée
  reste plus rapide de quelques millisecondes, et nettement plus sur un mois entier (57 ms contre 541).
- Une table par type garde deux avantages : 40 % de place en moins, et un parcours COMPLET du type (la barre latérale d'une liste)
  environ deux fois plus court. Ce n'est pas ce qui rend un écran lent.
- Elle coûterait en échange un aiguillage à chaque instruction. L'inventaire du code a compté une vingtaine d'endroits où un oubli donne une
  réponse FAUSSE sans erreur : restriction d'utilisateur ignorée, document cité supprimé, sauvegarde sans grand livre, écriture perdue pendant
  la bascule. Un index oublié, lui, rend une lecture lente, jamais fausse.

À travers le moteur (`DocumentService`), mêmes volumes, avant et après :

100 000 écritures parmi 60 000 autres documents et 12 500 paiements dont les LIGNES citent une facture (meilleur de trois, machine occupée) :

| Geste | SQLite avant | après | PostgreSQL avant | après |
|---|---|---|---|---|
| ouvrir la liste (page et total) | 7,5 ms | 7,4 ms | 68 ms | 8 ms |
| les écritures d'une pièce | 229 ms | 1,2 ms | 62 ms | 1,9 ms |
| un compte, un mois | 214 ms | 3,2 ms | 95 ms | 3,0 ms |
| le solde d'un tiers | 203 ms | 4,8 ms | 99 ms | 2,9 ms |
| un mois entier de la société | 351 ms | 155 ms | 1 151 ms | 117 ms |
| cette facture est-elle citée ? (annuler) | 298 ms | 19 ms | 206 ms | 2,1 ms |
| écrire une écriture | 10 ms | 5,6 ms | 53 ms | 6,2 ms |

## 2. Ce qu'on déclare

- Une liste ORDONNÉE de 1 à 4 champs par index, 6 index au plus. Un index sert les lectures qui FIXENT ses premiers champs et bornent le
  suivant : `[account, posting_date]` sert « ce compte » et « ce compte en mars », pas « mars » tout seul.
- Champs admis : `Link`, `DynamicLink`, `Select`, `Date`, `Datetime`, `Time`, `Color`, un `Text` avec `format` (sauf `url`), et les colonnes
  `docstatus`, `workflow_state`, `creation`, `modified`, `owner`.
- Refusés au CHARGEMENT, avec la raison : un texte libre (une longue valeur ferait échouer l'enregistrement sous PostgreSQL, 2 704 octets par
  entrée), un nombre ou un montant (leur lecture est une conversion : une vieille valeur illisible bloquerait l'écriture), un index déjà servi
  par un autre, un type enfant, unique ou virtuel. Une organisation ne déclare pas d'index : la table est commune à toutes.
- Chaque index se paie à chaque écriture du type. On n'en pose pas « au cas où ».
- Ni `!=`, ni `like`, ni le nombre total d'une liste n'en profitent.

## 3. Comment ils se posent

`store/indexes.py`. Le moteur accorde la base aux types chargés, en tâche de fond, une seconde après le dernier chargement : il pose ce qui
manque et retire ce qu'un type CHARGÉ ne déclare plus. Les index d'un type absent restent (son plugin est peut-être en panne). Une transaction
par index, un seul processus à la fois ; un refus de la base se journalise (`document index not updated`) et n'arrête rien.

- **Ce que la base refuse un moment se reprend** : un retrait, ou une pose arrêtée par un verrou, est retenté après 30 s, puis de moins en moins
  souvent (une heure au plus). Une création refusée pour une valeur trop longue, elle, attend le prochain chargement.
- **On n'attend pas un verrou** : tout ce qui arrive ferait la queue derrière. Une pose renonce après 2 s, un retrait après 0,3 s.
- **Un nom repris par une organisation** pour un type à elle libère les index laissés par un plugin parti ; une **reprise de sauvegarde** écarte
  ceux que d'anciennes valeurs dépassent, le gardien les repose ensuite s'il le peut.
- **Première mise à jour d'une grosse base** : pendant qu'un index se construit, les ENREGISTREMENTS attendent ; les lectures continuent.
  Sous SQLite, un enregistrement qui attend plus de 5 s ÉCHOUE (« database is locked ») : réglez `connect_args: {timeout: 60}` sur la base. Mesuré sur 172 500 documents, machine occupée : 6 s pour six index sous PostgreSQL, 13 s pour cinq sous SQLite. À faire hors
  des heures de saisie.
- Les moteurs antérieurs refusent un YAML qui porte `indexes:` (clé inconnue) : mettre le moteur à jour d'abord, les plugins ensuite.

Trois index servent tout le monde, sans déclaration :

- `ix_xdt_document_recent`, l'ordre exact de la liste du Desk. L'ancien ne le donnait pas : PostgreSQL triait tout le type pour 20 lignes.
- `ix_xdt_document_links` (PostgreSQL) : « qui cite ce document ? », jusque dans les lignes des tables. L'index GIN qui existait portait sur
  la même colonne, mais aucune requête ne pouvait le lire ; il se payait pourtant à chaque écriture.
- Sous SQLite, les citations par un champ passent par un index déclaré ; celles d'une LIGNE de table
  parcourent le type, mais ne décodent que les documents où le nom apparaît.

- **Rien ne se pose pendant le démarrage** : vu sur une vraie base, un index en cours de pose tenait SQLite pendant la migration d'un autre
  plugin, qui ne se chargeait pas. Le gardien attend `xcore.plugins.booted`, ou 30 s de calme quand le moteur seul se recharge.

**Les documents liés** (`Query._citations_by_type`). Un compte de l'ERP est cité par 356 champs. Une requête par champ relisait autant de fois
les documents, et sous SQLite décodait à chaque fois leur JSON : plusieurs secondes sur la vraie base de 15 000 documents. Désormais :
les types sans document se sautent (`_types_in_use`, un saut d'index par type), les champs d'un type se lisent ENSEMBLE, et SQLite écarte
d'abord les documents dont le texte ne contient pas le nom (`_mentions`, pour un nom que le JSON écrit tel quel). La suppression, l'annulation
et le renommage passent par la même recherche.

## 4. Pièges, tous couverts par un test

- **Une base ne reconnaît un index d'expression que si l'instruction écrit le chemin en toutes lettres.** SQLAlchemy le passait en paramètre :
  `field_node` et `is_doctype` l'écrivent en littéral, pour les seuls champs déclarés. `test_indexes.py` rejoue sous EXPLAIN les instructions
  que `Query` émet vraiment.
- **SQLite sans statistiques préfère la clé primaire**, donc tout le type, pour deux écritures lues par nom. Le nom termine chaque index, les
  statistiques se refont à chaque passage et toutes les heures, et une lecture complète (plus de 200 documents) lui cache l'ordre par un `+`.
- **`NULLS LAST` sur une colonne toujours remplie** empêche PostgreSQL de lire l'index dans l'ordre : la clause n'est émise que si la colonne
  peut être vide.

## 5. Limites connues

- **`doctype.rls: true`** : PostgreSQL n'applique pas ces index sous une politique de sécurité (l'opérateur JSON n'est pas « leakproof »). On n'en
  pose donc pas, sauf celui de la liste ; les réponses sont justes, au temps d'avant. Le filtre par organisation de `Query` protège déjà sans la RLS, qui est éteinte par défaut.
- Un champ ajouté par une organisation (`custom_…`) ou par une extension d'un autre plugin ne s'indexe pas.
- Le nombre total d'une liste, la barre latérale et la recherche par morceau de texte restent proportionnels au nombre de documents.

## 6. Quand rouvrir la question de la table dédiée

Si, index posés, une installation montre un temps qui vient du PARCOURS du type (et non d'une lecture choisie), ou si la taille de la table
devient le problème (sauvegarde, `VACUUM`). La première piste serait alors le partitionnement natif de PostgreSQL par `doctype`, qui garde un
seul nom de table et donc aucun aiguillage dans le moteur.
