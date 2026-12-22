import { language } from '@/i18n'
import type { HttpMethod, HttpResponse, Transport } from '../transport'
import { normalizeError } from './errors'

export interface ClientContext {
  /** Racine de l'API de xcore-doctype, sans barre finale (ex. `/app/xcore-doctype`). */
  baseUrl: string
  token: string | null
  tenant: string | null
}

/**
 * Une requête AUTHENTIFIÉE vers une racine d'API : jeton, organisation, langue, erreurs normalisées, et un seul renouvellement sur un 401.
 * Rien d'un domaine ici : les documents sont dans `ApiClient` (`lib/api.ts`), les routes d'un plugin dans `PluginClient` (`./plugin.ts`).
 */
export class AuthenticatedClient {
  constructor(
    private readonly transport: Transport,
    private readonly context: () => ClientContext,
    /** Appelé sur un 401. Vrai : la session s'est renouvelée, la requête est rejouée UNE fois avec le nouveau jeton. */
    private readonly onUnauthorized: () => boolean | Promise<boolean> | void = () => false,
  ) {}

  protected async call<T>(method: HttpMethod, path: string, opts: { params?: URLSearchParams; body?: unknown; retried?: boolean } = {}): Promise<T> {
    const { baseUrl, token, tenant } = this.context()
    const query = opts.params && [...opts.params.keys()].length ? `?${opts.params.toString()}` : ''
    const headers: Record<string, string> = { Accept: 'application/json' }
    if (token) headers.Authorization = `Bearer ${token}`
    if (tenant) headers['X-Tenant-ID'] = tenant
    headers['Accept-Language'] = language // les libellés des types (`/meta`, espaces) dans la langue de la page
    if (opts.body !== undefined && !(typeof FormData !== 'undefined' && opts.body instanceof FormData)) headers['Content-Type'] = 'application/json'
    const res: HttpResponse = await this.transport.request({
      method,
      url: `${baseUrl}${path}${query}`,
      headers,
      ...(opts.body !== undefined ? { body: opts.body } : {}),
    })
    if (res.status >= 200 && res.status < 300) return res.json as T
    const err = normalizeError(res.status, res.json)
    if (res.status === 401) {
      // Jeton périmé : on tente de le renouveler (une seule fois, sinon une session révoquée bouclerait) avant d'abandonner.
      if ((await this.onUnauthorized()) === true && !opts.retried) return this.call(method, path, { ...opts, retried: true })
    }
    throw err
  }

  /** Comme `call`, mais la réponse est un FICHIER (le PDF d'un document). Un échec reste une erreur JSON ordinaire. */
  protected async bytes(
    method: HttpMethod,
    path: string,
    opts: { params?: URLSearchParams; body?: unknown; retried?: boolean } = {},
  ): Promise<{ bytes: Uint8Array; contentType: string; disposition: string }> {
    const { baseUrl, token, tenant } = this.context()
    const query = opts.params && [...opts.params.keys()].length ? `?${opts.params.toString()}` : ''
    const headers: Record<string, string> = { Accept: '*/*' }
    if (opts.body !== undefined) headers['Content-Type'] = 'application/json'
    if (token) headers.Authorization = `Bearer ${token}`
    if (tenant) headers['X-Tenant-ID'] = tenant
    headers['Accept-Language'] = language // les libellés des types (`/meta`, espaces) dans la langue de la page
    const res = await this.transport.request({ method, url: `${baseUrl}${path}${query}`, headers, binary: true, ...(opts.body !== undefined ? { body: opts.body } : {}) })
    if (res.status >= 200 && res.status < 300 && res.bytes) {
      return { bytes: res.bytes, contentType: res.contentType ?? '', disposition: res.disposition ?? '' }
    }
    const err = normalizeError(res.status, res.json)
    if (res.status === 401 && (await this.onUnauthorized()) === true && !opts.retried) {
      return this.bytes(method, path, { ...opts, retried: true })
    }
    throw err
  }
}

/**
 * Le nom de fichier que le serveur propose (`Content-Disposition`). On lit `filename*` (RFC 5987, encodé en
 * pourcents) avant `filename`, qui est la version ASCII dégradée : un nom accentué doit arriver intact.
 */
export function filenameFromDisposition(disposition: string): string | null {
  const utf8 = /filename\*\s*=\s*UTF-8''([^;]+)/i.exec(disposition)
  if (utf8) {
    try {
      return decodeURIComponent(utf8[1]!.trim()) || null
    } catch {
      /* un encodage abîmé : on retombe sur le nom ASCII */
    }
  }
  const ascii = /filename\s*=\s*"([^"]*)"/i.exec(disposition) ?? /filename\s*=\s*([^;]+)/i.exec(disposition)
  return ascii ? ascii[1]!.trim() || null : null
}
