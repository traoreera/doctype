/**
 * Le transport NATIF de l'application de bureau : JSON et multipart passent par `api_request` (Rust/reqwest), qui prend le jeton dans le
 * coffre ; le plugin HTTP de Tauri ne sert que les flux SSE (ou le transport direct sans pont de processus). Jamais le `fetch` de la WebView.
 *
 * Pourquoi pas le `fetch` de la WebView : la page d'une application Tauri vit sur `tauri://localhost` (ou `http://tauri.localhost`
 * sous Windows), une AUTRE origine que le serveur. Chaque appel serait soumis à CORS (que le serveur n'ouvre pas pour une origine
 * d'application) et à la CSP de la page. `api_request` revérifie côté Rust la liste d'origines ci-dessous ; les appels directs au plugin
 * HTTP sont en plus bornés par les capacités (`src-tauri/capabilities/`).
 *
 * Ce module ne dépend PAS de `@tauri-apps/*` : il reçoit son `NativeFetch` (`desktop/tauri.ts` lui donne celui du plugin, les tests un
 * faux). Ce qu'il doit à un transport natif, et que `FetchTransport` n'a pas à faire :
 *
 * - **refuser ce qui sort du serveur configuré** (`TransportRefusal`, qui nomme l'origine) avant tout appel ;
 * - **traduire l'annulation** : le plugin rejette avec `Error('Request cancelled')`, le Desk attend un `AbortError` (`lib/realtime.ts`,
 *   les flux annulés) — sans cela une saisie rapide afficherait « serveur injoignable » ;
 * - **nommer une lecture interrompue** : un corps coupé en route est une panne de réseau, pas une exception anonyme.
 *
 * Le reste est la même sémantique que le transport web, vérifiée par les MÊMES cas (`tests/transport-contract.spec.ts`).
 */
import { NetworkError, type HttpRequest, type HttpResponse, type Transport } from '@/lib/transport'

/** Ce que le transport lit d'une réponse : le sous-ensemble de `Response` que le plugin HTTP de Tauri fournit. */
export interface NativeResponse {
  status: number
  headers: { get(name: string): string | null }
  text(): Promise<string>
  arrayBuffer(): Promise<ArrayBuffer>
  body: ReadableStream<Uint8Array> | null
}

export interface NativeInit {
  method: string
  headers: Record<string, string>
  /** Du JSON déjà sérialisé, ou un multipart envoyé directement quand aucun `api_request` du processus n'est fourni. */
  body?: string | FormData
  signal?: AbortSignal
}

export type NativeFetch = (url: string, init: NativeInit) => Promise<NativeResponse>

/** Une requête confiée au PROCESSUS : il y pose l'en-tête `Authorization` depuis le trousseau, la page ne l'écrit plus. */
export interface ApiCall {
  method: string
  url: string
  headers: Record<string, string>
  /** Le corps JSON déjà sérialisé. Les fichiers voyagent séparément dans `upload`. */
  body?: string
  /** Un téléversement en un seul champ `file`, construit par Rust en multipart après avoir posé le jeton du coffre. */
  upload?: { filename: string; content_type: string; content_base64: string }
}

export interface ApiReply {
  status: number
  headers: Record<string, string>
  /** Le corps en base64 : une réponse d'API est du texte, un PDF est des octets, et l'IPC ne porte que du JSON. */
  body: string
}

export type ApiSend = (call: ApiCall) => Promise<ApiReply>

/** base64 -> octets. L'IPC de Tauri ne porte que du JSON ; le corps voyage donc encodé. */
function decodeBytes(encoded: string): Uint8Array {
  const binary = atob(encoded)
  const out = new Uint8Array(binary.length)
  for (let i = 0; i < binary.length; i++) out[i] = binary.charCodeAt(i)
  return out
}

/** Octets -> base64 compact pour l'IPC JSON (un tableau de nombres multiplie fortement la taille des gros fichiers). */
function encodeBytes(bytes: Uint8Array): string {
  let binary = ''
  for (let offset = 0; offset < bytes.length; offset += 0x8000) {
    binary += String.fromCharCode(...bytes.subarray(offset, offset + 0x8000))
  }
  return btoa(binary)
}

/** La requête n'est pas partie : son adresse n'est pas celle du serveur configuré. Une `NetworkError`, pour que chaque écran sache déjà la dire. */
export class TransportRefusal extends NetworkError {
  constructor(message: string) {
    super(message)
    this.name = 'TransportRefusal'
  }
}

const abortError = (): DOMException => new DOMException("La requête a été annulée", 'AbortError')

export class NativeTransport implements Transport {
  private readonly origins: ReadonlySet<string>

  /**
   * `origins` : les origines http(s) que l'application a le droit de joindre (son serveur, et celui de la connexion s'il
   * diffère). `api` : la commande du processus qui porte l'en-tête `Authorization` depuis le trousseau. Quand elle est
   * fournie, les requêtes ORDINAIRES passent par elle et le jeton ne traverse plus la page.
   */
  constructor(
    private readonly native: NativeFetch,
    origins: Iterable<string>,
    private readonly api: ApiSend | null = null,
  ) {
    this.origins = new Set(origins)
  }

  /** Le flux SSE reste sur le plugin, car `api_request` rend un corps complet plutôt qu'un flux. */
  private viaProcess(req: HttpRequest): boolean {
    return this.api !== null
  }

  /** Une adresse absolue, http(s), sur une origine configurée — sinon un refus qui dit laquelle. */
  private check(raw: string): string {
    let url: URL
    try {
      url = new URL(raw)
    } catch {
      throw new TransportRefusal(`Adresse refusée : « ${raw} » n'est pas une adresse absolue (l'application de bureau n'a pas d'origine à laquelle la rapporter)`)
    }
    if (url.protocol !== 'https:' && url.protocol !== 'http:') throw new TransportRefusal(`Adresse refusée : le schéma « ${url.protocol} » n'est pas du réseau`)
    if (!this.origins.has(url.origin)) throw new TransportRefusal(`Adresse refusée : ${url.origin} n'est pas le serveur configuré pour cette application`)
    return url.toString()
  }

  /** Une erreur du plugin, dite dans les termes du contrat : annulation demandée → `AbortError` ; sinon le serveur n'a pas répondu. */
  private failure(req: HttpRequest, e: unknown, message: string): Error {
    if (req.signal?.aborted || (e instanceof DOMException && e.name === 'AbortError')) return abortError()
    return new NetworkError(message, e)
  }

  private async send(req: HttpRequest, withBody: boolean): Promise<NativeResponse> {
    const url = this.check(req.url)
    if (req.signal?.aborted) throw abortError()
    const init: NativeInit = { method: req.method, headers: req.headers }
    if (req.signal) init.signal = req.signal
    if (withBody && req.body !== undefined) init.body = typeof FormData !== 'undefined' && req.body instanceof FormData ? req.body : JSON.stringify(req.body)
    try {
      return await this.native(url, init)
    } catch (e) {
      throw this.failure(req, e, 'Le serveur est injoignable')
    }
  }

  async request(req: HttpRequest): Promise<HttpResponse> {
    if (this.viaProcess(req)) return this.throughProcess(req)
    const res = await this.send(req, true)
    const ok = res.status >= 200 && res.status < 300
    try {
      // Une réponse binaire ATTENDUE et réussie se lit en octets ; un échec revient toujours en JSON (comme le transport web).
      if (req.binary && ok) {
        const buffer = await res.arrayBuffer()
        return {
          status: res.status,
          json: null,
          bytes: new Uint8Array(buffer),
          contentType: res.headers.get('Content-Type') ?? '',
          disposition: res.headers.get('Content-Disposition') ?? '',
          accessControlAllowOrigin: res.headers.get('Access-Control-Allow-Origin'),
        }
      }
      const text = await res.text()
      let json: unknown = null
      if (text) {
        try {
          json = JSON.parse(text)
        } catch {
          json = null
        }
      }
      return { status: res.status, json }
    } catch (e) {
      throw this.failure(req, e, 'La réponse du serveur a été interrompue')
    }
  }

  /** Par le PROCESSUS : il pose le jeton, rend statut, en-têtes et corps. Même sémantique que le chemin plugin. */
  private async throughProcess(req: HttpRequest): Promise<HttpResponse> {
    const url = this.check(req.url)
    if (req.signal?.aborted) throw abortError()
    const call: ApiCall = { method: req.method, url, headers: { ...req.headers } }
    if (typeof FormData !== 'undefined' && req.body instanceof FormData) {
      const entries = Array.from(req.body.entries())
      const [field, value] = entries[0] ?? []
      if (entries.length !== 1 || field !== 'file' || !(value instanceof File)) {
        throw new TransportRefusal('Téléversement refusé : un seul fichier est attendu')
      }
      call.upload = {
        filename: value.name,
        content_type: value.type,
        content_base64: encodeBytes(new Uint8Array(await value.arrayBuffer())),
      }
    } else if (req.body !== undefined) {
      call.body = JSON.stringify(req.body)
    }
    if (req.signal?.aborted) throw abortError()
    let reply: ApiReply
    try {
      reply = await this.api!(call)
    } catch (e) {
      throw this.failure(req, e, 'Le serveur est injoignable')
    }
    if (req.signal?.aborted) throw abortError()
    const ok = reply.status >= 200 && reply.status < 300
    const header = (name: string) => reply.headers[Object.keys(reply.headers).find((k) => k.toLowerCase() === name) ?? ''] ?? ''
    // Une réponse binaire ATTENDUE et réussie se lit en octets ; un échec revient toujours en JSON (comme ailleurs).
    if (req.binary && ok) {
      return {
        status: reply.status,
        json: null,
        bytes: decodeBytes(reply.body),
        contentType: header('content-type'),
        disposition: header('content-disposition'),
        accessControlAllowOrigin: header('access-control-allow-origin') || null,
      }
    }
    const text = new TextDecoder().decode(decodeBytes(reply.body))
    let json: unknown = null
    if (text) {
      try {
        json = JSON.parse(text)
      } catch {
        json = null
      }
    }
    return { status: reply.status, json }
  }

  async stream(req: HttpRequest, onText: (text: string) => void, onOpen?: () => void): Promise<{ status: number }> {
    const res = await this.send(req, false)
    if (res.status < 200 || res.status >= 300 || !res.body) return { status: res.status }
    onOpen?.()
    const reader = res.body.getReader()
    const decoder = new TextDecoder()
    try {
      for (;;) {
        const { done, value } = await reader.read()
        if (done) break
        const text = decoder.decode(value, { stream: true })
        if (text) onText(text)
      }
    } catch (e) {
      throw this.failure(req, e, 'Le flux du serveur a été interrompu')
    }
    // Une fin « propre » sous un signal levé reste une annulation, pas une fermeture par le serveur : `lib/realtime.ts` se
    // reconnecterait à tort si on lui rendait un statut.
    if (req.signal?.aborted) throw abortError()
    const tail = decoder.decode()
    if (tail) onText(tail)
    return { status: res.status }
  }
}
