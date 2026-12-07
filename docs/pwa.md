# Le Desk web installable (PWA)

Le Desk du navigateur peut s'installer comme une application (fenêtre propre, icône, lancement depuis le bureau) sans rien
de plus que le serveur qui le sert déjà. Ce n'est pas l'application de bureau : celle-ci reste la version Tauri
(`docs/desktop.md`). La PWA réutilise le même build et le même `config.json` ; elle ne décide rien de l'organisation.

## Configuration : le YAML du plugin

Tout ce qui fait l'identité du Desk installé se règle dans le bloc `doctype.desk.pwa` du manifeste (ou `pwa` dans
`mount_desk`). Rien n'est à éditer dans le build : le serveur fabrique le manifeste, sert les icônes et réécrit le titre, la
couleur de thème et l'icône de la page.

```yaml
doctype:
  desk:
    pwa:
      name: Mon ERP
      short_name: ERP              # le nom sous l'icône, sur l'écran d'accueil (30 caractères au plus)
      description: Gestion de l'organisation
      lang: fr                      # fr, en, fr-FR…
      display: standalone           # standalone | fullscreen | minimal-ui | browser
      theme_color: "#1f3a5f"        # couleur de la barre du navigateur, #rrggbb
      background_color: "#ffffff"   # fond de l'écran de lancement, #rrggbb
      icons:
        - {src: branding/icon-192.png, sizes: 192x192}
        - {src: branding/icon-512.png, sizes: 512x512, purpose: maskable}
```

- **Textes et couleurs** : sans bloc, les défauts sont « Desk », `fr`, `standalone`, `#1f3a5f` sur `#ffffff`.
- **Icônes** : 1 à 10, au format png, jpg, webp, svg ou ico. `src` est relatif au répertoire de lancement (comme `dist_dir`).
  Une icône d'au moins `192x192` est exigée dès qu'une icône est déclarée, sinon le navigateur n'offre pas l'installation. Sans
  bloc, ce sont les icônes du build. `purpose` vaut `any` (défaut) ou `maskable`.
- **Erreurs** : une clé inconnue, une couleur mal formée, un fichier introuvable ou un format refusé arrêtent le démarrage avec
  leur cause (`ConfigurationError`). Rien n'est ignoré en silence.
- **Où ça va** : `manifest.webmanifest` (généré) ; `pwa/icon/0`, `pwa/icon/1`… (les fichiers d'icône, relatifs au manifeste) ;
  le titre, `theme-color` et l'icône de `index.html`. Ces adresses restent justes sous n'importe quel préfixe.

`mount_desk(app, Config(pwa={...}))` accepte le même bloc.

## Ce qui est livré

| Fichier | Rôle |
|---|---|
| `src/xcore_doctype/pwa.py` | lit et valide le bloc `pwa`, fabrique le manifeste, réécrit la tête de la page |
| `ui/public/sw.js` (dans le build) | service worker : met en cache les fichiers statiques du build, rien d'autre |
| `ui/public/icons/icon-192.png`, `icon-512.png` | icônes par défaut du build (celles de l'application de bureau) |

`src/main.ts` enregistre `sw.js` dans le déploiement (jamais en développement), et seulement quand le Desk vit dans un dossier :
à la racine d'un site, le service worker en contrôlerait tout le site, donc il n'est pas enregistré.

**Serveur.** `api/desk.py` sert le manifeste en `application/manifest+json`, les icônes et le service worker en `text/javascript`,
sans cache (le navigateur contrôle le sw à chaque visite). La CSP ajoute `manifest-src 'self'` et `worker-src 'self'` : sans
`worker-src`, `script-src` aurait autorisé un worker depuis l'origine de l'API. Un Desk monté à la racine (`mount_desk`) sert
aussi `/manifest.webmanifest`, `/pwa/icon/…` et `/sw.js`.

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

- `tests/unit/test_desk.py::TestInstallable` : le manifeste reprend le YAML (noms, couleurs, langue, affichage, icônes) ; chaque icône
  est servie ; la page reçoit titre, couleur et icône du YAML, et son import map reste autorisé par la CSP ; les défauts prennent les
  icônes du build ; un bloc faux (clé inconnue, couleur, format, icône absente ou < 192 px…) arrête le démarrage ; la CSP nomme
  `manifest-src` et `worker-src`. Mutations attrapées : `worker-src` retiré, couleur de thème figée.
- Chromium (scénario manuel, non committé) : le sw s'active, l'index et les fichiers du build sont en cache, aucune entrée
  `config.json`, `ext/` ou `api` n'y figure, Chromium ne signale aucune erreur d'installabilité
  (`Page.getInstallabilityErrors`), et la coquille répond hors ligne (statut 200, titre « Desk »).

## Non vérifié, et limites

- Le navigateur ne voit pas l'installation : seule l'absence d'erreurs d'installabilité, mesurée par Chromium, est établie.
- L'installation effective (bouton « Installer » du navigateur, fenêtre autonome sur un vrai poste) n'a pas été jouée : seule
  l'absence d'erreurs d'installabilité l'a été.
- Hors ligne, la page ne charge que ce qui a été mis en cache ; les modules dynamiques jamais ouverts ne le sont pas.
- Pas de file d'attente d'écritures hors ligne : une écriture faite sans réseau échoue comme au navigateur.
- Le sw n'est pas enregistré à la racine d'un site (voir plus haut) : un Desk monté là est installable, mais sans cache hors ligne.
