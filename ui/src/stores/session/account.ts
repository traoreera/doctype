/**
 * Les gestes de compte qui ne changent PAS la session : s'inscrire, retrouver son mot de passe, lire et accepter une invitation.
 * Aucun ne rend de jeton ; l'utilisateur se connecte ensuite, ou l'est déjà (`identity`, pour accepter une invitation).
 */
import { t } from '@/i18n'
import { authUrl } from '@/lib/config'
import type { Services } from '@/lib/services'
import type { HttpResponse } from '@/lib/transport'
import { detailOf, failed, jsonHeaders, reach, type InviteInfo, type SimpleOutcome } from './authcall'

export function accountCalls({ transport, config }: Pick<Services, 'transport' | 'config'>, identity: () => { token: string | null; sub: string }) {
  /** `offline` aussi quand le Desk n'a pas d'adresse de connexion : pour l'écran, le serveur est injoignable dans les deux cas. */
  async function post(action: string, body: Record<string, unknown>, bearer?: string | null): Promise<HttpResponse | 'offline'> {
    const url = authUrl(config.loginUrl, action)
    if (!url) return 'offline'
    return reach(() => transport.request({ method: 'POST', url, headers: jsonHeaders(bearer), body }))
  }

  /** Inscription (xauth `/register`) : crée le compte SANS organisation ; l'utilisateur se connecte ensuite, puis crée/rejoint une organisation. */
  async function register(email: string, password: string, username?: string): Promise<SimpleOutcome> {
    const res = await post('register', { email, password, ...(username?.trim() ? { username: username.trim() } : {}) })
    if (res === 'offline') return failed(t.login.unreachable)
    if (res.status === 201) return { status: 'ok' }
    if (res.status === 429) return failed(t.login.tooMany)
    return failed(detailOf(res.json) ?? t.login.registerFailed)
  }

  /** Demande d'un lien de réinitialisation (`/password/forgot`) : le serveur répond toujours la même chose (pas d'énumération des adresses). */
  async function requestPasswordReset(email: string): Promise<SimpleOutcome> {
    const res = await post('password/forgot', { email })
    if (res === 'offline') return failed(t.login.unreachable)
    if (res.status === 202 || res.status === 200) return { status: 'ok' }
    if (res.status === 429) return failed(t.login.tooMany)
    return failed(detailOf(res.json) ?? t.login.resetRequestFailed)
  }

  /** Réinitialisation (`/password/reset`) avec le jeton reçu par e-mail (lien vers `#/reset?token=…`). */
  async function resetPassword(resetToken: string, newPassword: string): Promise<SimpleOutcome> {
    const res = await post('password/reset', { token: resetToken, new_password: newPassword })
    if (res === 'offline') return failed(t.login.unreachable)
    if (res.status === 200) return { status: 'ok' }
    return failed(detailOf(res.json) ?? t.login.resetFailed)
  }

  /** Détails d'une invitation AVANT acceptation (route publique) : de quelle organisation, pour quelle adresse. */
  async function fetchInvite(inviteToken: string): Promise<InviteInfo | null> {
    const url = authUrl(config.loginUrl, `invites/token/${encodeURIComponent(inviteToken)}`)
    if (!url) return null
    const res = await reach(() => transport.request({ method: 'GET', url, headers: { Accept: 'application/json' } }))
    if (res === 'offline' || res.status !== 200) return null
    const body = res.json as { email?: unknown; tenant_name?: unknown } | null
    return {
      email: typeof body?.email === 'string' ? body.email : null,
      tenantName: typeof body?.tenant_name === 'string' ? body.tenant_name : null,
    }
  }

  /** Accepte une invitation (`/invites/accept`) : il faut être connecté (le jeton porte l'identité qui rejoint l'organisation). */
  async function acceptInvite(inviteToken: string): Promise<SimpleOutcome> {
    const { token, sub } = identity()
    // xauth exige `user_id` dans le corps (`AcceptInviteRequest`), alors qu'il prend l'identité dans le jeton : sans lui, 422 à
    // chaque acceptation. On envoie celle de la session, la seule qu'il accepte de toute façon.
    const res = await post('invites/accept', { token: inviteToken, user_id: sub }, token)
    if (res === 'offline') return failed(t.login.unreachable)
    if (res.status === 200) return { status: 'ok' }
    return failed(detailOf(res.json) ?? t.login.inviteFailed)
  }

  return { register, requestPasswordReset, resetPassword, fetchInvite, acceptInvite }
}
