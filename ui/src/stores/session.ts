import { defineStore } from 'pinia'
import { computed, ref, watch } from 'vue'
import { t } from '@/i18n'
import { authUrl } from '@/lib/config'
import { decodeClaims, displayName, isExpired, tenantOf } from '@/lib/token'
import { NetworkError } from '@/lib/transport'
import { useServices } from '@/lib/services'
import { browserHost, type ManagedState } from '@/lib/host'
import { NO_TABS, SHARED_TTL_MS, type TabMessage } from '@/lib/tabsync'

const STORAGE_KEY = 'xdt.desk.token'
const REFRESH_KEY = 'xdt.desk.refresh'
/** La LIGNÉE de la session : un identifiant tiré à chaque connexion, que l'onglet dupliqué copie avec les jetons (`lib/tabsync`). */
const LINEAGE_KEY = 'xdt.desk.lineage'
/** Le nonce `app_state` d'une connexion OAuth en cours : vérifié au retour du fournisseur (contre un callback forgé). Propre à la fenêtre (`host.flow`). */
const OAUTH_STATE_KEY = 'xdt.desk.oauth'
/** Le jeton est renouvelé UNE minute avant son expiration ; sans renouvellement possible, on prévient DEUX minutes avant. */
const RENEW_BEFORE_MS = 60_000
const WARN_BEFORE_MS = 120_000
const RETRY_OFFLINE_MS = 30_000

/** Le jeton d'accès expire-t-il dans moins de `ms` (ou ne se lit-il pas) ? */
function expiresWithin(access: string | null, ms: number): boolean {
  const exp = access ? decodeClaims(access)?.exp : undefined
  return typeof exp !== 'number' || exp * 1000 - Date.now() <= ms
}

/** En-têtes d'un appel d'authentification ; `Authorization` seulement quand un jeton est fourni (`accept`, annuaire). */
function jsonHeaders(bearer?: string | null): Record<string, string> {
  const headers: Record<string, string> = { Accept: 'application/json', 'Content-Type': 'application/json' }
  if (bearer) headers.Authorization = `Bearer ${bearer}`
  return headers
}

/** Le `detail` d'une erreur FastAPI, quand c'en est un (jamais une trace). */
function detailOf(json: unknown): string | null {
  if (json && typeof json === 'object' && 'detail' in json) {
    const detail = (json as { detail?: unknown }).detail
    if (typeof detail === 'string' && detail.trim()) return detail
  }
  return null
}

/** Un nonce aléatoire pour `app_state` (OAuth) : sans `crypto`, on retombe sur le temps + le hasard. */
function randomState(): string {
  try {
    const bytes = new Uint8Array(16)
    crypto.getRandomValues(bytes)
    return Array.from(bytes, (b) => b.toString(16).padStart(2, '0')).join('')
  } catch {
    return `${Date.now().toString(16)}${Math.random().toString(16).slice(2)}`
  }
}

/** Les organisations qu'un retour OAuth transporte en base64 (`tenants`) ; une valeur illisible ne propose rien. */
function decodeTenants(encoded: string): TenantChoice[] {
  if (!encoded) return []
  try {
    const raw: unknown = JSON.parse(atob(encoded))
    if (!Array.isArray(raw)) return []
    return raw
      .filter((x): x is Record<string, unknown> => !!x && typeof x === 'object' && typeof (x as { id?: unknown }).id === 'string')
      .map((x) => ({
        id: String(x.id),
        name: typeof x.name === 'string' ? x.name : typeof x.slug === 'string' ? x.slug : null,
      }))
  } catch {
    return []
  }
}

export interface TenantChoice {
  id: string
  name: string | null
}

export type LoginOutcome =
  | { status: 'ok' }
  | { status: 'tenant'; tenants: TenantChoice[] }
  | { status: 'mfa' }
  | { status: 'onboarding' }
  /** Mot de passe PROVISOIRE : le serveur n'a ouvert aucune session ; `token` ne sert qu'à choisir un mot de passe. */
  | { status: 'password'; token: string }
  | { status: 'error'; message: string }

/** Le résultat d'une opération d'authentification secondaire (inscription, mot de passe, invitation, changement d'organisation). */
export type SimpleOutcome = { status: 'ok' } | { status: 'error'; message: string }

/** Ce qu'une invitation révèle AVANT d'être acceptée (route publique `/invites/token/{token}`). */
export interface InviteInfo {
  email: string | null
  tenantName: string | null
}

/** Le résultat d'un renouvellement : « ok » ; « rejected » (le serveur refuse : session révoquée ou expirée) ; « offline » ; « none » (rien à renouveler). */
export type RefreshOutcome = 'ok' | 'rejected' | 'offline' | 'none'

interface LoginBody {
  access_token?: unknown
  refresh_token?: unknown
  tenant_id?: unknown
  mfa_required?: unknown
  mfa_token?: unknown
  onboarding_required?: unknown
  password_change_required?: unknown
  password_change_token?: unknown
  tenants?: { id?: unknown; name?: unknown; slug?: unknown }[] | null
}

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

  /**
   * Poster une authentification — la connexion ou l'une de ses étapes — par le chemin de CET hôte.
   *
   * Bureau : l'hôte le fait, garde les jetons et dit si la session s'est ouverte ; le corps rendu n'en contient aucun,
   * mais il porte tout ce qui dit l'étape suivante (organisation à choisir, double authentification, onboarding), et la
   * suite du code le lit comme avant. Navigateur : la requête part d'ici et `opened` reste faux — c'est `adopt` qui
   * tranche, plus bas, comme depuis toujours.
   */
  type Posted = { status: number; body: LoginBody; opened: boolean }
  async function postAuth(url: string, payload: Record<string, unknown>, step?: Parameters<NonNullable<typeof managed>['step']>[0]): Promise<Posted | 'offline'> {
    try {
      if (managed) {
        const reply = step ? await managed.step(step, payload) : await managed.login(url, payload)
        return { status: reply.status, body: reply.body as LoginBody, opened: adoptManaged(reply.state) }
      }
      const res = await transport.request({ method: 'POST', url, headers: { Accept: 'application/json', 'Content-Type': 'application/json' }, body: payload })
      return { status: res.status, body: (res.json ?? {}) as LoginBody, opened: false }
    } catch (e) {
      if (e instanceof NetworkError) return 'offline'
      throw e
    }
  }

  /** La session est-elle ouverte ? Sur bureau le processus l'a déjà décidé ; dans le navigateur, on adopte ici. */
  const opened = (posted: Posted): boolean => (managed ? posted.opened : adopt(posted.body))

  /** `identifier` : une adresse e-mail OU un nom d'utilisateur. Ce qui contient « @ » est une adresse (un nom n'en contient jamais) ; xauth tranche de la même façon. */
  async function login(identifier: string, password: string, tenantId?: string): Promise<LoginOutcome> {
    const typed = identifier.trim()
    if (!config.loginUrl) return { status: 'error', message: t.login.unreachable }
    const posted = await postAuth(config.loginUrl, { ...(typed.includes('@') ? { email: typed } : { username: typed }), password, ...(tenantId ? { tenant_id: tenantId } : {}) })
    if (posted === 'offline') return { status: 'error', message: t.login.unreachable }
    const { status: code, body } = posted
    if (code === 401 || code === 400 || code === 422) return { status: 'error', message: t.login.badCredentials }
    if (code === 429) return { status: 'error', message: t.login.tooMany }
    if (code !== 200) return { status: 'error', message: t.login.refused }
    // Compte créé pour lui avec un mot de passe provisoire : AUCUN jeton n'est rendu (rien à adopter), seulement de quoi choisir le sien.
    // Jugé avant tout le reste : sans ce cas, la réponse sans jeton passait pour un refus et l'employé ne pouvait jamais entrer.
    if (body.password_change_required) {
      if (typeof body.password_change_token === 'string' && body.password_change_token) return { status: 'password', token: body.password_change_token }
      return { status: 'error', message: t.login.refused }
    }
    // Plusieurs organisations : le serveur a DÉJÀ ouvert la session (le refresh_token rendu la représente) ; on choisit, on ne refait pas un login.
    const choices = (body.tenants ?? []).filter((x) => typeof x.id === 'string')
    if (!body.tenant_id && choices.length) {
      // Bureau : le jeton qui représente cette connexion reste dans le processus (il l'a mis en attente).
      if (!managed) pendingRefresh.value = typeof body.refresh_token === 'string' && body.refresh_token ? body.refresh_token : null
      return { status: 'tenant', tenants: choices.map((x) => ({ id: String(x.id), name: typeof x.name === 'string' ? x.name : typeof x.slug === 'string' ? x.slug : null })) }
    }
    if (body.mfa_required) {
      // Bureau : le défi reste dans le processus ; `mfaToken` n'est qu'un marqueur pour ouvrir l'écran.
      if (managed || (typeof body.mfa_token === 'string' && body.mfa_token)) {
        mfaToken.value = managed ? 'host' : String(body.mfa_token)
        return { status: 'mfa' }
      }
      return { status: 'error', message: t.login.mfaRequired }
    }
    // Compte sans organisation : le jeton d'accès est valide (sans tenant) et servira à créer/rejoindre une organisation.
    if (body.onboarding_required) {
      if (!opened(posted)) return { status: 'error', message: t.login.refused }
      return { status: 'onboarding' }
    }
    if (!opened(posted)) return { status: 'error', message: t.login.refused }
    return { status: 'ok' }
  }

  /** Échange le jeton de la connexion en cours contre une session dans l'organisation choisie (`/select-tenant`), sans redemander l'identité. */
  async function selectTenant(tenantId: string): Promise<LoginOutcome> {
    const url = authUrl(config.loginUrl, 'select-tenant')
    // Bureau : le jeton attendu est dans le processus, il n'y a rien à tenir ici.
    const used = managed ? 'host' : pendingRefresh.value
    if (!url || !used) return { status: 'error', message: t.login.noTenant }
    const posted = await postAuth(url, { refresh_token: used, tenant_id: tenantId }, 'select-tenant')
    if (posted === 'offline') return { status: 'error', message: t.login.unreachable }
    const { body } = posted
    if (body.mfa_required && (managed || (typeof body.mfa_token === 'string' && body.mfa_token))) {
      // Bureau : le défi reste dans le processus ; `mfaToken` ne sert qu'à ouvrir l'écran.
      mfaToken.value = managed ? 'host' : String(body.mfa_token)
      return { status: 'mfa' }
    }
    if (posted.status === 200 && opened(posted)) return { status: 'ok' }
    return { status: 'error', message: t.login.badCredentials }
  }

  /** Deuxième étape de la double authentification : code TOTP -> jetons définitifs. */
  async function verifyMfa(code: string): Promise<LoginOutcome> {
    const url = authUrl(config.loginUrl, 'auth/verify-mfa')
    const challenge = mfaToken.value
    if (!url || !challenge) return { status: 'error', message: t.login.mfaInvalid }
    const posted = await postAuth(url, { mfa_token: challenge, code }, 'verify-mfa')
    if (posted === 'offline') return { status: 'error', message: t.login.unreachable }
    if (posted.status === 200 && opened(posted)) return { status: 'ok' }
    return { status: 'error', message: t.login.mfaInvalid }
  }

  /** Compte sans organisation : en créer une. */
  function setupCreate(name: string, slug: string): Promise<LoginOutcome> {
    return setup('create', { name, slug })
  }

  /** Compte sans organisation : en rejoindre une par invitation. */
  function setupJoin(inviteToken: string): Promise<LoginOutcome> {
    return setup('join', { invite_token: inviteToken })
  }

  async function setup(step: 'create' | 'join', fields: Record<string, unknown>): Promise<LoginOutcome> {
    const url = authUrl(config.loginUrl, `setup/${step}`)
    const used = managed ? 'host' : (pendingRefresh.value ?? refreshToken.value)
    if (!url || !used) return { status: 'error', message: t.login.noTenant }
    const posted = await postAuth(url, { refresh_token: used, ...fields }, step === 'create' ? 'setup-create' : 'setup-join')
    if (posted === 'offline') return { status: 'error', message: t.login.unreachable }
    if (posted.status === 200 && opened(posted)) return { status: 'ok' }
    return { status: 'error', message: t.login.refused }
  }

  // ── Inscription, mot de passe, invitations, OAuth, changement d'organisation ─────

  /** Inscription (xauth `/register`) : crée le compte SANS organisation ; l'utilisateur se connecte ensuite, puis crée/rejoint une organisation. */
  async function register(email: string, password: string, username?: string): Promise<SimpleOutcome> {
    const url = authUrl(config.loginUrl, 'register')
    if (!url) return { status: 'error', message: t.login.unreachable }
    let res
    try {
      res = await transport.request({ method: 'POST', url, headers: jsonHeaders(), body: { email, password, ...(username?.trim() ? { username: username.trim() } : {}) } })
    } catch (e) {
      if (e instanceof NetworkError) return { status: 'error', message: t.login.unreachable }
      throw e
    }
    if (res.status === 201) return { status: 'ok' }
    if (res.status === 429) return { status: 'error', message: t.login.tooMany }
    return { status: 'error', message: detailOf(res.json) ?? t.login.registerFailed }
  }

  /** Demande d'un lien de réinitialisation (`/password/forgot`) : le serveur répond toujours la même chose (pas d'énumération des adresses). */
  async function requestPasswordReset(email: string): Promise<SimpleOutcome> {
    const url = authUrl(config.loginUrl, 'password/forgot')
    if (!url) return { status: 'error', message: t.login.unreachable }
    let res
    try {
      res = await transport.request({ method: 'POST', url, headers: jsonHeaders(), body: { email } })
    } catch (e) {
      if (e instanceof NetworkError) return { status: 'error', message: t.login.unreachable }
      throw e
    }
    if (res.status === 202 || res.status === 200) return { status: 'ok' }
    if (res.status === 429) return { status: 'error', message: t.login.tooMany }
    return { status: 'error', message: detailOf(res.json) ?? t.login.resetRequestFailed }
  }

  /** Réinitialisation (`/password/reset`) avec le jeton reçu par e-mail (lien vers `#/reset?token=…`). */
  async function resetPassword(resetToken: string, newPassword: string): Promise<SimpleOutcome> {
    const url = authUrl(config.loginUrl, 'password/reset')
    if (!url) return { status: 'error', message: t.login.unreachable }
    let res
    try {
      res = await transport.request({ method: 'POST', url, headers: jsonHeaders(), body: { token: resetToken, new_password: newPassword } })
    } catch (e) {
      if (e instanceof NetworkError) return { status: 'error', message: t.login.unreachable }
      throw e
    }
    if (res.status === 200) return { status: 'ok' }
    return { status: 'error', message: detailOf(res.json) ?? t.login.resetFailed }
  }

  /** Détails d'une invitation AVANT acceptation (route publique) : de quelle organisation, pour quelle adresse. */
  async function fetchInvite(inviteToken: string): Promise<InviteInfo | null> {
    const url = authUrl(config.loginUrl, `invites/token/${encodeURIComponent(inviteToken)}`)
    if (!url) return null
    let res
    try {
      res = await transport.request({ method: 'GET', url, headers: { Accept: 'application/json' } })
    } catch (e) {
      if (e instanceof NetworkError) return null
      throw e
    }
    if (res.status !== 200) return null
    const body = res.json as { email?: unknown; tenant_name?: unknown } | null
    return {
      email: typeof body?.email === 'string' ? body.email : null,
      tenantName: typeof body?.tenant_name === 'string' ? body.tenant_name : null,
    }
  }

  /** Accepte une invitation (`/invites/accept`) : il faut être connecté (le jeton porte l'identité qui rejoint l'organisation). */
  async function acceptInvite(inviteToken: string): Promise<SimpleOutcome> {
    const url = authUrl(config.loginUrl, 'invites/accept')
    if (!url) return { status: 'error', message: t.login.unreachable }
    let res
    try {
      // xauth exige `user_id` dans le corps (`AcceptInviteRequest`), alors qu'il prend l'identité dans le jeton : sans lui, 422 à
      // chaque acceptation. On envoie celle de la session, la seule qu'il accepte de toute façon.
      res = await transport.request({
        method: 'POST', url, headers: jsonHeaders(token.value), body: { token: inviteToken, user_id: String(claims.value?.sub ?? '') },
      })
    } catch (e) {
      if (e instanceof NetworkError) return { status: 'error', message: t.login.unreachable }
      throw e
    }
    if (res.status === 200) return { status: 'ok' }
    return { status: 'error', message: detailOf(res.json) ?? t.login.inviteFailed }
  }

  /** Les fournisseurs OAuth actifs (`/oauth/providers`) : vide, le Desk n'affiche aucun bouton. */
  async function oauthProviders(): Promise<string[]> {
    const url = authUrl(config.loginUrl, 'oauth/providers')
    if (!url) return []
    try {
      const res = await transport.request({ method: 'GET', url, headers: { Accept: 'application/json' } })
      const body = res.json as { providers?: unknown } | null
      return Array.isArray(body?.providers) ? body.providers.filter((p): p is string => typeof p === 'string') : []
    } catch {
      return []
    }
  }

  /** L'origine web du Desk : dans un navigateur, le retour OAuth y revient (`…#/oauth?access_token=…`) ; en bureau, l'hôte donne un lien profond. */
  function deskBase(): string {
    const base = config.baseUrl.replace(/\/+$/, '')
    return /^https?:\/\//i.test(base) ? base : `${globalThis.location.origin}${base}`
  }

  /** L'URL d'autorisation d'un fournisseur, à ouvrir par le navigateur ; `null` si le serveur refuse la cible de retour. */
  async function oauthAuthorizeUrl(provider: string): Promise<string | null> {
    const url = authUrl(config.loginUrl, `oauth/${encodeURIComponent(provider)}/authorize`)
    if (!url) return null
    const state = randomState()
    host.flow.set(OAUTH_STATE_KEY, state)
    const query = `?redirect=${encodeURIComponent(host.oauth.redirect ?? `${deskBase()}/desk/#/oauth`)}&app_state=${encodeURIComponent(state)}`
    let res
    try {
      res = await transport.request({ method: 'GET', url: `${url}${query}`, headers: { Accept: 'application/json' } })
    } catch (e) {
      if (e instanceof NetworkError) return null
      throw e
    }
    const body = res.json as { auth_url?: unknown } | null
    if (res.status === 200 && body && typeof body.auth_url === 'string') return body.auth_url
    host.flow.set(OAUTH_STATE_KEY, null)
    return null
  }

  /** Cette fenêtre attend-elle un retour OAuth ? Un lien profond arrive à TOUTES les fenêtres : seule celle qui a ouvert le fournisseur le traite. */
  function oauthPending(): boolean {
    return !!host.flow.get(OAUTH_STATE_KEY)
  }

  /** Au retour du fournisseur (`#/oauth?…`) : vérifie le nonce puis adopte la session, ou avance d'une étape (MFA, organisation à créer). */
  async function completeOAuth(query: Record<string, unknown>): Promise<LoginOutcome> {
    const text = (key: string) => (typeof query[key] === 'string' ? (query[key] as string) : '')
    const expected = host.flow.get(OAUTH_STATE_KEY)
    host.flow.set(OAUTH_STATE_KEY, null)
    // Un hôte STRICT (bureau : le retour est un lien profond, que tout programme de la machine peut invoquer) exige le nonce des deux
    // côtés : sans connexion en cours ici, ou sans `app_state` rendu, ce n'est pas notre retour. Le navigateur garde sa tolérance.
    if (host.oauth.strict && (!expected || text('app_state') !== expected)) return { status: 'error', message: t.login.oauthState }
    if (expected && text('app_state') && text('app_state') !== expected) return { status: 'error', message: t.login.oauthState }
    if (text('error')) return { status: 'error', message: t.login.oauthFailed }
    if (text('mfa_required') === 'true') {
      if (text('mfa_token')) {
        mfaToken.value = text('mfa_token')
        return { status: 'mfa' }
      }
      return { status: 'error', message: t.login.mfaRequired }
    }
    // Bureau : le retour n'a pas traversé la page — le processus l'a gardé sans l'ouvrir. Le nonce vient d'être
    // reconnu ci-dessus : c'est MAINTENANT, et pas avant, qu'on lui demande d'adopter.
    if (managed) {
      let reply
      try {
        reply = await managed.adoptCallback()
      } catch {
        return { status: 'error', message: t.login.oauthFailed }
      }
      const choices = decodeTenants(String((reply.body as Record<string, unknown>).tenants ?? ''))
      if (choices.length && !(reply.body as Record<string, unknown>).tenant_id) return { status: 'tenant', tenants: choices }
      if (!adoptManaged(reply.state)) return { status: 'error', message: t.login.oauthFailed }
      return String((reply.body as Record<string, unknown>).onboarding ?? '') === 'true' ? { status: 'onboarding' } : { status: 'ok' }
    }
    const body: LoginBody = { access_token: text('access_token'), refresh_token: text('refresh_token') }
    // Plusieurs organisations : le serveur ne choisit pas à la place de l'utilisateur (le refresh_token rendu représente la session ouverte).
    const choices = decodeTenants(text('tenants'))
    if (choices.length && !text('tenant_id')) {
      pendingRefresh.value = text('refresh_token') || null
      return { status: 'tenant', tenants: choices }
    }
    if (!adopt(body)) return { status: 'error', message: t.login.oauthFailed }
    return text('onboarding') === 'true' ? { status: 'onboarding' } : { status: 'ok' }
  }

  /** Les organisations dont ce compte est membre (`/tenants/`), pour le sélecteur de la barre latérale. */
  async function loadTenants(): Promise<void> {
    const url = authUrl(config.loginUrl, 'tenants')
    if (!url || !token.value) return
    try {
      const res = await transport.request({ method: 'GET', url: `${url}/`, headers: jsonHeaders(token.value) })
      const body = res.json
      if (res.status !== 200 || !Array.isArray(body)) return
      tenants.value = body
        .filter((x): x is { id: string; name?: unknown; slug?: unknown } => !!x && typeof x === 'object' && typeof (x as { id?: unknown }).id === 'string')
        .map((x) => ({ id: x.id, name: typeof x.name === 'string' ? x.name : typeof x.slug === 'string' ? x.slug : null }))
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
    login,
    selectTenant,
    verifyMfa,
    setupCreate,
    setupJoin,
    register,
    requestPasswordReset,
    resetPassword,
    fetchInvite,
    acceptInvite,
    oauthProviders,
    oauthAuthorizeUrl,
    oauthPending,
    completeOAuth,
    loadTenants,
    switchTenant,
    refresh,
    whenReady: () => Promise.all([managedReady, webReady]).then(() => undefined),
    start,
    logout,
    expire,
  }
})
