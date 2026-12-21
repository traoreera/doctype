/**
 * Le point d'entrée de l'application de BUREAU (Tauri). Le pendant de `src/main.ts`, qui reste celui du navigateur et n'a pas changé de
 * comportement : même `createDesk`, mais un transport natif, une configuration lue chez le serveur configuré, et l'hôte de bureau.
 *
 * Ordre du démarrage, chaque étape pouvant REFUSER avec sa cause (affichée, jamais avalée) :
 * 1. `desk.json` (l'adresse du serveur) — `desktop/config.readDesktopConfig` ;
 * 2. le coffre de session du processus — avant le Desk, dont le magasin de session lit ses jetons à sa création ;
 * 3. `config.json` du serveur, par le transport natif — `desktop/config.loadServerConfig` ;
 * 4. le Desk, avec ce que l'hôte ne sait pas faire désactivé et annoncé ; puis la garde des liens et les liens profonds.
 */
import '@fontsource-variable/inter'
import 'primeicons/primeicons.css'
import '@/theme/desk.css'
import { createDesk } from '@/desk'
import { useSession } from '@/stores/session'
import { safeTarget } from '@/stores/notifications'
import { allowedOrigins, disabledByConfig, loadServerConfig, readDesktopConfig } from './config'
import { nativeImporter } from './extensions'
import { readDeepLink } from './deeplink'
import { desktopHost } from './host'
import { installLinkGuard } from './links'
import { apiSend, checkUpdate, managedSession, nativeFetch, readHostConfig, restartApp, setAutostart, shell, vaultBackend, watchDeepLinks, watchNotificationOpens, windowLabel } from './tauri'
import { maybeUpdate } from './updater'
import { NativeTransport } from './transport'
import { Vault } from './vault'

async function start(): Promise<void> {
  const desktop = readDesktopConfig(await readHostConfig())
  // « autostart » est un réglage de l'APPLICATION (desk.json), pas du serveur : appliqué à chaque lancement où la clé
  // est écrite. Un refus (session graphique exotique) se dit au journal, sans arrêter le Desk.
  if (desktop.autostart !== undefined) void setAutostart(desktop.autostart).catch((e) => console.warn('[bureau] démarrage automatique non réglé', e))
  // Le coffre (sonde du trousseau) et `config.json` (réseau) sont indépendants : ils se font EN MÊME TEMPS —
  // le second est le plus lent des deux, le premier ne doit pas s'y ajouter.
  const firstTransport = new NativeTransport(nativeFetch, allowedOrigins(desktop))
  const [vault, config] = await Promise.all([Vault.open(vaultBackend(), windowLabel()), loadServerConfig(firstTransport, desktop)])
  // Les requêtes ordinaires et les téléversements passent par le processus, qui pose le jeton ; seul le flux SSE
  // reste sur le plugin (voir `NativeTransport.viaProcess`).
  const transport = new NativeTransport(nativeFetch, allowedOrigins(desktop, config), apiSend)
  const host = desktopHost({ vault, shell, transport, managed: managedSession, unavailable: disabledByConfig(desktop) })

  const desk = createDesk(transport, config, host)
  const { app, router } = desk
  for (const u of desk.unavailable) console.info(`[bureau] ${u.capability} : ${u.reason}`)
  // Les extensions (D28) entrent par le transport — origine revérifiée par le processus — puis par une URL blob:,
  // jamais par un script chargé depuis l'origine du serveur (la CSP ne l'autorise pas ; voir desktop/extensions.ts).
  await desk.loadExtensions(nativeImporter(transport))
  await router.isReady()
  if (router.currentRoute.value.name === 'not-found' && desk.extensions.loaded.length) await router.replace(router.currentRoute.value.fullPath)
  app.mount('#app')

  // Le test de fumée (`e2e/desktop.smoke.mjs`, build `--mode smoke`) pilote le VRAI transport et le VRAI hôte de l'application :
  // cette poignée n'existe dans aucun autre build (la branche est retirée à la compilation).
  if (import.meta.env.MODE === 'smoke') Object.assign(window, { __DESK_SMOKE__: { desk, transport, host, session: app.runWithContext(() => useSession()) } })

  installLinkGuard(document, window, { host, page: () => location.href, report: (message, cause) => console.warn(`[bureau] ${message}`, cause ?? '') })

  // La mise à jour (releases GitHub) : proposée après le montage, jamais en développement ni dans le test de fumée.
  if (!import.meta.env.DEV && import.meta.env.MODE !== 'smoke') void maybeUpdate(app, { check: checkUpdate, restart: restartApp })

  const session = app.runWithContext(() => useSession())
  await watchDeepLinks((raw) => {
    const link = readDeepLink(raw)
    if (link.kind === 'refused') return void console.warn(`[bureau] lien profond ignoré : ${link.reason}`)
    if (link.kind === 'route') return void router.push({ path: link.path, query: link.query })
    // Un retour OAuth : seulement dans la fenêtre qui a ouvert le fournisseur. Ailleurs (ou sans tentative en cours : un lien forgé), rien.
    if (!session.oauthPending()) return
    // L'écran `#/oauth` traite le retour à son montage (nonce compris) ; s'il est déjà affiché (un retour précédent en erreur), on le remonte.
    void (async () => {
      if (router.currentRoute.value.name === 'oauth') await router.replace({ name: 'login' })
      await router.replace({ name: 'oauth', query: link.query })
    })()
  })

  // Le clic sur une notification native : le processus a ramené CETTE fenêtre (la principale) au premier plan ;
  // son lien est une route du Desk ou une page externe, jugée comme celle de la cloche (`safeTarget`).
  await watchNotificationOpens((raw) => {
    const target = safeTarget(raw)
    if (!target) return
    if (target.kind === 'desk') void router.push(target.path)
    else void host.openExternal(target.url).catch((e) => console.warn('[bureau] lien de notification non ouvert', e))
  })
}

/** Un démarrage refusé se DIT, à l'écran : sans cela l'application resterait une fenêtre blanche. */
function refuse(e: unknown): void {
  console.error('[bureau] démarrage refusé', e)
  const root = document.getElementById('app')
  if (!root) return
  root.textContent = ''
  const box = document.createElement('div')
  box.setAttribute('data-testid', 'desktop-refusal')
  box.style.cssText = 'max-width:38rem;margin:15vh auto;padding:1.5rem;font:15px/1.5 system-ui,sans-serif'
  const title = document.createElement('h1')
  title.style.cssText = 'font-size:1.2rem;margin:0 0 .75rem'
  title.textContent = "L'application ne peut pas démarrer"
  const cause = document.createElement('p')
  cause.textContent = e instanceof Error ? e.message : String(e)
  const hint = document.createElement('p')
  hint.style.color = '#666'
  hint.textContent = "L'adresse du serveur se règle dans desk.json (voir docs/desktop.md)."
  const retry = document.createElement('button')
  retry.textContent = 'Réessayer'
  retry.addEventListener('click', () => location.reload())
  box.append(title, cause, hint, retry)
  root.append(box)
}

start().catch(refuse)
