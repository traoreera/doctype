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

## 2. La mise à jour

1. **Sauvegarder.** Si cela échoue (disque plein, `pg_dump` absent), rien n'est changé. `--no-backup` s'en passe.
2. **Reposer** le moteur, `system` et les plugins de la plateforme (`install`).
3. **Compléter** les fichiers que l'opérateur a gardés (`features/instance/manifests.py`) :
   - la version et la borne d'xcore, qui appartiennent au paquet ;
   - une clé, un droit ou une permission que le paquet a gagnés depuis ; `default_roles` sur un droit qui ne l'avait pas ;
   - les plugins de la plateforme dans les `allowed_callers` d'`auth` ;
   - dans `integration.yaml` : le claim et les chemins publics de la tenancy, l'attente de SQLite.
4. **Vérifier** (`doctor`). Un point en erreur rend le code 1.

Règles :
- **On ajoute, on ne remplace pas.** Une valeur que l'opérateur a écrite reste, même différente de celle du paquet. Le bloc `doctype:` n'est jamais touché.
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
