/**
 * L'HÔTE du Desk : tout ce que l'application demande à ce qui l'héberge, en dehors du réseau (`lib/transport.ts`).
 *
 * Le Desk tourne dans un navigateur (`browserHost()`, le comportement de toujours) ou dans une application de bureau Tauri
 * (`desktop/host.ts`). Ce contrat dit ce qui change de l'un à l'autre, et RIEN d'autre : où vivent les jetons, comment les fenêtres
 * d'une même session se parlent, comment on sort vers une page externe (paiement, fournisseur d'identité), comment on enregistre un
 * fichier. Un écran ne touche jamais `sessionStorage`, `location.assign` ou un `<a download>` fabriqué : il passe par ici, et le portage
 * consiste à fournir un autre hôte (`createDesk(transport, config, host)`).
 *
 * Ce qui reste volontairement HORS du contrat : les commodités de l'appareil gardées en `localStorage` (thème, récents, vue choisie,
 * colonnes, positions d'un graphe) — rien de secret, et une WebView les garde comme un navigateur ; le presse-papiers ; l'impression
 * d'un aperçu (`window.print` dans l'iframe de `PrintDialog`). Voir l'inventaire dans `docs/desktop.md`.
 */
import { inject } from 'vue'
import { downloadBytes, downloadText, downloadUrl } from './download'
import { SERVICES } from './services'
import { browserTabSync, type TabSync } from './tabsync'

/** Un petit stockage de chaînes, SYNCHRONE (le magasin de session lit ses jetons à sa création). `null` efface. */
export interface KeyValue {
  get(key: string): string | null
  set(key: string, value: string | null): void
  /**
   * Prévenu quand une AUTRE fenêtre a changé ce stockage (jamais pour ses propres écritures). Absent dans le navigateur : le
   * `sessionStorage` d'un onglet n'appartient qu'à lui. Présent en bureau, où toutes les fenêtres partagent le même coffre.
   */
  subscribe?(handler: () => void): () => void
}

/**
 * Ce qu'un hôte peut ne PAS savoir faire. Vocabulaire fermé : une capacité absente est nommée ici avec sa raison (`unavailable`),
 * le Desk la désactive et l'annonce — il ne tente pas, il n'échoue pas en silence.
 *
 * - `extensions` : charger les modules JavaScript des plugins (D28) — `import()` d'une autre origine, donc CSP et CORS.
 * - `realtime` : le flux SSE d'xpulse par `Transport.stream`.
 * - `windows` : ouvrir une page du Desk dans une autre fenêtre (le « nouvel onglet » du navigateur).
 */
export const HOST_CAPABILITIES = ['extensions', 'realtime', 'windows'] as const
export type HostCapability = (typeof HOST_CAPABILITIES)[number]

/** L'utilisateur a choisi où enregistrer, ou a refermé le dialogue. Un échec d'écriture lève. */
export type SaveOutcome = 'saved' | 'cancelled'

/** Ce que le Desk sait d'une session que l'HÔTE tient à sa place. Jamais un jeton : seulement de quoi afficher et dater. */
export interface ManagedState {
  authenticated: boolean
  /** Claims autorisés pour l'identité xauth et le renouvellement (`sub`, e-mail, tenant, `exp`), ou `null`. */
  claims: Record<string, unknown> | null
  /** La session survivra-t-elle à la fermeture ? Faux : pas de trousseau sur cette machine, et le Desk le dit. */
  persistent: boolean
  /** Le serveur a-t-il donné de quoi renouveler ? */
  renewable: boolean
}

/** Ce qu'une connexion rend quand l'hôte la conduit : le parcours reste à la page, les jetons restent chez l'hôte. */
export interface ManagedLogin {
  status: number
  /** Le corps de la réponse, SANS aucun jeton : la page y lit ce qui reste à faire (organisation, MFA, onboarding). */
  body: Record<string, unknown>
  state: ManagedState
}

/**
 * Un hôte qui tient la SESSION lui-même, et à qui la page ne demande jamais de jeton (bureau : le trousseau de l'OS,
 * l'en-tête `Authorization` posé par le processus). Absent : la page tient ses jetons comme avant (navigateur).
 */
export interface ManagedSession {
  state(): Promise<ManagedState>
  /** Poste les identifiants à `url` et garde ce qu'elle rend. */
  login(url: string, body: unknown): Promise<ManagedLogin>
  /**
   * Une ÉTAPE de la connexion, quand le serveur n'a pas ouvert la session du premier coup : choisir son organisation,
   * confirmer la double authentification, créer ou rejoindre une organisation. La page dit laquelle et avec quoi ;
   * l'hôte met le jeton, qu'elle n'a plus.
   */
  step(action: 'select-tenant' | 'verify-mfa' | 'setup-create' | 'setup-join', fields: Record<string, unknown>): Promise<ManagedLogin>
  /**
   * Adopter le RETOUR d'un fournisseur d'identité que l'hôte a gardé sans l'ouvrir. À n'appeler qu'APRÈS avoir
   * reconnu son nonce : un lien profond est une entrée non fiable, et l'ordre fait la sécurité. Le retour ne se
   * reprend qu'une fois.
   */
  adoptCallback(): Promise<ManagedLogin>
  /** Échange le jeton de renouvellement. Sérialisé par l'hôte : il ne sert qu'une fois. */
  refresh(): Promise<ManagedState>
  /** Oublie la session (la révocation côté serveur est une requête ordinaire, faite avant). */
  forget(): Promise<ManagedState>
}

export interface DeskHost {
  kind: 'web' | 'desktop'
  /**
   * L'hôte tient-il la session ? Bureau : oui — les jetons ne traversent plus la page. Navigateur : absent, et
   * `session` ci-dessous reste le stockage des jetons, comme depuis toujours.
   */
  managed?: ManagedSession
  /** Les jetons de la session (accès, renouvellement, lignée). Navigateur : `sessionStorage`, par onglet. Bureau : le coffre du processus. */
  session: KeyValue
  /** Ce qui ne vaut que pour CETTE fenêtre et ne doit jamais être partagé : le nonce d'une connexion OAuth en cours. */
  flow: KeyValue
  /**
   * Ce que les ONGLETS d'une même session se passent (`lib/tabsync`) : le couple de jetons d'une lignée, et le verrou
   * qui sérialise leur rotation. Appelé une fois, par le magasin de session.
   *
   * Absent quand l'hôte TIENT la session (`managed`) : le processus est alors la session partagée de toutes les
   * fenêtres — il garde les jetons et sérialise lui-même les renouvellements. Il n'y a plus de lignée à suivre, ni
   * rien à se passer d'une fenêtre à l'autre.
   */
  tabs?(): TabSync
  /** Les capacités que cet hôte n'offre pas, chacune avec sa raison (affichable). */
  unavailable: Partial<Record<HostCapability, string>>
  oauth: {
    /**
     * Où le fournisseur d'identité renvoie. `null` : la page `#/oauth` du Desk web (calculée d'après l'API, comme avant).
     * Bureau : le lien profond d'xauth, `erp://oauth-callback`.
     */
    redirect: string | null
    /**
     * Refuser un retour sans nonce attendu OU sans nonce rendu. Le navigateur garde sa tolérance d'origine (un retour sans
     * `app_state` passe) ; un lien profond, que n'importe quel programme de la machine peut invoquer, n'en a aucune.
     */
    strict: boolean
  }
  /**
   * Quitter le Desk pour une page qui n'est pas la sienne : la caisse ou le portail du prestataire de paiement, la page
   * d'autorisation d'un fournisseur d'identité. Navigateur : l'onglet y navigue (et le prestataire le ramènera). Bureau : le
   * navigateur du système l'ouvre — la WebView ne navigue JAMAIS hors de l'application.
   */
  leave(url: string): Promise<void>
  /**
   * Ouvrir une page externe À CÔTÉ du Desk, qui reste où il est (le lien d'une notification). Navigateur : un nouvel onglet, sans
   * lien avec celui-ci (`noopener,noreferrer`). Bureau : le navigateur du système, comme `leave`.
   */
  openExternal(url: string): Promise<void>
  /** Ouvrir une route du Desk (`/app/Client/new`) dans une autre fenêtre. Sans la capacité `windows` : refusé avec sa raison. */
  openWindow(route: string): Promise<void>
  /**
   * Une notification HORS de l'application (bureau : notification native du système d'exploitation). `key` identifie
   * la nouvelle : l'hôte dédoublonne entre ses fenêtres, qui apprennent toutes la même en même temps. `link` est
   * suivi au clic : une route du Desk (`#/…`) ou une page `https://`. Absente : l'hôte n'en offre pas — la cloche
   * et les toasts de la page suffisent (navigateur).
   */
  notify?(notice: { title: string; body?: string; key: string; link?: string }): Promise<void>
  /** Le texte dans le presse-papiers du SYSTÈME (bureau). Absente : la page utilise `navigator.clipboard`. */
  writeClipboard?(text: string): Promise<void>
  /**
   * Imprimer un document (bureau) : le PDF du serveur est enregistré par le dialogue natif PUIS ouvert dans
   * l'application système, qui sait imprimer — la WebView n'a pas de boîte d'impression fiable. Absente : la page
   * imprime son aperçu elle-même (`window.print` dans l'iframe, `PrintDialog`).
   */
  print?(file: { filename: string; bytes: Uint8Array }): Promise<SaveOutcome>
  saveBytes(filename: string, bytes: Uint8Array, mime: string): Promise<SaveOutcome>
  saveText(filename: string, text: string, mime?: string): Promise<SaveOutcome>
  /** Enregistrer ce qu'une adresse sert (un lien signé de fichier, qu'on vient de redemander). */
  saveUrl(url: string, filename: string): Promise<SaveOutcome>
}

/** Une sortie qui n'est ni http(s) n'est pas suivie : `javascript:`, `file:`, `data:` ne sont jamais des pages de paiement. */
export class HostRefusal extends Error {
  constructor(message: string) {
    super(message)
    this.name = 'HostRefusal'
  }
}

/** `sessionStorage`, enveloppé : indisponible (navigation privée…), la session ne survit pas à un rechargement, rien de plus. */
function tabStorage(): KeyValue {
  return {
    get(key) {
      try {
        return sessionStorage.getItem(key)
      } catch {
        return null
      }
    },
    set(key, value) {
      try {
        if (value) sessionStorage.setItem(key, value)
        else sessionStorage.removeItem(key)
      } catch {
        // stockage indisponible (navigation privée…) : la session ne survivra pas à un rechargement, rien de plus
      }
    },
  }
}

/** Un stockage en mémoire : la « fenêtre » d'un hôte de bureau (nonce OAuth), et les tests. */
export function memoryKeyValue(): KeyValue {
  const values = new Map<string, string>()
  return {
    get: (key) => values.get(key) ?? null,
    set: (key, value) => void (value ? values.set(key, value) : values.delete(key)),
  }
}

/**
 * Le navigateur : exactement ce que le Desk faisait avant ce contrat. Le jeton reste dans l'onglet (`sessionStorage` : il disparaît à
 * sa fermeture), les onglets d'une lignée se passent le jeton de renouvellement (`browserTabSync`), une sortie est une navigation de
 * l'onglet, un fichier est un `<a download>`.
 */
export function browserHost(): DeskHost {
  const storage = tabStorage()
  return {
    kind: 'web',
    session: storage,
    flow: storage,
    tabs: browserTabSync,
    unavailable: {},
    oauth: { redirect: null, strict: false },
    async leave(url) {
      globalThis.location.assign(url)
    },
    async openExternal(url) {
      globalThis.open(url, '_blank', 'noopener,noreferrer')
    },
    async openWindow(route) {
      globalThis.open(`#${route}`, '_blank', 'noopener')
    },
    async saveBytes(filename, bytes, mime) {
      downloadBytes(filename, bytes, mime)
      return 'saved'
    },
    async saveText(filename, text, mime) {
      if (mime === undefined) downloadText(filename, text)
      else downloadText(filename, text, mime)
      return 'saved'
    },
    async saveUrl(url, filename) {
      downloadUrl(url, filename)
      return 'saved'
    },
  }
}

/** L'hôte du Desk courant ; sans hôte fourni (les tests qui montent un écran seul), le navigateur. */
export function useHost(): DeskHost {
  return inject(SERVICES, null)?.host ?? browserHost()
}
