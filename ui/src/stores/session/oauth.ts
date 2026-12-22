/**
 * Se connecter par un fournisseur externe (OAuth) : la liste des boutons, l'aller vers le fournisseur, et son retour. Le retour est une
 * entrée NON FIABLE (une adresse que n'importe qui peut forger) : son nonce est reconnu avant que quoi que ce soit ne devienne une session.
 */
import { t } from '@/i18n'
import { authUrl } from '@/lib/config'
import type { ManagedSession } from '@/lib/host'
import { randomState } from '@/lib/nonce'
import { decodeTenants, failed, reach, type LoginOutcome } from './authcall'
import type { SignInDoor } from './signin'

/** Le nonce `app_state` d'une connexion OAuth en cours : vérifié au retour du fournisseur (contre un callback forgé). Propre à la fenêtre (`host.flow`). */
const OAUTH_STATE_KEY = 'xdt.desk.oauth'

/** Ce qu'un retour en erreur veut dire, quand le serveur le nomme. Renoncer chez le fournisseur n'est pas un échec : le message le dit. */
function reasonOf(error: string): string {
  if (error === 'oauth_account_exists') return t.login.oauthAccountExists
  if (error === 'oauth_cancelled') return t.login.oauthCancelled
  return t.login.oauthFailed
}

export function oauthCalls({ transport, config, host, pendingRefresh, mfaToken, adopt, adoptManaged }: SignInDoor) {
  const managed = host.managed ?? null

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

  /**
   * Où le fournisseur ramène vers une page du Desk (`/settings/~account`). `null` en bureau : son lien profond ne porte que la connexion.
   * C'est l'adresse de CETTE page, jamais celle de l'API : le nonce est dans le stockage de son origine, et un Desk monté ailleurs que
   * l'API (`mount_desk`) ne le retrouverait pas chez elle. Sans la requête de la page : xauth ajoute la sienne après le `#`.
   */
  function oauthReturnTo(route: string): string | null {
    const { origin, pathname } = globalThis.location
    return host.oauth.redirect ? null : `${origin}${pathname}#${route}`
  }

  /** L'URL d'autorisation d'un fournisseur, à ouvrir par le navigateur ; `null` si le serveur refuse la cible de retour. */
  async function oauthAuthorizeUrl(provider: string): Promise<string | null> {
    const url = authUrl(config.loginUrl, `oauth/${encodeURIComponent(provider)}/authorize`)
    if (!url) return null
    const state = randomState()
    host.flow.set(OAUTH_STATE_KEY, state)
    const query = `?redirect=${encodeURIComponent(host.oauth.redirect ?? oauthReturnTo('/oauth')!)}&app_state=${encodeURIComponent(state)}`
    const res = await reach(() => transport.request({ method: 'GET', url: `${url}${query}`, headers: { Accept: 'application/json' } }))
    if (res === 'offline') return null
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
    // Le nonce est exigé des deux côtés, partout : sans connexion en cours ici, ou sans `app_state` rendu, ce n'est pas notre retour. Un
    // lien fabriqué (`#/oauth?access_token=…`, ou un lien profond) ferait sinon travailler la personne dans le compte de quelqu'un d'autre.
    if (!expected || text('app_state') !== expected) return failed(t.login.oauthState)
    if (text('error')) return failed(reasonOf(text('error')))
    if (text('mfa_required') === 'true') {
      if (!text('mfa_token')) return failed(t.login.mfaRequired)
      mfaToken.value = text('mfa_token')
      return { status: 'mfa' }
    }
    // Bureau : le retour n'a pas traversé la page — le processus l'a gardé sans l'ouvrir. Le nonce vient d'être
    // reconnu ci-dessus : c'est MAINTENANT, et pas avant, qu'on lui demande d'adopter.
    if (managed) return adoptKeptCallback(managed)
    // Plusieurs organisations : le serveur ne choisit pas à la place de l'utilisateur (le refresh_token rendu représente la session ouverte).
    const choices = decodeTenants(text('tenants'))
    if (choices.length && !text('tenant_id')) {
      pendingRefresh.value = text('refresh_token') || null
      return { status: 'tenant', tenants: choices }
    }
    if (!adopt({ access_token: text('access_token'), refresh_token: text('refresh_token') })) return failed(t.login.oauthFailed)
    return text('onboarding') === 'true' ? { status: 'onboarding' } : { status: 'ok' }
  }

  /** Bureau : l'hôte adopte le retour qu'il a gardé. À n'appeler qu'une fois le nonce reconnu (`completeOAuth`). */
  async function adoptKeptCallback(keeper: ManagedSession): Promise<LoginOutcome> {
    let reply
    try {
      reply = await keeper.adoptCallback()
    } catch {
      return failed(t.login.oauthFailed)
    }
    const choices = decodeTenants(String(reply.body.tenants ?? ''))
    if (choices.length && !reply.body.tenant_id) return { status: 'tenant', tenants: choices }
    if (!adoptManaged(reply.state)) return failed(t.login.oauthFailed)
    return String(reply.body.onboarding ?? '') === 'true' ? { status: 'onboarding' } : { status: 'ok' }
  }

  return { oauthProviders, oauthReturnTo, oauthAuthorizeUrl, oauthPending, completeOAuth }
}
