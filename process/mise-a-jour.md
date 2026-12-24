# Mettre à jour une instance, la sauvegarder, y revenir

Décision du 22 décembre 2026. Jusque-là, une mise à jour demandait de comparer des manifestes et d'y ajouter des lignes à la main ; `install`
disait ce qui manquait, sans le faire. Et aucune commande ne sauvegardait l'instance avant.

```bash
pip install -U xcore-doctype        # le paquet
xcore-doctype upgrade ./app         # serveur arrêté : sauvegarde, met à jour, complète, vérifie
xcore-doctype rollback sauvegardes/2026-12-22-220204 --yes     # si quelque chose ne va pas
xcore-doctype backup ./app          # la sauvegarde seule, serveur en marche ou non
```

## 1. La sauvegarde d'instance

Un dossier `sauvegardes/<date>/` à côté d'`integration.yaml` (`--to` pour un autre) :

| Dossier | Contenu |
|---|---|
| `bases/` | chaque base SQLite (API de copie : cohérente même si le serveur écrit) ou PostgreSQL (`pg_dump`), vérifiée après copie |
| `plugins/` | le dossier des plugins entier, dépôts Git compris |
| `instance/` | `integration.yaml`, `.env`, `main.py`, `conf/`, `pyproject.toml`, `poetry.lock` |
| `fichiers/` | les fichiers déposés, quand le stockage est local ; un stockage distant (s3…) n'y est pas, et la commande le dit |
| `instance.json` | la date, la version, l'empreinte de chaque base |

Elle contient ce que l'archive d'une ORGANISATION (`sauvegarde.md`) n'a pas : les comptes, les rôles, les automatisations, les licences, les clés
de signature. C'est elle qui sert après un sinistre. Elle contient donc des SECRETS : lisible du seul propriétaire, ignorée de Git. Gardez-en
une copie sur une autre machine : un disque perdu emporte aussi le dossier `sauvegardes/`. Rien ne supprime les anciennes.

## 1 bis. Chaque nuit, toute seule

`doctype.nightly_backup: { at: "02:30", keep: 7 }`, que `install` et `upgrade` ajoutent (`false` l'arrête ; le paquet lancé tel quel depuis ce
dépôt n'en fait pas). Le serveur fait lui-même la sauvegarde ci-dessus, en marche :

- **À l'heure de l'installation** (`timezone`), et rattrapée deux minutes après le démarrage si la machine était éteinte : une seule, même après
  plusieurs jours. Un seul processus la fait par machine.
- **Les `keep` dernières nuits restent.** Celles faites à la main ou par une mise à jour ne s'effacent jamais.
- **Sept nuits prennent la place d'une** pour les fichiers : un fichier inchangé est le MÊME sur le disque d'une sauvegarde à l'autre (lien
  physique). Les bases, elles, se copient en entier chaque fois.
- **`copy_to`** la recopie dans un dossier qui EXISTE déjà : un autre disque, un partage réseau monté. S'il manque, on le dit et on n'écrit
  surtout pas à côté. Sans lui, l'écran prévient que tout est sur le même disque.
- **Un échec se voit** : l'écran « Sauvegardes » montre à l'administrateur de la plateforme la dernière réussie, la prochaine et la raison d'un échec.
  Cinq essais au plus par jour, à une heure d'écart. Un disque presque plein est refusé AVANT de le remplir.
- **Et il s'écrit** : `alert_email: ops@exemple.fr` (ou une liste d'au plus cinq adresses) envoie UN e-mail par nuit dans deux cas : la nuit
  est abandonnée après ses cinq essais (pas au premier échec, qui se rattrape souvent seul une heure plus tard), ou la sauvegarde est faite
  mais pas recopiée dans `copy_to`. L'e-mail dit l'erreur, l'installation, le dossier et la dernière sauvegarde réussie, dans la langue de
  l'installation (`doctype.language`). Il part par l'extension `ext.email` de l'hôte, que `notifications.email: false` ne coupe pas :
  prévenir l'opérateur n'est pas une règle d'organisation. L'écran dit à qui l'on écrit, et surtout pourquoi l'e-mail ne partirait PAS
  (pas d'extension, pas de serveur SMTP) : à lire un mardi, pas la nuit de la panne. Un disque plein n'écrit pas non plus l'état de
  l'échec : le processus s'en souvient, sinon il réessaierait sans fin et ne préviendrait jamais.
- **Et la suite s'écrit aussi** : la première nuit où tout est rentré dans l'ordre après une de ces deux alertes, UN e-mail « Sauvegarde de
  nuit rétablie » part aux mêmes adresses (la sauvegarde faite, et la nuit de la dernière alerte) — sans lui, qui a reçu « échouée » ne sait
  jamais si l'alerte vaut encore, sauf à ouvrir l'écran chaque matin. Quatre limites voulues : il ne part qu'à qui l'alerte est réellement
  partie (seule, la bonne nouvelle inquiète) ; une sauvegarde refaite mais toujours pas recopiée s'écrit « non recopiée », pas « rétablie » ;
  une recopie retirée du réglage n'est pas annoncée rétablie ; et l'alerte d'un disque plein, que l'état n'a pas pu retenir, n'est suivie
  de sa bonne nouvelle que si le MÊME processus fait la bonne nuit (un autre ne sait rien de l'alerte, et le premier n'en reparle pas
  des jours plus tard).

Ce qui manque encore : l'envoi direct vers un stockage distant (s3).

## 2. La mise à jour

1. **Sauvegarder.** Si cela échoue (disque plein, `pg_dump` absent), rien n'est changé. `--no-backup` s'en passe.
2. **Reposer** le moteur, `system` et les plugins de la plateforme (`install`).
3. **Compléter** les fichiers que l'opérateur a gardés (`features/instance/manifests.py`) :
   - la version et la borne d'xcore, qui appartiennent au paquet ;
   - une clé, un droit ou une permission que le paquet a gagnés depuis ; `default_roles` sur un droit qui ne l'avait pas ;
   - les plugins de la plateforme dans les `allowed_callers` d'`auth` ;
   - dans `integration.yaml` : le claim et les chemins publics de la tenancy, l'attente de SQLite, et le bus du temps réel (`ext.pubsub`) :
     par le Redis déjà configuré, sinon en mémoire, ce qui suppose un seul processus serveur (`doctor` prévient à plusieurs).
4. **Vérifier** (`doctor`). Un point en erreur rend le code 1.

Règles :
- **On ajoute, on ne remplace pas.** Une valeur que l'opérateur a écrite reste, même différente de celle du paquet. Le bloc `doctype:`
  ne reçoit qu'un réglage, proposé une fois : `nightly_backup`.
- **Les commentaires et la mise en forme restent.** PyYAML dit où finit chaque valeur : on insère du texte à cet endroit, puis on RELIT ; si le
  résultat n'est pas exactement celui voulu, le fichier reste et la commande dit la ligne à ajouter.
- **Un ajout ne se fait qu'une fois** (`app/.xcore-doctype.json`) : une ligne retirée exprès après coup reste retirée.

## 3. Revenir en arrière

Serveur ARRÊTÉ (la commande ne peut pas le vérifier, d'où `--yes`). L'état actuel est sauvegardé d'abord : un retour se défait aussi. Une base
actuelle illisible n'empêche pas de revenir, elle est mise de côté (`.avant-retour`). Une sauvegarde abîmée est refusée avant tout changement. Les
fichiers déposés depuis ne sont pas effacés. Le paquet Python, lui, se réinstalle à la main dans l'ancienne version.

**PostgreSQL** : la commande ne remplace pas une base de serveur ; elle donne la ligne `pg_restore` à lancer.

## 4. Vérifié sur une vraie installation

Une copie de l'ERP d'un client (moteur 0.7.0, 15 219 documents) : mise à jour en 1 s, neuf lignes ajoutées, aucun avertissement restant, 30 modules
chargés ; puis retour, base identique instruction par instruction, et l'ancien moteur redémarre dessus. L'essai a montré un défaut qu'aucun test
n'avait : le `.git` d'un plugin disparaissait au retour.

**Avec le paquet PUBLIÉ (24 déc. 2026, 0.6.2 → 0.8.0 de PyPI).** Même installation, plus grosse (24 686 documents, 29 080 lignes d'historique,
SQLite, 29 modules) : `upgrade` en un passage, 26 lignes, code 0 ; `doctor` sans avertissement. Les documents sont les mêmes **ligne à ligne**
(aucun disparu, apparu ni modifié, historique compris) et 364 lectures par l'API — listes, fiches, documents liés, recherches, agrégats, cinq états
comptables — rendent la même chose avant et après (dix types en plus, ceux que la version apporte). L'essai a montré un défaut qu'aucun test
n'avait : **au premier démarrage, xflow ne se chargeait pas** (« database is locked »). Sa migration ouvre sa propre connexion, qui n'attendait le
verrou SQLite que 5 s, pendant que xauth réconciliait les droits de trente modules ; au démarrage suivant elle passait. Corrigé : cette connexion
attend comme l'hôte (60 s) et réessaie une base occupée (`vendor/adaptations/xflow/src/main.py`, `tests/unit/xflow/test_xflow_migration_verrou.py`
avec un vrai verrou tenu 6 s) ; rejoué sur une copie neuve, la migration attend 6 s puis passe, 30 modules chargés. **Sur une instance en 0.8.0 où
« Automatisations » manque après la mise à jour : redémarrer le serveur une fois.** PostgreSQL n'est pas concerné.
