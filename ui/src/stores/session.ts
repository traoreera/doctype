/**
 * La session du Desk : UN magasin, qui tient les jetons, les renouvelle, et y met fin.
 *
 * Ce qui OBTIENT des jetons est à côté, et ne les garde pas : `session/signin.ts` (identifiants et étapes de la connexion), `session/oauth.ts`
 * (fournisseurs externes). Les gestes de compte qui ne touchent pas à la session sont dans `session/account.ts`. Restent ici, ensemble, les
 * règles qui ne se comprennent que d'un bloc : le jeton de renouvellement ne sert qu'UNE fois, un seul échange à la fois (dans l'onglet et
 * entre les onglets de la lignée), une minute avant l'expiration ; et quand la session finit, elle finit pour toute la lignée.
 */
import { defineStore } from 'pinia'
import { computed, ref, watch } from 'vue'
import { t } from '@/i18n'
import { authUrl } from '@/lib/config'
import { decodeClaims, displayName, isExpired, tenantOf } from '@/lib/token'
import { randomState } from '@/lib/nonce'
import { NetworkError } from '@/lib/transport'
import { useServices } from '@/lib/services'
import { browserHost, type ManagedState } from '@/lib/host'
import { NO_TABS, SHARED_TTL_MS, type TabMessage } from '@/lib/tabsync'
import { accountCalls } from '@/stores/session/account'
import { jsonHeaders, tenantChoices, type LoginBody, type SimpleOutcome, type TenantChoice } from '@/stores/session/authcall'
import { oauthCalls } from '@/stores/session/oauth'
import { signInCalls, type SignInDoor } from '@/stores/session/signin'

export type { InviteInfo, LoginOutcome, SimpleOutcome, TenantChoice } from '@/stores/session/authcall'

const STORAGE_KEY = 'xdt.desk.token'
const REFRESH_KEY = 'xdt.desk.refresh'
/** La LIGNÉE de la session : un identifiant tiré à chaque connexion, que l'onglet dupliqué copie avec les jetons (`lib/tabsync`). */
const LINEAGE_KEY = 'xdt.desk.lineage'
/** Le jeton est renouvelé UNE minute avant son expiration ; sans renouvellement possible, on prévient DEUX minutes avant. */
const RENEW_BEFORE_MS = 60_000
const WARN_BEFORE_MS = 120_000
const RETRY_OFFLINE_MS = 30_000

/** Le jeton d'accès expire-t-il dans moins de `ms` (ou ne se lit-il pas) ? */
function expiresWithin(access: string | null, ms: number): boolean {
  const exp = access ? decodeClaims(access)?.exp : undefined
  return typeof exp !== 'number' || exp * 1000 - Date.now() <= ms
}

/** Le résultat d'un renouvellement : « ok » ; « rejected » (le serveur refuse : session révoquée ou expirée) ; « offline » ; « none » (rien à renouveler). */
export type RefreshOutcome = 'ok' | 'rejected' | 'offline' | 'none'

export const useSession = defineStore('session', () => {
  const { transport, config, tabs: injected, host: given } = useServices()
  /**
   * Où vivent les jetons est l'affaire de l'HÔTE (`lib/host.ts`). Navigateur : dans l'onglet (`sessionStorage` : le jeton disparaît à
   * sa fermeture et n'est jamais partagé entre onglets). Bureau : dans le coffre du processus, commun à toutes les fenêtres.
   */
  const host = given ?? browserHost()
  // La synchronisation entre ONGLETS n'a de sens que si la page tient les jetons. Avec un hôte gestionnaire, le
  // processus est déjà la session partagée : rien à diffuser, rien à verrouiller ici.
  const tabs = injected ?? host.tabs?.() ?? NO_TABS
  /**
   * L'hôte tient-il la session LUI-MÊME ? Bureau : oui — les jetons sont dans le trousseau de l'OS et la page n'en
   * voit aucun. Elle ne garde alors que les champs d'identité autorisés par l'hôte, et chaque geste
   * qui consomme un jeton — connexion, étape, renouvellement, déconnexion — passe par lui.
   *
   * Navigateur : absent, et tout ce qui suit se comporte comme depuis toujours (jetons dans `sessionStorage`, lignée
   * partagée entre onglets). Les deux chemins se croisent le moins possible : une seule branche par décision.
   */
  const managed = host.managed ?? null
  /** Ce que l'hôte dit de la session. `null` tant qu'on ne le lui a pas demandé. */
  const managedState = ref<ManagedState | null>(null)
  let resolveManagedReady: () => void = () => {}
  const managedReady = managed ? new Promise<void>((resolve) => { resolveManagedReady = resolve }) : Promise.resolve()
  const readStored = (key = STORAGE_KEY): string | null => host.session.get(key)
  const writeStored = (value: string | null, key = STORAGE_KEY): void => host.session.set(key, value)
  const token = ref<string | null>(readStored())
  /** Un jeton de renouvellement à usage unique (xauth le fait tourner à chaque usage). Dans l'onglet, comme le jeton d'accès. */
  const refreshToken = ref<string | null>(readStored(REFRESH_KEY))
  /** Les onglets d'une même lignée (une connexion, et les onglets dupliqués qui en héritent) se passent le jeton de renouvellement. */
  const lineage = ref<string | null>(readStored(LINEAGE_KEY))
  /**
   * Le jeton de renouvellement d'une connexion encore incomplète : il faut choisir une organisation (`/select-tenant`), confirmer une double
   * authentification (`/auth/verify-mfa`) ou créer/rejoindre une organisation (onboarding). Tant qu'il n'est pas échangé, il ne remplace pas la
   * session : le serveur l'a émis mais aucune organisation n'est choisie. En mémoire seulement (un rechargement demande de se reconnecter).
   */
  const pendingRefresh = ref<string | null>(null)
  /** Le challenge de double authentification en attente de code TOTP (5 minutes, côté serveur). */
  const mfaToken = ref<string | null>(null)
  /** Vrai quand le jeton va expirer et ne peut pas être renouvelé (jeton de développement) : le Desk prévient. */
  const expiringSoon = ref(false)
  /** Message à montrer sur l'écran de connexion après une déconnexion forcée. */
  const notice = ref<string | null>(null)
  /** Les autres organisations du compte (pour en changer sans se reconnecter), chargées à la demande. */
  const tenants = ref<TenantChoice[]>([])

  const claims = computed(() => (managed ? ((managedState.value?.claims ?? null) as ReturnType<typeof decodeClaims>) : token.value ? decodeClaims(token.value) : null))
  const tenant = computed(() => tenantOf(claims.value))
  const user = computed(() => displayName(claims.value))
  const authenticated = computed(() => (managed ? !!managedState.value?.authenticated && !isExpired(claims.value) : !!token.value && !isExpired(claims.value)))
  /** La session survivra-t-elle à la fermeture ? Faux sur un bureau sans trousseau — le Desk peut le dire. */
  const persistent = computed(() => !managed || managedState.value?.persistent !== false)

  /**
   * Ce que l'hôte vient de dire de la session : on le garde, et le calendrier de renouvellement suit. Rend vrai si la
   * session est ouverte — sur bureau, c'est le processus qui en a décidé, d'après la réponse du serveur.
   */
  function adoptManaged(state: ManagedState): boolean {
    managedState.value = state
    expiringSoon.value = false
    if (state.authenticated) notice.value = null
    schedule()
    return state.authenticated
  }
  /**
   * Mes permissions effectives dans l'organisation courante : xauth ne les met PAS dans le jeton, on les lui demande (`/rbac/me/permissions`).
   * `null` tant qu'elles ne sont pas lues. Un confort d'affichage (cacher ce qui serait refusé) : xauth refuse de toute façon ce qu'il ne permet pas.
   */
  const permissions = ref<string[] | null>(null)
  /** Administrateur de la plateforme (`admin:*`), lu dans les permissions, ou dans le jeton quand il les porte (jeton de développement). */
  const platformAdmin = computed(() => {
    const inToken = claims.value?.permissions
    return (permissions.value ?? []).includes('admin:*') || (Array.isArray(inToken) && inToken.includes('admin:*'))
  })
  const canPasswordLogin = computed(() => !!config.loginUrl)

  /**
   * `share` : `new` pour une connexion (une nouvelle lignée), `same` pour un renouvellement (la lignée continue et les autres onglets en
   * sont prévenus), `quiet` pour un couple ADOPTÉ d'un autre onglet (rien à republier).
   */
  function setToken(value: string | null, refresh: string | null = null, share: 'new' | 'same' | 'quiet' = 'new'): void {
    token.value = value
    writeStored(value)
    refreshToken.value = value ? refresh : null // un nouveau jeton sans jeton de renouvellement ne garde pas celui d'une autre session
    writeStored(refreshToken.value, REFRESH_KEY)
    expiringSoon.value = false
    if (!value || !refresh) {
      lineage.value = null
    } else if (share === 'new' || !lineage.value) {
      lineage.value = randomState()
    }
    writeStored(lineage.value, LINEAGE_KEY)
    if (value && refresh && lineage.value && share !== 'quiet') {
      tabs.write(lineage.value, { access: value, refresh, at: Date.now() })
      if (share === 'same') tabs.post({ type: 'rotated', lineage: lineage.value })
    }
  }

  /** Jeton collé à la main (développement) : accepté s'il se lit et n'est pas expiré. Le serveur reste juge de sa validité. */
  function useToken(raw: string): boolean {
    const clean = raw.trim()
    const parsed = decodeClaims(clean)
    if (!parsed || isExpired(parsed)) return false
    notice.value = null
    setToken(clean)
    return true
  }

  /** Applique une réponse d'authentification qui porte les jetons définitifs : la connexion est terminée, plus rien en attente. */
  function adopt(body: LoginBody): boolean {
    if (typeof body.access_token !== 'string' || !body.access_token) return false
    notice.value = null
    pendingRefresh.value = null
    mfaToken.value = null
    setToken(body.access_token, typeof body.refresh_token === 'string' && body.refresh_token ? body.refresh_token : null)
    return true
  }

  /** Ce que la connexion reçoit de la session : ses étapes en attente, et comment lui remettre une réponse (`session/signin.ts`). */
  const door: SignInDoor = { transport, config, host, pendingRefresh, mfaToken, refreshToken, adopt, adoptManaged }

  // ── Mes organisations, mes permissions ──────────────────
  /** Les organisations dont ce compte est membre (`/tenants/`), pour le sélecteur de la barre latérale. */
  async function loadTenants(): Promise<void> {
    const url = authUrl(config.loginUrl, 'tenants')
    if (!url || !token.value) return
    try {
      const res = await transport.request({ method: 'GET', url: `${url}/`, headers: jsonHeaders(token.value) })
      const body = res.json
      if (res.status !== 200 || !Array.isArray(body)) return
      tenants.value = tenantChoices(body)
    } catch {
      // annuaire indisponible : pas de sélecteur, la session reste utilisable
    }
  }

  async function loadPermissions(): Promise<void> {
    const url = authUrl(config.loginUrl, 'rbac')
    if (!url || !token.value) return
    try {
      const res = await transport.request({ method: 'GET', url: `${url}/me/permissions`, headers: jsonHeaders(token.value) })
      if (res.status === 200 && Array.isArray(res.json)) permissions.value = res.json.filter((x): x is string => typeof x === 'string')
    } catch {
      // illisibles : les rubriques réservées restent cachées, les droits eux-mêmes sont jugés par le serveur
    }
  }

  /** Change d'organisation sans se reconnecter (`/select-tenant`), en échangeant le jeton de renouvellement courant. */
  async function switchTenant(tenantId: string): Promise<SimpleOutcome> {
    const url = authUrl(config.loginUrl, 'select-tenant')
    const used = refreshToken.value ?? pendingRefresh.value
    if (!url || !used) return { status: 'error', message: t.login.noTenant }
    let res
    try {
      res = await transport.request({ method: 'POST', url, headers: jsonHeaders(), body: { refresh_token: used, tenant_id: tenantId } })
    } catch (e) {
      if (e instanceof NetworkError) return { status: 'error', message: t.login.unreachable }
      throw e
    }
    const body = (res.json ?? {}) as LoginBody
    if (res.status === 200 && adopt(body)) {
      tenants.value = []
      return { status: 'ok' }
    }
    return { status: 'error', message: t.login.refused }
  }

  // ── Renouvellement ──────────────────────────────────────
  let inflight: Promise<RefreshOutcome> | null = null

  /**
   * Échange le jeton de renouvellement contre un nouveau couple de jetons. Un seul échange à la fois DANS l'onglet (single-flight) ET entre
   * les onglets de la lignée (verrou commun) : le jeton est à usage unique. Sous le verrou, on relit d'abord le couple partagé : si un
   * autre onglet a déjà renouvelé, on l'adopte au lieu d'envoyer un jeton déjà usé (que le serveur refuserait).
   */
  function refresh(): Promise<RefreshOutcome> {
    // Bureau : l'hôte garde le jeton et sérialise les échanges pour toutes les fenêtres (un verrou de processus).
    // Il n'y a donc ni lignée, ni verrou entre onglets, ni couple à relire : une seule demande.
    if (managed) {
      if (!managedState.value?.renewable) return Promise.resolve('none')
      inflight ??= managed
        .refresh()
        .then((state) => (adoptManaged(state) ? ('ok' as const) : ('rejected' as const)))
        .catch((e: unknown) => (e instanceof NetworkError ? ('offline' as const) : ('rejected' as const)))
        .finally(() => (inflight = null))
      return inflight
    }
    const url = authUrl(config.loginUrl, 'refresh')
    if (!url || !refreshToken.value) return Promise.resolve('none')
    const name = `xdt.desk.refresh.${lineage.value ?? 'tab'}`
    const asked = refreshToken.value
    inflight ??= tabs.withLock(name, () => renew(url, asked)).finally(() => (inflight = null))
    return inflight
  }

  /** `asked` : le jeton qu'on tenait en demandant ; s'il a changé pendant l'attente du verrou, un autre onglet a renouvelé pour nous. */
  async function renew(url: string, asked: string | null): Promise<RefreshOutcome> {
    const used = refreshToken.value
    if (!used) return 'none' // déconnecté pendant l'attente du verrou
    if (used !== asked && !expiresWithin(token.value, RENEW_BEFORE_MS)) return 'ok' // adopté (diffusion) pendant l'attente : rien à échanger
    const shared = lineage.value ? tabs.read(lineage.value) : null
    if (shared && shared.refresh !== used) {
      if (!expiresWithin(shared.access, RENEW_BEFORE_MS)) {
        setToken(shared.access, shared.refresh, 'quiet') // un autre onglet vient de renouveler : son couple vaut pour nous
        return 'ok'
      }
      return exchange(url, shared.refresh) // son couple est lui-même près d'expirer : on renouvelle à partir de SON jeton, pas du nôtre (usé)
    }
    return exchange(url, used)
  }

  async function exchange(url: string, used: string): Promise<RefreshOutcome> {
    let res
    try {
      res = await transport.request({ method: 'POST', url, headers: { Accept: 'application/json', 'Content-Type': 'application/json' }, body: { refresh_token: used } })
    } catch (e) {
      if (e instanceof NetworkError) return 'offline'
      throw e
    }
    const body = (res.json ?? {}) as LoginBody
    if (res.status === 200 && typeof body.access_token === 'string' && body.access_token) {
      setToken(body.access_token, typeof body.refresh_token === 'string' && body.refresh_token ? body.refresh_token : used, 'same')
      return 'ok'
    }
    return res.status >= 500 ? 'offline' : 'rejected' // 5xx : le serveur est malade, la session ne l'est pas
  }

  let timer: ReturnType<typeof setTimeout> | undefined

  /** Programme le prochain renouvellement (ou l'avertissement d'expiration) d'après l'échéance du jeton courant. */
  function schedule(): void {
    clearTimeout(timer)
    const exp = claims.value?.exp
    if (!authenticated.value || typeof exp !== 'number') return
    const left = exp * 1000 - Date.now()
    if (managed ? managedState.value?.renewable : refreshToken.value) {
      timer = setTimeout(async () => {
        const out = await refresh()
        if (out === 'ok') return // setToken a déclenché le calendrier suivant
        if (out === 'offline') timer = setTimeout(schedule, RETRY_OFFLINE_MS)
        else if (out === 'rejected') expire()
      }, Math.max(left - RENEW_BEFORE_MS, 0))
    } else {
      timer = setTimeout(() => (expiringSoon.value = true), Math.max(left - WARN_BEFORE_MS, 0))
    }
  }

  /** Ce qu'un autre onglet de la même lignée annonce : il a renouvelé (on prend son couple) ou il s'est déconnecté (on le suit). */
  function onTab(message: TabMessage): void {
    if (!lineage.value || message.lineage !== lineage.value) return
    if (message.type === 'logout') {
      clear(t.login.loggedOutElsewhere, false)
      return
    }
    const shared = tabs.read(lineage.value)
    if (shared && shared.refresh !== refreshToken.value) setToken(shared.access, shared.refresh, 'quiet')
  }

  /**
   * Le stockage de session a changé AILLEURS (bureau : une autre fenêtre s'est connectée, a changé d'organisation, a renouvelé ou s'est
   * déconnectée). L'application n'a qu'UNE session : cette fenêtre prend ce que le coffre contient, sans rien réécrire (ce serait
   * renvoyer le même changement aux autres). Jamais appelé dans le navigateur, où chaque onglet a son `sessionStorage`.
   */
  function onStorage(): void {
    const stored = readStored()
    const storedRefresh = stored ? readStored(REFRESH_KEY) : null
    // La lignée est écrite APRÈS les jetons (trois clés, trois annonces) : elle se suit à part, sans attendre que les jetons rechangent.
    lineage.value = stored && storedRefresh ? readStored(LINEAGE_KEY) : null
    if (stored === token.value && storedRefresh === refreshToken.value) return
    const had = !!token.value
    token.value = stored
    refreshToken.value = storedRefresh
    expiringSoon.value = false
    pendingRefresh.value = null
    mfaToken.value = null
    tenants.value = []
    notice.value = !stored && had ? t.login.loggedOutElsewhere : null
  }

  let resolveWebReady: () => void = () => {}
  let webReady: Promise<void> = Promise.resolve()

  /** À appeler une fois au démarrage : le calendrier suit le jeton, quelle que soit la façon dont il change ; l'onglet écoute les autres. */
  function start(): () => void {
    if (managed) {
      // L'hôte EST la session partagée : pas de lignée, pas de couple à diffuser entre fenêtres. On lui demande son
      // état au démarrage, et le coffre nous prévient quand une autre fenêtre l'a changé.
      void managed.state().then(adoptManaged).catch(() => {}).finally(resolveManagedReady)
      const stopManaged = host.session.subscribe?.(() => void managed.state().then(adoptManaged).catch(() => {})) ?? (() => {})
      return () => {
        stopManaged()
        clearTimeout(timer)
      }
    }
    tabs.prune(SHARED_TTL_MS, Date.now())
    // Navigateur rouvert : sessionStorage est vidé mais le couple de renouvellement survit dans localStorage (tant que la session
    // n'a pas été révoquée). On le reprend puis on le renouvelle tout de suite, sans forcer une reconnexion.
    if (!token.value && !refreshToken.value && config.loginUrl) {
      const shared = tabs.latest(SHARED_TTL_MS, Date.now())
      if (shared) {
        webReady = new Promise<void>((resolve) => { resolveWebReady = resolve })
        lineage.value = shared.lineage
        writeStored(shared.lineage, LINEAGE_KEY)
        refreshToken.value = shared.pair.refresh
        writeStored(shared.pair.refresh, REFRESH_KEY)
        // Ne pas poser un jeton d'accès expiré : le garde le prendrait pour « non connecté » avant la fin du renouvellement.
        // `whenReady()` retient la navigation jusqu'au résultat du renouvellement.
        const access = shared.pair.access
        if (access && !isExpired(decodeClaims(access))) {
          token.value = access
          writeStored(access)
        }
        void refresh().then((out) => {
          if (out === 'rejected') clear(null) // session révoquée/expirée : on retombe simplement sur la connexion
        }).finally(resolveWebReady)
      }
    }
    const stopTabs = tabs.subscribe(onTab)
    const stopStorage = host.session.subscribe?.(onStorage) ?? (() => {})
    const stop = watch([token, refreshToken], schedule, { immediate: true })
    return () => {
      stop()
      stopTabs()
      stopStorage()
      clearTimeout(timer)
    }
  }

  // ── Fin de session ──────────────────────────────────────
  /** `forget` : retirer aussi le couple partagé de la lignée (la session est finie pour tous ses onglets). */
  function clear(message: string | null, forget = true): void {
    if (managed) {
      // L'hôte oublie la session (le trousseau est vidé) et nous rend l'état vide.
      void managed.forget().then(adoptManaged).catch(() => (managedState.value = null))
      pendingRefresh.value = null
      mfaToken.value = null
      tenants.value = []
      notice.value = message
      return
    }
    if (forget && lineage.value) tabs.remove(lineage.value)
    setToken(null)
    pendingRefresh.value = null
    mfaToken.value = null
    tenants.value = []
    notice.value = message
  }

  /** Déconnexion voulue : la session est aussi révoquée côté serveur (au mieux : sans réponse, on se déconnecte quand même). */
  function logout(message: string | null = null): void {
    const url = authUrl(config.loginUrl, 'logout')
    // Bureau : la révocation passe par l'hôte, qui met le jeton — la page ne l'a plus.
    const used = managed ? 'host' : refreshToken.value
    // Les autres onglets de la lignée partagent cette session, que le serveur va révoquer : ils se déconnectent aussi.
    if (lineage.value) tabs.post({ type: 'logout', lineage: lineage.value })
    // Bureau : `clear` appelle `managed.forget`, qui révoque côté serveur avant d'oublier — seul le processus a le jeton.
    if (url && used && !managed) {
      void transport
        .request({ method: 'POST', url, headers: { Accept: 'application/json', 'Content-Type': 'application/json' }, body: { refresh_token: used } })
        .catch(() => {})
    }
    clear(message)
  }

  /** Appelé quand le serveur répond 401 et que le renouvellement n'a rien donné : jeton expiré ou révoqué. Rien à révoquer. */
  function expire(): void {
    if (managed ? managedState.value?.authenticated : token.value) clear(t.login.sessionExpired)
  }

  return {
    token,
    refreshToken,
    mfaToken,
    expiringSoon,
    notice,
    tenants,
    claims,
    tenant,
    user,
    authenticated,
    persistent,
    permissions,
    platformAdmin,
    loadPermissions,
    canPasswordLogin,
    useToken,
    // login, selectTenant, verifyMfa, setupCreate, setupJoin
    ...signInCalls(door),
    // oauthProviders, oauthAuthorizeUrl, oauthPending, completeOAuth
    ...oauthCalls(door),
    // register, requestPasswordReset, resetPassword, fetchInvite, acceptInvite
    ...accountCalls({ transport, config }, () => ({ token: token.value, sub: String(claims.value?.sub ?? '') })),
    loadTenants,
    switchTenant,
    refresh,
    whenReady: () => Promise.all([managedReady, webReady]).then(() => undefined),
    start,
    logout,
    expire,
  }
})
