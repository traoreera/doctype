# Le Desk web installable (PWA)

Le Desk du navigateur peut s'installer comme une application (fenêtre propre, icône, lancement depuis le bureau) sans rien
de plus que le serveur qui le sert déjà. Ce n'est pas l'application de bureau : celle-ci reste la version Tauri
(`docs/desktop.md`). La PWA réutilise le même build et le même `config.json` ; elle ne décide rien de l'organisation.

## Ce qui est livré

| Fichier (dans le build) | Rôle |
|---|---|
| `manifest.webmanifest` | nom, icônes 192 et 512 px, `display: standalone`, couleur de thème ; adresses relatives au Desk |
| `sw.js` | service worker : met en cache les fichiers statiques du build, rien d'autre |
| `icons/icon-192.png`, `icons/icon-512.png` | icônes (celles de l'application de bureau) |

`index.html` pointe vers le manifeste et l'icône ; `src/main.ts` enregistre `sw.js` dans le déploiement (jamais en
développement), et seulement quand le Desk vit dans un dossier : à la racine d'un site, le service worker en contrôlerait tout
le site, donc il n'est pas enregistré.

**Serveur.** `api/desk.py` sert le manifeste en `application/manifest+json` et le service worker en `text/javascript`, les deux
sans cache (le navigateur contrôle le sw à chaque visite). La CSP ajoute `manifest-src 'self'` et `worker-src 'self'` : sans
`worker-src`, `script-src` aurait autorisé un worker depuis l'origine de l'API. Un Desk monté à la racine (`mount_desk`) sert
aussi `/manifest.webmanifest` et `/sw.js`.

## Ce que le service worker met en cache, et ce qu'il ne touche jamais

- Mis en cache : `assets/` (noms d'après leur contenu, cache d'abord) ; `shared/` (vue.js, sdk.js, noms fixes : réseau d'abord,
  cache hors ligne) ; l'index du Desk (réseau d'abord). À l'installation, l'index et les fichiers qu'il cite partent dans le cache,
  pour que la première visite suffise à rouvrir le Desk hors ligne.
- Jamais interceptés : les requêtes non GET, les autres origines, `config.json`, l'API, `ext/` (extensions), les fichiers et tout
  ce qui porte un jeton. Le sw ne lit ni n'écrit de données de l'organisation.
- Le cache est nommé `desk-static-vN` ; une nouvelle version supprime les anciens caches à l'activation.

**Hors ligne**, le Desk s'ouvre (la coquille) mais ne peut ni se connecter ni lire de données : `config.json` et l'API ne sont
jamais mis en cache, par règle.

## Vérifié

- `tests/unit/test_desk.py::TestInstallable` : la CSP nomme `manifest-src` et `worker-src` ; le manifeste et le sw sont servis
  avec leur type et sans cache ; un Desk monté à la racine les sert ; mutation (retirer `worker-src`) : le test tombe.
- Chromium (scénario manuel, non committé) : le sw s'active, l'index et les fichiers du build sont en cache, aucune entrée
  `config.json`, `ext/` ou `api` n'y figure, Chromium ne signale aucune erreur d'installabilité
  (`Page.getInstallabilityErrors`), et la coquille répond hors ligne (statut 200, titre « Desk »).

## Non vérifié, et limites

- L'installation effective (bouton « Installer » du navigateur, fenêtre autonome sur un vrai poste) n'a pas été jouée : seule
  l'absence d'erreurs d'installabilité l'a été.
- Hors ligne, la page ne charge que ce qui a été mis en cache ; les modules dynamiques jamais ouverts ne le sont pas.
- Pas de file d'attente d'écritures hors ligne : une écriture faite sans réseau échoue comme au navigateur.
- Le sw n'est pas enregistré à la racine d'un site (voir plus haut) : un Desk monté là est installable, mais sans cache hors ligne.
