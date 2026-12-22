import PrimeVue from 'primevue/config'
import ConfirmationService from 'primevue/confirmationservice'
import ToastService from 'primevue/toastservice'
import { createPinia } from 'pinia'
import { createApp, watch, type App as VueApp } from 'vue'
import type { Router } from 'vue-router'
import App from '@/App.vue'
import { useNotify } from '@/composables/useNotify'
import { EXTENSIONS, ExtensionHost } from '@/extensions/host'
import { loadExtensions, transportProbe, type Importer } from '@/extensions/loader'
import { ApiClient, ApiError, PluginClient, pluginBase } from '@/lib/api'
import type { DeskConfig } from '@/lib/config'
import { browserHost, HOST_CAPABILITIES, type DeskHost, type HostCapability } from '@/lib/host'
import { closeQuestionOnNavigation } from '@/lib/questions'
import { SERVICES, type Services } from '@/lib/services'
import type { Transport } from '@/lib/transport'
import { createDeskRouter } from '@/router'
import { useLinks } from '@/stores/links'
import { useMeta } from '@/stores/meta'
import { useSession } from '@/stores/session'
import { useTheme } from '@/stores/theme'
import { usePreferences } from '@/stores/preferences'
import { useNotifications } from '@/stores/notifications'
import { useTasks } from '@/stores/tasks'
import { useUsers } from '@/stores/users'
import { authBase, XauthClient } from '@/lib/xauth'
import { licenseBase, XlicenseClient } from '@/lib/xlicense'
import { RealtimeClient } from '@/lib/realtime'
import { useWorkspaces } from '@/stores/workspaces'
import { primeVueOptions } from '@/theme/frappe'
import { frLocale } from '@/theme/locale'

export interface Desk {
  app: VueApp
  router: Router
  services: Services
  extensions: ExtensionHost
  /** Ce que l'hôte n'offre pas, avec sa raison : désactivé ICI, une fois, et annoncé (jamais tenté puis raté en silence). */
  unavailable: { capability: HostCapability; reason: string }[]
  /** Charge les extensions que `config.json` annonce (D28) : AVANT la première navigation, pour que leurs pages répondent aux liens directs. */
  loadExtensions(importer?: Importer): Promise<void>
}

/**
 * Assemble l'application à partir de ce que l'hôte fournit : un transport réseau, une configuration, et l'hôte lui-même
 * (`lib/host.ts` : stockage de session, sorties, fichiers). Le navigateur donne `FetchTransport`, `config.json` et `browserHost()` ;
 * l'application de bureau (`desktop/main.ts`) donne `NativeTransport`, la configuration lue chez son serveur et `desktopHost()`.
 */
export function createDesk(transport: Transport, config: DeskConfig, host: DeskHost = browserHost()): Desk {
  const pinia = createPinia()
  const unavailable = HOST_CAPABILITIES.flatMap((capability) => {
    const reason = host.unavailable[capability]
    return reason ? [{ capability, reason }] : []
  })
  const api = new ApiClient(
    transport,
    () => {
      const s = useSession(pinia)
      return { baseUrl: config.baseUrl, token: s.token, tenant: s.tenant }
    },
    async () => {
      const s = useSession(pinia)
      if ((await s.refresh()) === 'ok') return true
      s.expire()
      return false
    },
  )
  // xauth : même transport, même jeton, même renouvellement ; racine déduite de `login_url`.
  const base = authBase(config.loginUrl)
  const auth = base
    ? new XauthClient(
        transport,
        () => {
          const s = useSession(pinia)
          return { baseUrl: base, token: s.token, tenant: s.tenant }
        },
        async () => {
          const s = useSession(pinia)
          if ((await s.refresh()) === 'ok') return true
          s.expire()
          return false
        },
      )
    : null
  // xlicense : l'abonnement. Racine déduite de celle de l'API (les deux plugins partagent le préfixe de l'hôte).
  // `null` quand xlicense n'est pas installé : les écrans de facturation ne s'affichent simplement pas.
  const licenseRoot = licenseBase(config.baseUrl)
  const license = licenseRoot
    ? new XlicenseClient(
        transport,
        () => {
          const s = useSession(pinia)
          return { baseUrl: licenseRoot, token: s.token, tenant: s.tenant }
        },
        async () => {
          const s = useSession(pinia)
          if ((await s.refresh()) === 'ok') return true
          s.expire()
          return false
        },
      )
    : null
  // xpulse : le flux temps réel, sous le même préfixe d'hôte que l'API (`…/xcore-doctype` -> `…/xpulse`). Non annoncé : aucun client, le
  // Desk relit comme avant (jamais de requête vers un flux absent).
  // Seulement quand le serveur l'annonce (`config.json` `realtime` : le moteur publie ET xpulse est chargé).
  // ET quand l'hôte sait tenir un flux (`host.unavailable.realtime`).
  const pulseRoot = config.realtime && !host.unavailable.realtime && /\/xcore-doctype\/?$/.test(config.baseUrl) ? pluginBase(config.baseUrl.replace(/\/+$/, ''), 'xpulse') : null
  const realtime = pulseRoot === null ? null : new RealtimeClient({
    transport,
    context: () => {
      const s = useSession(pinia)
      return { baseUrl: pulseRoot, token: s.authenticated ? s.token : null, tenant: s.tenant }
    },
    onUnauthorized: async () => (await useSession(pinia).refresh()) === 'ok',
  })
  // Le client des routes HTTP d'UN plugin (`<préfixe>/<plugin>/…`) avec la session du Desk : celui des extensions (D28), et celui
  // des automatisations (xflow, seulement s'il est annoncé par `config.json`).
  const plugins = new Map<string, PluginClient>()
  function pluginClient(name: string): PluginClient {
    let client = plugins.get(name)
    if (!client) {
      client = new PluginClient(
        transport,
        () => {
          const s = useSession(pinia)
          return { baseUrl: pluginBase(config.baseUrl, name), token: s.token, tenant: s.tenant }
        },
        async () => {
          const s = useSession(pinia)
          if ((await s.refresh()) === 'ok') return true
          s.expire()
          return false
        },
      )
      plugins.set(name, client)
    }
    return client
  }
  const automations = config.automations ? pluginClient('xflow') : null
  const services: Services = { transport, config, api, auth, license, realtime, automations, host }

  const router = createDeskRouter(pinia)
  const app = createApp(App)
  app.provide(SERVICES, services)
  app.use(pinia)
  app.use(router)
  app.use(PrimeVue, { ...primeVueOptions, locale: frLocale })
  app.use(ToastService)
  app.use(ConfirmationService)
  closeQuestionOnNavigation(app.config.globalProperties.$confirm, router)

  // Les extensions des plugins (D28) : leurs appels passent par la même session que le Desk, leurs notifications par la même file.
  const extensions = new ExtensionHost({
    api,
    router,
    realtime,
    notify: app.runWithContext(() => useNotify()),
    plugin: pluginClient,
  })
  app.provide(EXTENSIONS, extensions)

  useSession(pinia).start() // renouvelle le jeton avant son expiration (xauth)
  useTheme(pinia).start() // avant le premier affichage : pas d'éclair de thème clair pour qui préfère le sombre

  // Une session qui prend fin (déconnexion, jeton expiré, 401) ramène à l'écran de connexion et vide les caches.
  const session = useSession(pinia)
  watch(
    () => session.authenticated,
    (ok) => {
      if (ok) return
      useMeta(pinia).reset()
      useLinks(pinia).reset()
      useWorkspaces(pinia).reset()
      usePreferences(pinia).reset()
      useTasks(pinia).reset()
      useNotifications(pinia).reset()
      useUsers(pinia).reset()
      const here = router.currentRoute.value
      if (!here.meta.public) void router.replace({ name: 'login', query: here.fullPath !== '/' ? { next: here.fullPath } : {} })
    },
  )

  // D28 : le serveur dit quelles extensions ce compte peut voir (écriture sur un DocType du plugin, `/extensions`) ; avant sa
  // réponse aucune ne s'affiche. Une route absente (serveur plus vieux que le Desk) rend le comportement d'avant : rien n'est filtré.
  extensions.setVisibility(new Set())
  const syncExtensionVisibility = async (): Promise<void> => {
    if (!session.authenticated) {
      extensions.setVisibility(new Set())
      return
    }
    try {
      extensions.setVisibility((await api.deskExtensions()).items)
    } catch (e) {
      extensions.setVisibility(e instanceof ApiError && e.status === 404 ? null : new Set())
    }
  }
  watch(() => session.authenticated, () => void syncExtensionVisibility(), { immediate: true })
  return {
    app,
    router,
    services,
    extensions,
    unavailable,
    async loadExtensions(importer) {
      const entries = config.extensions ?? []
      // Un hôte qui ne charge pas d'extension n'essaie pas : chacune est ÉCARTÉE avec la raison de l'hôte, par la même voie qu'un
      // module qui ne se charge pas (l'utilisateur est prévenu au démarrage, `AppShell`).
      const refused = host.unavailable.extensions
      if (refused) {
        for (const e of entries) extensions.failures.push({ name: e.name, reason: refused })
        return
      }
      await loadExtensions(extensions, entries, { probe: transportProbe(transport), ...(importer ? { importer } : {}) })
    },
  }
}
