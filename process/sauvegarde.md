# Sauvegarde et restauration par organisation (10 décembre 2026)

Décision : la sauvegarde est une **feature du moteur**, pas un script d'exploitation. Chaque
organisation programme ses exports, déclenche des backups à la demande, et importe une archive
chiffrée avec sa propre clé secrète. Le stockage des archives réutilise le `BlobStore` existant
(`ext.storage` si présent — S3, Supabase — sinon `LocalBlobStore`) : une archive n'est que des
bytes, le « stockage distant » est déjà couvert.

## 1. Ce qui est sauvegardé

Un export par organisation contient :

| Donnée | Table(s) | Forme dans l'archive |
|---|---|---|
| Documents (tous DocTypes du tenant) | `xdt_document` | `documents/<Doctype>.jsonl` (une ligne = une ligne brute) |
| Corbeille, historique, partage, tags… | `xdt_trash`, `xdt_history`, `xdt_share`, `xdt_tag*`… | `system/<table>.jsonl` |
| Fichiers (métadonnées) | `xdt_file` | `system/xdt_file.jsonl` |
| Jobs, planifications | `xdt_job`, `xdt_job_schedule` | `system/*.jsonl` |
| Overrides de présentation, modèles d'impression | `xdt_layout_override`, tables print | `system/*.jsonl` |
| Clés API | `xdt_api_key` | `system/xdt_api_key.jsonl` — **empreintes seules**, jamais de secret |
| (jamais) lignes `Backup`, `Backup Policy` et leurs tâches | | exclues : elles désigneraient des archives qui ne sont pas embarquées |
| Blobs référencés | filesystem / `ext.storage` | `blobs/<namespace>/<stored_name>` |

Le `manifest.json` en tête d'archive porte : `format: "xdtbk/2"` (`/1`, sans les clés d'API, se lit encore), date, tenant, version du
moteur, liste des tables et nombre de lignes — de quoi valider avant toute restauration.

## 2. Format `.xdtbk`

```
<xdtbk>  := magic("XDTBK1") ‖ nonce(12 o) ‖ AES-256-GCM(zip)
<zip>    := manifest.json + documents/*.jsonl + system/*.jsonl + blobs/**
```

- **KDF** : `scrypt` (ou `argon2id` si disponible) sur la phrase secrète de l'utilisateur —
  coût mémoire+CPU élevé **volontairement** : un backup est rare, la sécurité prime. Le tag
  GCM authentifie : une mauvaise clé ou une archive altérée échoue proprement au déchiffrement,
  jamais à mi-parcours.
- La clé n'est **jamais dans l'archive** ni dérivée d'un secret d'instance : elle vient de la
  phrase saisie par l'utilisateur, la même sert à l'export et à l'import.

## 3. La phrase secrète : deux couches

| Couche | Rôle | Mécanisme |
|---|---|---|
| **Phrase utilisateur** → clé AES de l'archive | Chiffre le `.xdtbk` | `crypto.py`, local à `features/backups/` |
| **Stockage de la phrase** (pour les runs planifiés) | Scellée au repos, par tenant | service `keys` du noyau xcore (`data_key(tenant, "doctype.backup-secret")`), tag `v<n>:` |

⚠️ **Le service `keys` n'est pas encore dans la dépendance épinglée** : doctype requiert
`xcoreruntime >=2.9.1,<3.0` et `xcore.services.keys` n'existe que dans les sources xcore
(≥ 2.11, #312). En attendant une release, `features/backups/secrets.py` passe par une interface
de scellé : `keys` si `get_service("keys")` répond, sinon le `Sealer` Fernet de
`security/sealing.py` (clé `doctype.secret_key` du manifeste). Le format `v<n>:` reste compatible
avec `keys.split()` le jour où le service arrive — aucune migration de données.

Limite honnête : sceller la phrase sous une clé d'instance protège l'archive au repos et en
transit ; quelqu'un qui compromet base **et** clé d'instance peut déchiffrer. C'est le compromis
standard pour rendre les backups planifiés automatisables — documenté, pas caché.

## 4. Le DocType `Backup` (system_plugin_dir)

Deux documents, dans le plugin `system` (comme `System Settings`) :

- **`Backup Policy`** — la planification : `{name, enabled, every|daily_at, keep_last,
  destination}` + le secret scellé (`secret_sealed`, champ `Password`-like interne). Chaque
  policy active enregistre une tâche récurrente dans `features/jobs` (`@recurring`,
  `xdt_job_schedule` — déjà par organisation).
- **`Backup`** — un point de sauvegarde : `{policy, created, size_bytes, status, blob_id,
  error}` — l'écran liste les backups, télécharge, relance, purge.

Grants : `system:backup:read|write` (conventionnels). L'export/import manuel passe par les
mêmes actions que les policies — chaque organisation gère les siens.

## 5. Le service `features/backups/`

```
features/backups/
├── __init__.py      # façade BackupService
├── archive.py       # snapshot : xdt_document + tables système → JSONL, blobs référencés
├── crypto.py        # KDF + AES-GCM : seal/open du .xdtbk
├── secrets.py       # scellé de la phrase (keys service → repli Sealer)
├── service.py       # run(tenant), liste, download, restore, rétention keep_last
└── restore.py       # import : déchiffre → valide manifest → réinsère
```

`BackupService.run(ctx, policy)` : snapshot → zip → chiffré →
`blob_store.save(content, name, namespace="backups/<tenant>")` → ligne `Backup`.
Le download réutilise la signature d'URL des fichiers (`get_signed_url` côté `ext.storage`,
ou route authentifiée qui streame).

### 5.1 Le calcul quitte la boucle d'événements

Mesuré sur une organisation modeste — 20 000 documents, 157 Mo de pièces jointes — le zip prend **4,4 s** et le
scellé **0,4 s**, avec ~500 Mo vivants ensemble (JSONL + blobs + zip + scellé). Laissés dans la boucle, ils
faisaient attendre toutes les requêtes des autres utilisateurs pendant près de cinq secondes. `_zip`,
`_read_archive`, `seal` et `open` passent donc par `features/backups/offload.py`, qui s'appuie sur
`core/offloop.py` — le mécanisme extrait de `pdf.off_loop` (sémaphore **par boucle**, place rendue quand le **fil**
a fini et non à l'annulation), désormais en un seul endroit pour les deux usages.

Le plafond des archives vaut **1** et il est SÉPARÉ de celui des impressions : la raison est la mémoire, pas le
processeur, et une archive de plusieurs secondes ne doit pas occuper une place de rendu.

### 5.2 `run` est une TÂCHE DE FOND

`POST /backups/run` (et `doc.backup.run`) **déposent** la tâche `system.backup_now` et rendent son état (202) :
une organisation chargée dépassait `resources.timeout_seconds: 30`. Les droits sont jugés au dépôt, avec le
contexte de l'appelant ; `max_attempts=1`, car un essai raté laisse déjà sa ligne `Backup` en « Échec » et
réessayer produirait une seconde archive. Tant qu'une sauvegarde de la même politique est active, `key` rend
celle-là au lieu d'en lancer une deuxième.

**La phrase ne va jamais dans le payload.** Un payload est écrit dans `xdt_job`, donc en base, et §3 promet le
contraire d'une phrase apportée par une requête. Elle reste en mémoire du processus sous un jeton opaque que le
payload transporte à sa place. Conséquence assumée : un redémarrage entre le dépôt et l'exécution perd la phrase,
et la tâche le DIT (`backup_secret_lost`) au lieu de sceller avec autre chose. La phrase d'une politique, déjà
scellée au repos, survit à tout.

## 6. Restauration — insertion directe

`restore.py` réinsère les lignes **telles quelles** dans `xdt_document` et les tables système
puis matérialise les blobs. Une organisation « vierge » n'est
jamais tout à fait nue (son administrateur a choisi sa langue, une tâche de nuit a pris sa période) : pour les habillages et les vues
l'archive l'emporte, un compteur garde le plus grand numéro, ailleurs la ligne déjà là reste ; les documents, eux, s'insèrent sans conciliation. Pas de passage par
`DocumentService` :

- la restauration fidèle prime — hooks, validations et calculs de l'époque ne sont pas rejoués ;
- un document legacy qui ne valide plus ne doit pas bloquer une reprise après sinistre ;
- les blobs sont écrits avant les lignes `xdt_file` pour qu'aucune ligne ne pointe dans le vide.

Mode « import dans un tenant existant » (merge) : **phase 2**, avec stratégie de conflit à
décider (`skip` / `overwrite` / `rename`) — hors du premier jet.

### 6.1 Une archive d'une AUTRE organisation se demande

`restore_table` réécrit `tenant_id` avec celui de l'appelant : une archive d'ACME restaurée depuis GLOBEX y
peuplait donc l'organisation **en silence** avec les documents d'ACME. Le manifeste porte son `tenant` ; il est
maintenant comparé, et une archive étrangère est refusée (`ForeignArchive` → 422 `backup_foreign_tenant`) à moins
d'un `allow_foreign` explicite — reprendre une autre organisation reste possible (cloner, migrer), mais se
demande. Ni ses clés d'API (elles ouvriraient l'autre organisation) ni ses tâches encore à faire (elles partiraient deux fois) ne sont reprises : la
réponse les compte dans `left_out` et le Desk le dit. Le refus NOMME l'organisation d'origine : qui tient l'archive et sa phrase lit déjà son manifeste, donc
rien n'est divulgué. Une reprise étrangère acceptée est journalisée. Le Desk n'envoie `allow_foreign` qu'APRÈS un
refus du serveur, en montrant sa raison.

## 7. Décisions techniques tranchées

1. **KDF lent, pas rapide** : `scrypt`/`argon2id`. Un backup est rare ; le coût se paie une
   fois par archive. Une KDF rapide pour « éviter les erreurs » n'a pas de sens : la dérivation
   est déterministe, une clé fausse échoue au tag GCM, proprement.
2. **Restauration par insertion directe** : fidèle et rapide ; le chemin `DocumentService`
   reste une option d'« import intelligent » plus tard, pas la voie de reprise.
3. **`Backup`/`Backup Policy` dans `system_plugin_dir`** : le plugin `system` porte déjà les
   réglages globaux — la sauvegarde est un réglage d'organisation, même famille.
4. **L'archive scellée se range en morceaux de 8 Mo, chacun dans un vrai `.zip`** (`namespace="backups/<tenant>"`, champ `parts` de `Backup`).
   Le stockage est celui de l'hôte, avec ses règles : l'extension livrée refuse par défaut `.xdtbk` et tout fichier de plus de 10 Mo. Vu sur
   une vraie installation le 22 décembre 2026 : AUCUNE sauvegarde n'aboutissait. Rien à régler désormais. À la main : ouvrir les `.zip` dans
   l'ordre et mettre leurs contenus bout à bout redonne le `.xdtbk`.

## 7 bis. Ce que cette archive ne contient PAS

Elle porte ce que le MOTEUR tient pour une organisation. Les comptes, mots de passe et rôles (xauth), les automatisations déployées (xflow) et
les licences (xlicense) vivent dans leurs propres tables. Et les documents citent leurs auteurs par l'identifiant de leur compte : reprise dans
une installation neuve, dont les comptes sont nouveaux, l'archive rend toutes les données mais plus les « mes documents ». Pour un sinistre, la
bonne sauvegarde est celle de l'INSTANCE (`xcore-doctype backup`, `process/mise-a-jour.md`) ; celle-ci sert à cloner, migrer, revenir en arrière.

## 8. Phasage

| Phase | Contenu | Critère de sortie |
|---|---|---|
| **P1 — export** | `archive.py`, `crypto.py`, `secrets.py`, `BackupService.run`, action `backup.run`, écran liste+téléchargement | un `.xdtbk` produit par policy planifiée, déchiffrable hors ligne avec la phrase |
| **P2 — import** | `restore.py`, upload `.xdtbk`, insertion directe, manifest validé | round-trip : export → restore sur base vierge = état identique (test d'intégration) |
| **P3 — policies & rétention** | `Backup Policy` + scheduling `features/jobs` + `keep_last` + purge | une policy `daily_at` produit un backup par jour, les anciens sont purgés |
| **P4 — polish Desk** | écran Sauvegardes (workspace `system`), statuts, erreurs lisibles, i18n | parcours complet dans le Desk |

Le format `xdtbk/1` est versionné : toute évolution du contenu est incrémentée, le manifest
refuse une version inconnue plutôt que de restaurer à moitié.
