/**
 * Le parcours de connexion : identifiants, puis au besoin organisation à choisir, code de double authentification, organisation à créer ou
 * à rejoindre. Il s'arrête où la session commence : des jetons définitifs passent par la `SignInDoor` du magasin, qui seul les garde et
 * les renouvelle (`stores/session.ts`). Le même parcours par un fournisseur externe est dans `./oauth.ts`.
 */
import type { Ref } from 'vue'
import { t } from '@/i18n'
import { authUrl } from '@/lib/config'
import type { DeskHost, ManagedSession, ManagedState } from '@/lib/host'
import type { Services } from '@/lib/services'
import { failed, jsonHeaders, reach, tenantChoice, textOrNull, type LoginBody, type LoginOutcome } from './authcall'

/** Ce que le magasin de session prête à la connexion : ses étapes en attente, et la porte par laquelle une réponse devient LA session. */
export interface SignInDoor extends Pick<Services, 'transport' | 'config'> {
  host: DeskHost
  /** Le jeton de renouvellement d'une connexion INCOMPLÈTE (organisation à choisir, à créer) : il ne remplace pas encore la session. */
  pendingRefresh: Ref<string | null>
  /** Le défi de double authentification en attente de son code. */
  mfaToken: Ref<string | null>
  /** Le jeton de la session ouverte : un compte connecté mais sans organisation s'en sert pour en créer ou en rejoindre une. */
  refreshToken: Readonly<Ref<string | null>>
  /** Navigateur : prend les jetons de la réponse. Faux si elle n'en porte pas. */
  adopt(body: LoginBody): boolean
  /** Bureau : prend l'état que l'hôte annonce (il a gardé les jetons). Vrai si la session est ouverte. */
  adoptManaged(state: ManagedState): boolean
}

/** Pourquoi le serveur refuse une connexion, d'après son statut ; `null` : il ne la refuse pas. */
function refusalOf(status: number): string | null {
  if (status === 401 || status === 400 || status === 422) return t.login.badCredentials
  if (status === 429) return t.login.tooMany
  return status === 200 ? null : t.login.refused
}

export function signInCalls({ transport, config, host, pendingRefresh, mfaToken, refreshToken, adopt, adoptManaged }: SignInDoor) {
  const managed = host.managed ?? null

  /**
   * Poster une authentification — la connexion ou l'une de ses étapes — par le chemin de CET hôte.
   *
   * Bureau : l'hôte le fait, garde les jetons et dit si la session s'est ouverte ; le corps rendu n'en contient aucun,
   * mais il porte tout ce qui dit l'étape suivante (organisation à choisir, double authentification, onboarding), et la
   * suite du code le lit comme avant. Navigateur : la requête part d'ici et `opened` reste faux — c'est `adopt` qui
   * tranche, plus bas, comme depuis toujours.
   */
  type Posted = { status: number; body: LoginBody; opened: boolean }
  function postAuth(url: string, payload: Record<string, unknown>, step?: Parameters<ManagedSession['step']>[0]): Promise<Posted | 'offline'> {
    return reach(async () => {
      if (managed) {
        const reply = step ? await managed.step(step, payload) : await managed.login(url, payload)
        return { status: reply.status, body: reply.body as LoginBody, opened: adoptManaged(reply.state) }
      }
      const res = await transport.request({ method: 'POST', url, headers: jsonHeaders(), body: payload })
      return { status: res.status, body: (res.json ?? {}) as LoginBody, opened: false }
    })
  }

  /** La session est-elle ouverte ? Sur bureau le processus l'a déjà décidé ; dans le navigateur, on adopte ici. */
  const opened = (posted: Posted): boolean => (managed ? posted.opened : adopt(posted.body))

  /**
   * Garde le défi de double authentification que la réponse porte ; faux si elle n'en porte pas. Bureau : le défi reste dans le
   * processus, `mfaToken` n'est qu'un marqueur pour ouvrir l'écran.
   */
  function keepChallenge(body: LoginBody): boolean {
    const challenge = managed ? 'host' : textOrNull(body.mfa_token)
    if (!challenge) return false
    mfaToken.value = challenge
    return true
  }

  /** La session est ouverte. Compte sans organisation : son jeton d'accès est valide (sans tenant) et sert à en créer ou en rejoindre une. */
  const entered = (body: LoginBody): LoginOutcome => (body.onboarding_required ? { status: 'onboarding' } : { status: 'ok' })

  /** `identifier` : une adresse e-mail OU un nom d'utilisateur. Ce qui contient « @ » est une adresse (un nom n'en contient jamais) ; xauth tranche de la même façon. */
  async function login(identifier: string, password: string, tenantId?: string): Promise<LoginOutcome> {
    const typed = identifier.trim()
    if (!config.loginUrl) return failed(t.login.unreachable)
    const posted = await postAuth(config.loginUrl, { ...(typed.includes('@') ? { email: typed } : { username: typed }), password, ...(tenantId ? { tenant_id: tenantId } : {}) })
    if (posted === 'offline') return failed(t.login.unreachable)
    const { body } = posted
    const refusal = refusalOf(posted.status)
    if (refusal) return failed(refusal)
    // Compte créé pour lui avec un mot de passe provisoire : AUCUN jeton n'est rendu (rien à adopter), seulement de quoi choisir le sien.
    // Jugé avant tout le reste : sans ce cas, la réponse sans jeton passait pour un refus et l'employé ne pouvait jamais entrer.
    if (body.password_change_required) {
      const change = textOrNull(body.password_change_token)
      return change ? { status: 'password', token: change } : failed(t.login.refused)
    }
    // Plusieurs organisations : le serveur a DÉJÀ ouvert la session (le refresh_token rendu la représente) ; on choisit, on ne refait pas un login.
    const choices = (body.tenants ?? []).filter((x) => typeof x.id === 'string')
    if (!body.tenant_id && choices.length) {
      // Bureau : le jeton qui représente cette connexion reste dans le processus (il l'a mis en attente).
      if (!managed) pendingRefresh.value = textOrNull(body.refresh_token)
      return { status: 'tenant', tenants: choices.map(tenantChoice) }
    }
    if (body.mfa_required) return keepChallenge(body) ? { status: 'mfa' } : failed(t.login.mfaRequired)
    if (!opened(posted)) return failed(t.login.refused)
    return entered(body)
  }

  /** Échange le jeton de la connexion en cours contre une session dans l'organisation choisie (`/select-tenant`), sans redemander l'identité. */
  async function selectTenant(tenantId: string): Promise<LoginOutcome> {
    const url = authUrl(config.loginUrl, 'select-tenant')
    // Bureau : le jeton attendu est dans le processus, il n'y a rien à tenir ici.
    const used = managed ? 'host' : pendingRefresh.value
    if (!url || !used) return failed(t.login.noTenant)
    const posted = await postAuth(url, { refresh_token: used, tenant_id: tenantId }, 'select-tenant')
    if (posted === 'offline') return failed(t.login.unreachable)
    if (posted.body.mfa_required && keepChallenge(posted.body)) return { status: 'mfa' }
    if (posted.status === 200 && opened(posted)) return { status: 'ok' }
    return failed(t.login.badCredentials)
  }

  /** Deuxième étape de la double authentification : code TOTP -> jetons définitifs. Un compte sans organisation passe aussi par ici. */
  async function verifyMfa(code: string): Promise<LoginOutcome> {
    const url = authUrl(config.loginUrl, 'auth/verify-mfa')
    const challenge = mfaToken.value
    if (!url || !challenge) return failed(t.login.mfaInvalid)
    const posted = await postAuth(url, { mfa_token: challenge, code }, 'verify-mfa')
    if (posted === 'offline') return failed(t.login.unreachable)
    if (posted.status === 200 && opened(posted)) return entered(posted.body)
    return failed(t.login.mfaInvalid)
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
    if (!url || !used) return failed(t.login.noTenant)
    const posted = await postAuth(url, { refresh_token: used, ...fields }, step === 'create' ? 'setup-create' : 'setup-join')
    if (posted === 'offline') return failed(t.login.unreachable)
    if (posted.status === 200 && opened(posted)) return { status: 'ok' }
    return failed(t.login.refused)
  }

  return { login, selectTenant, verifyMfa, setupCreate, setupJoin }
}
