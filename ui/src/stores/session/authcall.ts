/**
 * Un appel à l'authentification (xauth) : ses en-têtes, ce qu'il répond, et ce qu'un écran en retient. Rien ici ne connaît la session :
 * les jetons d'une réponse ne deviennent ceux du Desk que par le magasin (`stores/session.ts`).
 */
import { NetworkError } from '@/lib/transport'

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

/** Le corps d'une réponse de connexion, d'étape ou de renouvellement. Tout y est `unknown` : on ne croit rien du serveur sans le vérifier. */
export interface LoginBody {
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

export const failed = (message: string): { status: 'error'; message: string } => ({ status: 'error', message })

/** Une valeur du serveur quand c'est un texte NON VIDE, `null` sinon : un jeton vide n'en est pas un. */
export const textOrNull = (value: unknown): string | null => (typeof value === 'string' && value ? value : null)

/** Envoie, et rend `offline` quand le serveur ne répond pas ; tout autre échec est un défaut, et remonte. */
export async function reach<T>(send: () => Promise<T>): Promise<T | 'offline'> {
  try {
    return await send()
  } catch (e) {
    if (e instanceof NetworkError) return 'offline'
    throw e
  }
}

/** En-têtes d'un appel d'authentification ; `Authorization` seulement quand un jeton est fourni (`accept`, annuaire). */
export function jsonHeaders(bearer?: string | null): Record<string, string> {
  const headers: Record<string, string> = { Accept: 'application/json', 'Content-Type': 'application/json' }
  if (bearer) headers.Authorization = `Bearer ${bearer}`
  return headers
}

/** Le `detail` d'une erreur FastAPI, quand c'en est un (jamais une trace). */
export function detailOf(json: unknown): string | null {
  if (json && typeof json === 'object' && 'detail' in json) {
    const detail = (json as { detail?: unknown }).detail
    if (typeof detail === 'string' && detail.trim()) return detail
  }
  return null
}

/** Une organisation à proposer : son nom, à défaut son identifiant court (`slug`). */
export function tenantChoice(x: { id?: unknown; name?: unknown; slug?: unknown }): TenantChoice {
  return { id: String(x.id), name: typeof x.name === 'string' ? x.name : typeof x.slug === 'string' ? x.slug : null }
}

/** Une liste d'organisations telle que le serveur la rend ; ce qui n'a pas d'identifiant est ignoré. */
export function tenantChoices(raw: unknown[]): TenantChoice[] {
  return raw.filter((x): x is Record<string, unknown> => !!x && typeof x === 'object' && typeof (x as { id?: unknown }).id === 'string').map(tenantChoice)
}

/** Les organisations qu'un retour OAuth transporte en base64 (`tenants`) ; une valeur illisible ne propose rien. */
export function decodeTenants(encoded: string): TenantChoice[] {
  if (!encoded) return []
  try {
    const raw: unknown = JSON.parse(atob(encoded))
    return Array.isArray(raw) ? tenantChoices(raw) : []
  } catch {
    return []
  }
}
