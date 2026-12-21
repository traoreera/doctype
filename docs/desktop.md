# Le Desk en application de bureau (Tauri)

Le Desk est la même application qu'au navigateur : même code (`ui/src`), mêmes écrans, même serveur. Ce qui change est ce qui
l'héberge. Dans un navigateur, la page parle au serveur par `fetch` et garde sa session dans l'onglet. Dans l'application de
bureau, la page vit dans une WebView (Tauri 2) et demande trois choses à un petit processus Rust : le réseau, la session, et les
gestes qu'une WebView ne doit pas faire elle-même (ouvrir un lien, enregistrer un fichier).

Ce guide dit comment la construire, ce qui a été décidé, et — séparément — **ce qui a réellement été vérifié, et où**.

## 1. Vue d'ensemble

```
ui/src/main.ts ──────────► createDesk(FetchTransport, config.json, browserHost())      le Desk web, inchangé
ui/src/desktop/main.ts ──► createDesk(NativeTransport, config du serveur, desktopHost())   l'application de bureau

            page (WebView, tauri://localhost)                 processus Rust (ui/src-tauri)
  NativeTransport ── api_request / reqwest ──────────────────► JSON + multipart, jeton lu dans le coffre
  NativeTransport.stream ── @tauri-apps/plugin-http ─────────► flux SSE, origine bornée par les capacités
  Vault / desktopHost ── commandes de l'application ────────► coffre de session, ouvrir, enregistrer, fenêtre
  liens profonds ◄── @tauri-apps/plugin-deep-link ──────────  erp://oauth-callback?…
```

Deux contrats portent tout le portage, et le reste du Desk n'en sait rien :

- **`Transport`** (`ui/src/lib/transport.ts`) : la seule chose qui touche le réseau. `FetchTransport` au navigateur,
  `NativeTransport` (`ui/src/desktop/transport.ts`) en bureau.
- **`DeskHost`** (`ui/src/lib/host.ts`) : où vivent les jetons, comment les fenêtres se parlent, comment on sort vers une page
  externe, comment on enregistre un fichier. `browserHost()` est le comportement de toujours ; `desktopHost()`
  (`ui/src/desktop/host.ts`) celui du bureau.

`@tauri-apps/*` n'est importé que par `ui/src/desktop/tauri.ts`. Le build web n'en contient rien
(`ui/tests/desktop-isolation.spec.ts` le tient).

## 2. Prérequis

| | |
|---|---|
| Node et pnpm | ceux du Desk (`make install`) |
| Rust | ≥ 1.77.2 (`rustup`), `cargo` dans le `PATH` |
| Linux | `libwebkit2gtk-4.1-dev libgtk-3-dev libayatana-appindicator3-dev librsvg2-dev libssl-dev build-essential pkg-config` (Debian/Ubuntu) ; pour le test de fumée : `webkit2gtk-driver`, et sans écran `xvfb dbus-x11` |
| macOS | Xcode Command Line Tools |
| Windows | Microsoft C++ Build Tools, WebView2 (présent sur Windows 10/11 à jour) |

La liste Linux est celle qui a servi à la vérification (§ 9). Pour les autres systèmes, la référence est la page
« Prerequisites » de Tauri 2.

## 3. Régler le serveur

L'application n'a qu'**un** réglage : l'adresse du Desk que le serveur sert.

```bash
cd ui
pnpm desktop:configure https://erp.exemple.fr/app/xcore-doctype/desk/     # [--extensions] [--no-realtime]
pnpm desktop:configure                                                    # affiche le réglage et vérifie sa cohérence
```

Cette commande écrit les deux fichiers qui doivent nommer le serveur :

- `ui/src-tauri/desk.json` — ce que la page lit au démarrage :
  `{ "server": "…/desk/", "extensions": false, "realtime": true, "autostart": true, "login": "https://sso.exemple.fr/app/auth/login" }`.
  Vocabulaire fermé : une clé inconnue est refusée. `autostart` est facultatif : absent, l'application ne touche pas à
  l'inscription au démarrage ; `true` l'inscrit, `false` la retire. **`login`** nomme le service de connexion quand xauth
  ne vit pas sur le serveur du Desk (`…/login` → le processus en déduit `…/refresh` et l'origine autorisée des appels
  d'authentification) — sans elle, le renouvellement de session est impossible et la session expire. `pnpm desktop:configure`
  l'écrit avec `--login=<url>` (conservée telle quelle aux réglages suivants).
- `ui/src-tauri/capabilities/server.json` — l'origine autorisée au plugin HTTP (`http:default`), utilisé notamment pour les flux SSE.
  Les appels ordinaires et les téléversements passent par `api_request`; Rust vérifie leur origine dans la même liste de serveurs
  configurés avant d'ajouter le jeton du coffre.

**Tout le reste est lu chez le serveur**, dans le même `config.json` que le Desk web (`…/desk/config.json`) : racine de l'API,
adresse de connexion, extensions autorisées, temps réel, automatisations, mode développeur. L'hôte ne redéclare rien, il ne peut
que **retirer** (`extensions`, `realtime` à `false`). Un Desk monté ailleurs (`mount_desk`) se règle de la même façon : on donne
l'adresse du montage, le renvoi `extensions_from` est suivi comme au navigateur.

Règles appliquées à `server`, puis à l'API et à la connexion que le serveur annonce (`ui/src/desktop/config.ts`) :

- `https` obligatoire ; `http` n'est admis que vers `localhost`, `127.0.0.1` ou `[::1]` (développement) ;
- pas d'identifiants, pas de `?` ni de `#` dans l'adresse ;
- si le serveur ne répond pas, ou si l'adresse ne sert pas un Desk, **l'application s'arrête en le disant** (un écran
  « L'application ne peut pas démarrer » avec la cause et « Réessayer »). Contrairement au navigateur, elle n'a pas d'URL de page
  d'où deviner l'API.

`desk.json` est embarqué à la compilation. À l'exécution, il peut être remplacé sans reconstruire : la variable `XDESK_CONFIG`
(un chemin), sinon `desk.json` dans le dossier de configuration de l'application (Linux : `~/.config/io.github.traoreera.desk/`).
**La portée réseau, elle, est fixée à la construction** : un `desk.json` d'exécution ne peut désigner qu'un serveur de la même
origine (un autre préfixe, d'autres interrupteurs). Changer d'origine demande `pnpm desktop:configure` et une reconstruction — et,
si le serveur annonce une API ou une connexion sur une AUTRE origine, d'ajouter celle-ci à la main dans
`capabilities/server.json`.

## 4. Commandes

Depuis `ui/` (ou `make desktop-dev`, `make desktop-build`, `make desktop-test`, `make desktop-smoke` depuis la racine) :

```bash
pnpm tauri dev                      # l'application sur le Vite de bureau (port 5174), rechargée à chaud ; le serveur doit tourner
pnpm tauri build                    # le paquet du système (deb/rpm/AppImage, dmg, msi/nsis) dans src-tauri/target/release/bundle/
pnpm build:desktop                  # le Desk seul, pour la WebView (ui/dist-desktop/, ignoré par git)
cargo test --manifest-path src-tauri/Cargo.toml      # le coffre et les politiques du processus
pnpm test                           # vitest : contrats, hôte, session multi-fenêtres, liens, configuration
```

Le build web (`make build-ui`) et celui de bureau sont indépendants : même `index.html`, un autre point d'entrée
(`vite.desktop.config.ts` remplace `src/main.ts` par `src/desktop/main.ts`).

Le test de fumée pilote la **vraie** application par WebDriver, contre un serveur de contrat qu'il lance lui-même :

```bash
pnpm tauri build --debug --no-bundle --config src-tauri/tauri.smoke.conf.json
xvfb-run -a dbus-run-session -- pnpm desktop:smoke        # Linux sans écran ; avec un écran : pnpm desktop:smoke
```

Il a besoin du port 8000 (celui du `desk.json` par défaut) et est **ignoré avec sa raison** s'il manque l'application, un pilote
ou un écran (`SMOKE_STRICT=1` en fait un échec).

## 5. Décisions

### 5.1 Jetons : dans la mémoire du processus, jamais sur disque

Les jetons (accès, renouvellement) vivent dans un coffre tenu par le processus Rust (`src-tauri/src/vault.rs`,
`ui/src/desktop/vault.ts`). Ni `sessionStorage`, ni `localStorage`, ni fichier.

- **Durée de vie : celle du processus.** Fermer une fenêtre, la recharger ou en ouvrir une autre garde la session. **Quitter
  l'application la termine** : on se reconnecte au lancement suivant. C'est la règle du navigateur (« le jeton disparaît à la
  fermeture de l'onglet »), portée à l'application.
- **Pourquoi pas le trousseau du système** : garder une session d'un lancement à l'autre est un autre compromis (un poste partagé
  rouvre la session du précédent), qui mérite sa propre décision. Le point de changement est unique : le dépôt derrière les
  commandes `vault_*`. Rien d'autre ne bougerait.
- **Renouvellement** : inchangé (une minute avant l'échéance, rejeu une fois sur 401).
- **Pas de cookies** : xauth pose aussi un cookie `access_token` à la connexion. Le plugin HTTP est compilé **sans** sa fonction
  `cookies` (`Cargo.toml`) : sinon ce jeton serait écrit dans un fichier de l'application et renvoyé à des requêtes sans
  `Authorization`, y compris après une déconnexion. L'application ne s'authentifie que par l'en-tête.
- Le coffre n'accepte que les clés de session (`xdt.desk.…`), en nombre et en taille bornés.

### 5.2 Plusieurs fenêtres : une seule session

Toutes les fenêtres lisent le même coffre. Une écriture (connexion, changement d'organisation, renouvellement, déconnexion) est
annoncée aux autres, qui la prennent aussitôt. Conséquences, voulues :

- une fenêtre ouverte ensuite est déjà connectée ;
- se connecter, changer d'organisation ou se déconnecter dans une fenêtre vaut pour toutes ;
- le jeton de renouvellement (à usage unique chez xauth) n'est échangé que par **une** fenêtre à la fois : un verrou tenu par le
  processus, avec une échéance de 15 s (une fenêtre fermée en plein échange ne bloque personne) ; sous le verrou, le coffre est
  relu avant tout, si bien que la fenêtre suivante trouve le couple déjà renouvelé.

Une « autre fenêtre » s'ouvre là où le navigateur ouvrait un onglet (`target="_blank"` vers une route du Desk).
Le Desk web garde son mécanisme d'onglets (`lib/tabsync.ts`, lignées) tel quel.

### 5.3 Liens : la WebView ne navigue jamais hors de l'application

| Le lien | Ce qui se passe |
|---|---|
| une route du Desk (`#/…`) | la WebView la suit |
| une route du Desk en « nouvel onglet » | une autre fenêtre de l'application |
| un lien de fichier (`<a download>`) | lu par le transport, enregistré par le dialogue natif |
| une page web, `mailto:`, `tel:` | ouverts par le système (navigateur, messagerie) |
| tout autre schéma (`javascript:`, `file:`, `data:`…) | refusé, avec sa raison |

Deux verrous indépendants : la page fait le bon geste (`ui/src/desktop/links.ts`, et `host.leave` / `host.openExternal` pour
les écrans qui sortent d'eux-mêmes) ; le processus **refuse** toute navigation de la WebView hors de l'application et n'ouvre par
le système que http(s), `mailto:` et `tel:` (`src-tauri/src/policy.rs`).

**Paiement.** La caisse et le portail du prestataire s'ouvrent dans le navigateur du système. Leur retour est construit par le
serveur (`desk_url` d'xlicense) et mène donc au **Desk web**, où le paiement est confirmé — pas à l'application : le prestataire
n'accepte que des adresses http(s), et l'API du serveur n'est pas modifiée pour ce portage. Dans l'application, rouvrir
« Paramètres › Abonnement » relit les modules.

### 5.4 OAuth : retour par lien profond, nonce exigé

1. L'écran de connexion demande l'adresse d'autorisation à xauth avec `redirect=erp://oauth-callback` (la cible de bureau d'xauth,
   toujours admise : `vendor/auth/src/utils/deeplink.py`) et un nonce `app_state` gardé **dans la mémoire de cette fenêtre**.
2. Le fournisseur s'ouvre dans le navigateur du système.
3. xauth renvoie vers `erp://oauth-callback?…&app_state=…` ; le système remet le lien à l'application (une seule instance : une
   seconde est aussitôt refermée après avoir transmis le lien).
4. Le lien arrive à toutes les fenêtres ; seule celle qui attend un retour le traite. La session **refuse** un retour sans
   connexion en cours, sans nonce, ou au nonce différent. Un lien rejoué ne passe pas (le nonce sert une fois).

Le navigateur garde sa tolérance d'origine (un retour sans `app_state` y passe) ; le bureau n'en a aucune, parce que n'importe
quel programme de la machine peut invoquer `erp://…`.

- **Double authentification** : le retour porte un défi, pas une session ; l'écran de connexion demande le code, comme après un
  mot de passe.
- **Plusieurs organisations** : le retour propose le choix ; rien n'est adopté avant.
- **Changer d'organisation** (menu utilisateur) : échange du jeton de renouvellement courant, puis rechargement de la page — la
  session, dans le coffre, y survit, et les autres fenêtres suivent.

Liens profonds acceptés : `erp://oauth-callback`, `erp://invite?token=…` (mène à l'écran d'invitation) et
`erp://oauth-link?…` (le retour de la liaison d'un fournisseur à son compte — mène aux réglages du compte, où le compte
lié apparaît ; ses paramètres ne sont pas repris). Tout autre est ignoré.

### 5.5 Barre système et notifications natives

- **Barre système (tray)** : le Desk pose une icône avec deux gestes — « Ouvrir le Desk » (réaffiche et focalise la fenêtre
  principale) et « Quitter » (termine vraiment l'application, session comprise). **Fermer la fenêtre principale la met dans la
  boîte** au lieu de quitter : la session et les autres fenêtres restent, comme dans la plupart des applications de bureau.
  Sans barre système (pas d'appindicator), la fermeture reste une fermeture. C'est un changement par rapport au navigateur,
  où fermer l'onglet quitte ; il est assumé : la session vit dans le processus de toute façon.
- **Notifications natives** : une notification xauth NON lue, apprise pendant que le Desk tourne (`bell.changed` d'xpulse ou
  la relecture minute de la cloche), part au système — titre, corps et son lien. Quatre gardes : la première relecture
  « sème » les notifications déjà présentes (rien ne jaillit au démarrage) ; une fenêtre qui a le focus ne notifie pas (la
  cloche suffit sous les yeux) ; le processus dédoublonne par clé (`notify_os`, fenêtre de 120 s) pour que deux fenêtres du
  Desk n'affichent pas deux fois la même ; le lien n'est suivi que s'il est une route du Desk (`#/…`) ou une page `https://`
  (`openable_link`). **Le clic** ramène la fenêtre principale au premier plan et y ouvre le lien (`desk:notification-open`,
  jugé comme celui de la cloche : route → `router.push`, externe → navigateur du système). Le navigateur n'a pas ce geste
  (`host.notify` y est absente) : la cloche et les toasts suffisent.

### 5.6 Mise à jour automatique (releases GitHub)

L'application interroge `releases/latest/download/latest.json` du dépôt au démarrage — jamais en développement ni dans le test
de fumée. Une version plus récente propose un dialogue (« Mettre à jour » / « Plus tard ») ; acceptée, le plugin `updater`
télécharge, installe et l'application redémarre. La vérification est une commodité : releases injoignables = pas de proposition,
jamais d'erreur à l'écran.

**La signature est obligatoire** : `bundle.createUpdaterArtifacts` produit les `.sig` minisign à la compilation, et ils
n'existent que si `TAURI_SIGNING_PRIVATE_KEY` est dans l'environnement (chemin du fichier ou contenu). La clé publique est
dans `tauri.conf.json` ; la privée a été générée une fois dans `~/.tauri/doctype-updater.key` (**hors dépôt, à garder** : la
perdre, c'est ne plus jamais pouvoir publier de mise à jour). `make desktop-build` en a besoin ; le workflow
`.github/workflows/desktop.yml` le lit du secret `TAURI_SIGNING_PRIVATE_KEY` sur les tags `desk-v*` (version de
`tauri.conf.json`, indépendante de celle du wheel). Sous Linux, **seul l'AppImage est une cible de mise à jour** — le `.deb`
construit en même temps sert à l'installation à la main.

### 5.7 Démarrage automatique et géométrie des fenêtres

- **Démarrage automatique** : `"autostart": true` dans `desk.json` (ou `false` pour retirer) → `tauri-plugin-autostart`,
  réglé par la commande `autostart_set` à chaque lancement où la clé est écrite. C'est un réglage de l'**application**,
  pas du serveur : il ne dépend pas de `config.json`. Clé absente : l'application ne touche à rien (un enregistrement fait
  ailleurs — zone de démarrage du bureau, autre outil — n'est pas défait).
- **Géométrie** : la taille, la position et l'état maximisé de la fenêtre principale sont mémorisés dans
  `window.json` (dossier de configuration de l'application) à chaque redimensionnement/déplacement, écriture différée
  (~400 ms de silence) et atomique. Restaurés au lancement ; la position n'est reprise que si elle tombe encore sur un
  écran connu. Les fenêtres secondaires (`desk-N`) gardent leur taille par défaut.
- **Verrouillage des adresses, côté processus** : `origin_of`/`login_origin` n'acceptent que `https`, ou `http` vers la
  machine elle-même — la page fait la même règle (`serverAddress`), mais le processus refuse seul un `desk.json` en
  clair vers l'extérieur, pour que le jeton de renouvellement ne voyage jamais lisible.
- **WebView** : `dragDropEnabled: false` (déposer un fichier sur la fenêtre ne fait rien — les téléversements passent
  par les dialogues), `zoomHotkeysEnabled: false` (Ctrl+molette ne doit pas casser la mise en page dense du Desk) et
  `backgroundThrottling: "disabled"` (le flux SSE xpulse et les notifications natives doivent vivre fenêtre cachée dans
  la boîte ; sans effet sous Linux, utile sous macOS).
- **Jetons en cache** : le trousseau OS n'est lu QU'UNE fois, à l'ouverture du coffre — `Secrets` garde les jetons en
  mémoire et `save`/`clear` l'écrivent à jour. Avant, chaque `api_request` payait un aller-retour D-Bus (Secret Service).
- **Démarrage** : la sonde du coffre et la lecture de `config.json` se font en parallèle ; une page « Desk » tient lieu
  de fenêtre blanche le temps que l'application monte (`index.html`, remplacée par Vue) ; `theme-init.js` (public/,
  servi à la racine du Desk comme `sw.js`) pose `app-dark` AVANT le premier paint — sans ce script bloquant, chaque
  rechargement affichait le thème clair une fraction de seconde puis basculait (le « flash ») ; le client HTTP du
  processus borne la connexion à 10 s (un serveur injoignable échoue au lieu de pendre). `primeicons.css` n'émet plus
  que le woff2 (le seul format que les navigateurs demandent) : ~600 Ko retirés du build, même rendu.
- **Extensions (D28) sans élargir la CSP** : `import()` direct d'une URL du serveur serait refusé par `script-src`
  dès que le serveur n'est pas `http://127.0.0.1:8080` (tout ERP en https). `desktop/extensions.ts` lit le module par
  le transport (origine revérifiée par Rust, jeton du coffre) puis l'importe via une URL `blob:` — d'où `blob:` dans
  `script-src`. Repli sur l'import direct si la WebView refuse les modules blob.

## 6. Capacités et limites

| Fonction | En bureau | État |
|---|---|---|
| Appels JSON, erreurs, en-têtes, annulation | transport natif | vérifié (§ 9) |
| PDF et réponses binaires | transport natif, puis dialogue d'enregistrement (`save_file`, à rappel — pas de blocage de la boucle) | transport vérifié ; **dialogue non vérifié** |
| Téléversement (multipart) | `api_request` Rust, jeton conservé dans le coffre | vérifié |
| Temps réel (SSE d'xpulse) | plugin HTTP natif ; `"realtime": false` le coupe | vérifié |
| Extensions JavaScript (D28) | `desk.json` peut les activer ; modules statiques publics servis avec CORS, CSP limitée à l'origine configurée | activation Tauri réelle **non vérifiée** |
| Exports (CSV, YAML) | dialogue d'enregistrement | **non vérifié** (même commande que le PDF) |
| Imprimer un document | **PDF du serveur** → dialogue natif → ouvert dans le lecteur système (`host.print`, `save_file` avec `open`) ; l'aperçu iframe reste le repli sans moteur PDF | **non vérifié** sur un vrai bureau |
| Presse-papiers (copier une clé, un exemple) | `clipboard-manager` du système (`host.writeClipboard`), repli `navigator.clipboard` | non vérifié |
| Images servies par le serveur | CSP `img-src … https:` (et `http://127.0.0.1`, `localhost` en développement) | non vérifié |
| Commodités de l'appareil (thème, récents, vue, colonnes) | `localStorage` de la WebView, comme au navigateur | — |
| Notifications xauth (cloche) | notification native du système (`notify_os`, dédoublonnée entre fenêtres) ; le clic rouvre la fenêtre et suit le lien | non vérifié sur un vrai bureau |
| Barre système | icône tray « Ouvrir / Quitter » ; fermer la fenêtre principale la masque | non vérifié sur un vrai bureau |
| Mise à jour | `tauri-plugin-updater` → GitHub Releases, signature minisign | non vérifié de bout en bout (pas encore de release signée) |
| Démarrage automatique | `tauri-plugin-autostart`, réglé par `desk.json` (`autostart`) | non vérifié sur un vrai bureau |
| Géométrie des fenêtres | `window.json` dans le dossier de configuration, restauration au lancement | non vérifié sur un vrai bureau |

**Extensions.** Une extension est un module JavaScript public que la page importe depuis le serveur. Depuis `tauri://localhost`,
c'est un import d'une autre origine : `api/desk.py` ajoute `Access-Control-Allow-Origin: *` uniquement aux scripts statiques publics,
et `desktop:configure … --extensions` ajoute l'origine exacte du Desk à `script-src` dans `tauri.conf.json`. Il faut toujours
`"extensions": true` dans `desk.json` et l'opérateur du serveur contrôle la liste des plugins annoncés. Un montage dont les scripts
viennent d'une origine API différente doit aussi autoriser cette origine dans `script-src`. L'import n'a pas encore été validé dans
un scénario Tauri réel. Si le refus CORS persiste, vérifier une URL d'extension et `shared/vue.js` avec
`curl -sS -D - -o /dev/null -H 'Origin: tauri://localhost' '<URL du module>'` : la réponse doit contenir
`Access-Control-Allow-Origin: *`. Si l'en-tête manque, mettre à jour et redémarrer le serveur `xcore-doctype` (ou corriger le proxy
qui sert ces fichiers); si la CSP du binaire a changé, reconstruire l'application Tauri.

**Ce que le serveur voit.** Les requêtes partent du processus, sans CORS ni cookies, avec `Origin: tauri://localhost` (constaté par le test de fumée). Un serveur
qui filtrerait sur l'en-tête `Origin` devrait l'admettre.

## 7. Sécurité de la WebView

- **CSP** (`tauri.conf.json`) : `default-src 'self'`, `script-src 'self'` et, si activées, l'origine exacte écrite par
  `desktop:configure`; `connect-src ipc: http://ipc.localhost` — les extensions annoncées peuvent être importées, mais la page ne
  peut joindre aucun serveur par `connect-src` ; les appels réseau du Desk passent par le processus.
- **Portée réseau** : une origine (`capabilities/server.json`), doublée dans la page par `NativeTransport`, qui refuse avant
  d'envoyer toute adresse hors du serveur configuré.
- **Permissions** (`capabilities/default.json`) : écouter les annonces du processus et lire le lien de lancement. Les seuls autres
  gestes natifs sont les commandes de l'application — `desk_config`, `vault_*`, `open_external`, `save_file`, `open_window`.
  Aucun accès au système de fichiers, au shell ni à la création de fenêtres n'est accordé à la page ; `save_file` n'écrit que là où
  l'utilisateur le choisit dans le dialogue, et la page ne voit aucun chemin.

## 8. Inventaire des accès directs au navigateur

Tenu par `ui/tests/desktop-isolation.spec.ts` : en ajouter un ailleurs fait échouer le test.

| Accès | Où il était | Ce qu'il est devenu |
|---|---|---|
| `fetch(` | `lib/transport.ts` (`FetchTransport`) | inchangé : c'est l'implémentation web du contrat |
| `fetch(` | `extensions/loader.ts` (diagnostic d'un module introuvable) | passe par `Transport` (`transportProbe`) |
| `import(url)` | `extensions/loader.ts` | reste (un module ne se charge pas autrement) ; l'hôte peut le refuser (`unavailable.extensions`) |
| `EventSource` | nulle part | le flux passe déjà par `Transport.stream` |
| `sessionStorage` | `stores/session.ts` (jetons, nonce OAuth) | `host.session` / `host.flow` ; web : `sessionStorage`, inchangé |
| `localStorage` + `BroadcastChannel` + `navigator.locks` | `lib/tabsync.ts` | inchangé au web (`host.tabs()`) ; le bureau a son coffre et son verrou |
| `location.assign` | `LoginView` (OAuth), `FormView`, `ModulesView` ×2, `BillingReturnView` (paiement) | `host.leave` |
| `window.open` | `NotificationsMenu` (lien externe d'une notification) | `host.openExternal` |
| `<a download>` / `Blob` | `lib/download.ts`, appelé par `PrintDialog`, `PrintBuilderView`, `ReportView`, `ImportDialog`, `DoctypeBuilderView`, `FilesView` | `host.saveBytes` / `saveText` / `saveUrl` ; `lib/download.ts` reste l'implémentation web |
| `<a href download>` | `AttachmentsCard`, `FilesView` (lien signé encore valable) | inchangé au web ; en bureau, la garde des liens le télécharge par le transport |
| `<a target="_blank">` | `ApiSettings` (documentation), `LinkField` (créer dans un nouvel onglet) | inchangé au web ; en bureau : le système, ou une fenêtre |
| `location.reload` | `AppShell`, `OrganisationSettings`, `ModulesView` | laissé : la page rechargée est celle de l'application, la session est dans le coffre |
| `window.print` | `PrintDialog` (iframe d'aperçu) | en bureau, `host.print` passe par le PDF du serveur et le lecteur système ; l'aperçu reste le repli sans moteur |
| `navigator.clipboard` | `ApiSettings`, `ApiDocsView` | `host.writeClipboard` (plugin clipboard-manager) ; `navigator.clipboard` reste le repli |
| `localStorage` (thème, langue, récents, navigation, vue, colonnes, positions d'un graphe) | `lib/theme`, `i18n`, `lib/recents`, `lib/navstate`, `lib/viewprefs`, `ListView`, `WorkflowBuilderView` | laissé : commodités de l'appareil, rien de secret |

`loadConfig()` (`window.__DESK_CONFIG__`) propageait déjà `realtime`, `extensions`, `automations` et `developer` depuis le
23 novembre (commit `660e974`, tests dans `ui/tests/config.spec.ts`) ; l'application de bureau ne s'en sert pas — elle passe sa
configuration directement à `createDesk`.

## 9. Ce qui a été vérifié, et où

**Une seule plateforme : Linux x86_64** (Ubuntu 24.04, WebKitGTK 2.52, Tauri 2.12, sous Xvfb), le 24 novembre 2026.

- `pnpm tauri build --debug --no-bundle` et `pnpm tauri build --bundles deb` construisent l'application (un `.deb` de 4,5 Mo, non installé) ;
- **depuis le 21 décembre** : `pnpm tauri build --bundles appimage` produit l'AppImage **et sa signature** `.sig` quand
  `TAURI_SIGNING_PRIVATE_KEY` pointe sur `~/.tauri/doctype-updater.key` (sans elle, le bundle se construit puis la signature
  échoue — message explicite) ; `cargo test` couvre le dédoublonnage des notifications (`commands::notify`) ; vitest couvre la
  notification native (`tests/desktop-notify.spec.ts`) ;
- `pnpm tauri dev` démarre l'application sur le Vite de bureau : elle lit `config.json` chez le serveur et affiche la connexion ;
- `cargo test` : 8 tests (coffre, verrou, politiques) ;
- `pnpm desktop:smoke` : **24 points** sur l'application réelle — démarrage avec la configuration lue chez le serveur ; transport
  natif (le serveur de test n'envoie aucun en-tête CORS, et le `fetch` de la WebView y est refusé) ; JSON et erreurs via `api_request` ; PDF octet
  pour octet ; multipart authentifié via le coffre ; SSE reçu au fil de l'eau ; annulation ; refus hors serveur ; connexion par le formulaire avec les jetons
  dans le coffre et rien dans la WebView ; cookie de session du serveur ni gardé ni renvoyé ; renouvellement ; flux d'xpulse demandé avec le jeton ; lien externe remis au système
  sans navigation ; `open_external` refusant `file:` ; navigation forcée refusée par le processus ; aucune permission générique ;
  seconde fenêtre héritant de la session ; renouvellement simultané de deux fenêtres en un seul échange ; déconnexion propagée ;
  OAuth par lien profond (bon nonce accepté, nonce forgé ou rejoué refusé, lien inconnu ignoré).

**Non vérifié — à faire sur un poste :**

| Quoi | Comment |
|---|---|
| **macOS et Windows** (construction, démarrage, WebView) | `pnpm tauri build` ; sous Windows, `pnpm desktop:smoke` avec `tauri-driver` et `msedgedriver` ; macOS n'a pas de pilote WebDriver : dérouler les points du § 9 à la main |
| **Un vrai serveur xcore/xauth** (le test utilise un serveur de contrat) | `make serve`, puis `pnpm tauri dev` ; se connecter, ouvrir une liste, un document, imprimer en PDF, joindre un fichier, laisser tourner 30 min (renouvellement) |
| L'en-tête `Origin: tauri://localhost` face au vrai serveur | même parcours : aucune requête ne doit être refusée pour son origine |
| Le dialogue d'enregistrement (PDF, CSV, YAML, pièce jointe) | télécharger un PDF : le dialogue du système propose le nom, le fichier écrit s'ouvre ; « Imprimer » l'ouvre dans le lecteur système |
| Le clic sur une notification native | notifier, quitter dans la barre système, cliquer la notification : la fenêtre revient et ouvre le lien de la notification |
| L'inscription du schéma `erp://` auprès du système (dans le conteneur de vérification, sans outils `xdg`, elle échoue — l'application le journalise et démarre ; les liens profonds du test sont remis en relançant l'application avec le lien, ce que fait le système) | installer le paquet, puis `xdg-open 'erp://invite?token=x'` (Linux), `open` (macOS), `start` (Windows) : l'application s'ouvre sur l'invitation |
| OAuth avec un vrai fournisseur | bouton du fournisseur → navigateur → retour dans l'application, connecté |
| Extensions activées, impression (PDF → lecteur), presse-papiers, images du serveur | § 6 |
| Signature et notarisation des paquets, mise à jour automatique | hors périmètre de ce portage |
