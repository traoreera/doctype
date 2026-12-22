import '@fontsource-variable/inter'
import 'primeicons/primeicons.css'
import '@/theme/desk.css'
import { loadConfig } from '@/lib/config'
import { FetchTransport } from '@/lib/transport'
import { createDesk } from '@/desk'
import { startLanguage } from '@/i18n'

/**
 * Le sw du Desk (`public/sw.js`) ne met en cache que les fichiers statiques du build. Il n'est enregistré que dans le DÉPLOIEMENT
 * (pas en développement, où Vite change les fichiers sous lui) et seulement quand le Desk vit dans un dossier : à la racine d'un
 * site, son « scope » couvrirait tout le site.
 */
function registerOfflineShell(): void {
  if (import.meta.env.DEV || !('serviceWorker' in navigator)) return
  if (new URL('./', location.href).pathname === '/') return
  navigator.serviceWorker.register('./sw.js').catch(() => {
    // Sans sw, le Desk marche comme avant ; seule la mise en cache hors ligne manque.
  })
}

async function start(): Promise<void> {
  registerOfflineShell()
  const transport = new FetchTransport()
  const config = await loadConfig(transport, { pathname: location.pathname, href: location.href }, { dev: import.meta.env.DEV })
  if (startLanguage(config.language)) return // la page se recharge dans la langue de l'installation
  const desk = createDesk(transport, config)
  const { app, router } = desk
  await desk.loadExtensions()
  await router.isReady()
  // La première navigation part dès `app.use(router)`, avant que les pages des extensions existent : un lien direct vers `#/x/…` est
  // alors tombé sur « introuvable ». On le rejoue une fois qu'elles sont là.
  if (router.currentRoute.value.name === 'not-found' && desk.extensions.loaded.length) await router.replace(router.currentRoute.value.fullPath)
  app.mount('#app')
}

void start()
