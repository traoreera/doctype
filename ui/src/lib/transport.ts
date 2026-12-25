/**
 * Couche de transport : la SEULE chose qui touche le réseau.
 *
 * Le Desk tourne aujourd'hui dans un navigateur (`fetch`) et pourra tourner demain dans une application Tauri, où les
 * appels réseau passent par des commandes Rust (voir erp-Orchestra) plutôt que par `fetch`. Tout le reste du code
 * dépend de cette interface, jamais de `fetch` : le portage consistera à fournir un autre `Transport`.
 */

export type HttpMethod = 'GET' | 'POST' | 'PUT' | 'PATCH' | 'DELETE'

export interface HttpRequest {
  method: HttpMethod
  url: string
  headers: Record<string, string>
  body?: unknown
  signal?: AbortSignal
  /**
   * Attendre des OCTETS et non du JSON (le PDF d'un document, `api.printPdf`).
   *
   * Pourquoi dans le contrat de transport plutôt qu'un `fetch` direct : parce que ce contrat est la seule chose
   * qui touche le réseau, et qu'un portage Tauri doit pouvoir servir ce cas aussi. L'autre voie aurait été une
   * URL signée publique, comme pour les fichiers — mais une URL publique qui RESTITUE un document rendu est une
   * surface bien plus grande qu'un champ de plus ici (process/impression.md §6 : rien n'est public).
   *
   * Un échec reste du JSON : le serveur répond une erreur ordinaire, et `bytes` n'est pas rempli.
   */
  binary?: true
  /** Envoie les cookies (refresh HttpOnly) ; requis pour la session web. */
  credentials?: RequestCredentials
}

export interface HttpResponse {
  status: number
  /** Le corps décodé en JSON, ou `null` s'il est vide ou n'est pas du JSON. */
  json: unknown
  /** Le corps en octets, seulement pour une requête `binary` qui a réussi. */
  bytes?: Uint8Array
  /** Le type de contenu annoncé par le serveur, pour une requête `binary`. */
  contentType?: string
  /** Le `Content-Disposition` annoncé par le serveur : il porte le nom de fichier à proposer. */
  disposition?: string
  /** L'autorisation CORS annoncée par le serveur, utile au diagnostic des imports ES distants. */
  accessControlAllowOrigin?: string | null
}

export interface Transport {
  request(req: HttpRequest): Promise<HttpResponse>
  /**
   * Une réponse qui DURE (le flux SSE d'xpulse, `lib/realtime.ts`) : `onText` reçoit chaque morceau décodé tel qu'il arrive, et la promesse
   * se résout sur le statut quand le serveur ferme (ou rejette sur `AbortError` quand `signal` l'interrompt).
   *
   * Pourquoi pas `EventSource` : il ne sait pas envoyer d'en-tête, il faudrait mettre le jeton dans l'URL (journalisée partout, et xauth
   * le signale comme non sûr). Facultative : un transport qui ne la fournit pas laisse simplement le Desk sans temps réel.
   *
   * `onOpen` est appelé UNE fois quand le serveur a accepté le flux (réponse 2xx, corps ouvert), avant tout texte, jamais sur un refus.
   * Un flux où rien ne passe est ouvert quand même : c'est ce moment-là que `lib/realtime.ts` attend pour dire aux pages de se relire
   * après une coupure. Un transport qui ne l'appelle pas reste valable (le premier texte reçu en tient lieu).
   */
  stream?(req: HttpRequest, onText: (text: string) => void, onOpen?: () => void): Promise<{ status: number }>
}

/** Le serveur n'a pas répondu (réseau coupé, DNS, CORS…) : distinct d'une réponse d'erreur. */
export class NetworkError extends Error {
  constructor(message: string, readonly cause?: unknown) {
    super(message)
    this.name = 'NetworkError'
  }
}

export class FetchTransport implements Transport {
  constructor(private readonly fetchImpl: typeof fetch = (...a) => fetch(...a)) {}

  async request(req: HttpRequest): Promise<HttpResponse> {
    const init: RequestInit = { method: req.method, headers: req.headers, signal: req.signal ?? null, credentials: req.credentials }
    // Un formulaire multipart (téléversement) part tel quel : le navigateur pose lui-même l'en-tête avec sa frontière.
    if (req.body !== undefined) init.body = typeof FormData !== 'undefined' && req.body instanceof FormData ? req.body : JSON.stringify(req.body)
    let res: Response
    try {
      res = await this.fetchImpl(req.url, init)
    } catch (e) {
      if (e instanceof DOMException && e.name === 'AbortError') throw e
      throw new NetworkError('Le serveur est injoignable', e)
    }
    // Une réponse binaire ATTENDUE et réussie se lit en octets ; un échec revient toujours en JSON (le serveur
    // répond une erreur ordinaire), donc on ne lit les octets que sur un succès.
    if (req.binary && res.ok) {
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
  }

  async stream(req: HttpRequest, onText: (text: string) => void, onOpen?: () => void): Promise<{ status: number }> {
    let res: Response
    try {
      res = await this.fetchImpl(req.url, { method: req.method, headers: req.headers, signal: req.signal ?? null, credentials: req.credentials })
    } catch (e) {
      if (e instanceof DOMException && e.name === 'AbortError') throw e
      throw new NetworkError('Le serveur est injoignable', e)
    }
    if (!res.ok || !res.body) return { status: res.status }
    onOpen?.()
    const reader = res.body.getReader()
    const decoder = new TextDecoder()
    for (;;) {
      const { done, value } = await reader.read()
      if (done) break
      const text = decoder.decode(value, { stream: true })
      if (text) onText(text)
    }
    const tail = decoder.decode()
    if (tail) onText(tail)
    return { status: res.status }
  }
}
