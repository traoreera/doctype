/**
 * Le SEUL module (avec `desktop/main.ts`) qui importe `@tauri-apps/*` : il branche les contrats du bureau — `NativeFetch`,
 * `VaultBackend`, `DesktopShell`, liens profonds — sur les commandes du processus Rust (`src-tauri/src/lib.rs`). Rien d'ici n'entre
 * dans le build web : `main.ts` ne l'importe pas (vérifié par `tests/desktop-isolation.spec.ts`).
 *
 * La WebView n'a que cinq gestes natifs, tous des commandes de l'application ou des plugins bornés par `src-tauri/capabilities/` :
 * lire sa configuration, le coffre, ouvrir une adresse par le système, enregistrer un fichier par dialogue, ouvrir une fenêtre du Desk.
 * Aucun accès générique au système de fichiers, au shell ou à la création de fenêtres n'est accordé.
 */
import { invoke } from '@tauri-apps/api/core'
import { listen } from '@tauri-apps/api/event'
import { getCurrentWebviewWindow } from '@tauri-apps/api/webviewWindow'
import { getCurrent, onOpenUrl } from '@tauri-apps/plugin-deep-link'
import { fetch as pluginFetch } from '@tauri-apps/plugin-http'
import { check } from '@tauri-apps/plugin-updater'
import { relaunch } from '@tauri-apps/plugin-process'
import { writeText as clipboardWriteText } from '@tauri-apps/plugin-clipboard-manager'
import type { DesktopShell } from './host'
import { ApiError } from '@/lib/api'
import { NetworkError } from '@/lib/transport'
import type { ManagedLogin, ManagedSession, ManagedState } from '@/lib/host'
import type { ApiReply, ApiSend, NativeFetch } from './transport'
import type { VaultBackend } from './vault'

/** L'étiquette de cette fenêtre (`main`, `desk-2`…) : ce qui la distingue des autres auprès du coffre. */
export const windowLabel = (): string => getCurrentWebviewWindow().label

/** Le texte de `desk.json` (variable `XDESK_CONFIG`, dossier de configuration de l'utilisateur, ou celui que l'application embarque). */
export const readHostConfig = (): Promise<string> => invoke<string>('desk_config')

/** `fetch` du plugin HTTP : la requête part du processus Rust, bornée par la portée `http:default` des capacités.
 * `api_request` (reqwest) porte les autres appels, multipart inclus, pour que le jeton reste dans le coffre. */
export const nativeFetch: NativeFetch = (url, init) => pluginFetch(url, init)

/**
 * Ce qu'une commande du processus rend quand elle échoue : la MÊME forme qu'un refus du serveur (statut, code, message).
 * Le processus ne rend jamais de chaîne nue — la page devrait deviner d'après le texte.
 */
export interface Failure {
  status: number
  code: string
  message: string
}

const isFailure = (e: unknown): e is Failure =>
  !!e && typeof e === 'object' && typeof (e as Failure).code === 'string' && typeof (e as Failure).message === 'string' && typeof (e as Failure).status === 'number'

/**
 * Un refus du processus, rendu aux écrans sous la forme qu'ils connaissent déjà.
 *
 * Statut 0 : rien n'est parti (adresse refusée, réseau injoignable) — c'est une `NetworkError`, que chaque écran sait
 * dire (« serveur injoignable »). Sinon c'est le refus du SERVEUR, avec son code et son message : un 402 d'xlicense ou
 * un 422 du moteur se traitent sur bureau exactement comme sur le web, sans qu'un seul écran sache qu'il y a un Rust.
 */
export function asDeskError(e: unknown): unknown {
  if (!isFailure(e)) return e
  return e.status === 0 ? new NetworkError(e.message) : new ApiError(e.status, e.code, e.message)
}

/** Enveloppe une commande : son échec arrive à l'appelant sous la forme du web. */
async function called<T>(run: () => Promise<T>): Promise<T> {
  try {
    return await run()
  } catch (e) {
    throw asDeskError(e)
  }
}

/**
 * La session tenue par le PROCESSUS : les jetons vivent dans le trousseau de l'OS, la page n'en voit aucun. Elle ne
 * reçoit que les claims d'identité explicitement autorisés et, à la connexion, le corps sans les jetons.
 */
export const managedSession: ManagedSession = {
  state: () => called(() => invoke<ManagedState>('session_state')),
  login: (url, body) => called(() => invoke<ManagedLogin>('auth_exchange', { url, body: JSON.stringify(body) })),
  step: (action, fields) =>
    called(() => {
      // Chaque étape a sa commande : le processus sait laquelle consomme l'attente et laquelle le défi.
      if (action === 'select-tenant') return invoke<ManagedLogin>('auth_select_tenant', { tenantId: String(fields.tenant_id ?? '') })
      if (action === 'verify-mfa') return invoke<ManagedLogin>('auth_verify_mfa', { code: String(fields.code ?? '') })
      return invoke<ManagedLogin>('auth_setup', { action: action === 'setup-create' ? 'create' : 'join', fields })
    }),
  adoptCallback: () => called(() => invoke<ManagedLogin>('auth_adopt_callback')),
  refresh: () => called(() => invoke<ManagedState>('session_refresh')),
  forget: () => called(() => invoke<ManagedState>('session_forget')),
}

/**
 * La requête confiée au PROCESSUS : c'est lui qui pose `Authorization` depuis le trousseau de l'OS. Le jeton ne
 * traverse donc plus la page — une extension D28 ou un XSS ne peut ni le lire ni le rejouer ailleurs.
 */
export const apiSend: ApiSend = (call) => invoke<ApiReply>('api_request', { call })

export function vaultBackend(): VaultBackend {
  const me = windowLabel()
  return {
    all: () => invoke<Record<string, string>>('vault_all'),
    set: (key, value) => invoke<void>('vault_set', { key, value }),
    // Le processus annonce l'écriture à TOUTES les fenêtres, en nommant celle qui a écrit : on ne relit pas pour soi-même.
    listen: (handler) => listen<string>('vault:changed', (e) => void (e.payload !== me && handler())),
    // Le propriétaire du verrou est l'étiquette que le PROCESSUS connaît de l'appelant : une fenêtre ne peut pas libérer celui d'une autre.
    lock: (name, _owner, ttlMs) => invoke<boolean>('vault_lock', { name, ttlMs }),
    unlock: (name) => invoke<void>('vault_unlock', { name }),
  }
}

export const shell: DesktopShell = {
  openExternal: (url) => invoke<void>('open_external', { url }),
  // Les octets partent en tableau JSON : lourd pour un très gros fichier, suffisant pour un PDF ou un export (quelques Mo).
  saveFile: (filename, bytes, open) => invoke<boolean>('save_file', { filename, bytes: Array.from(bytes), open: open === true }),
  openWindow: (route) => invoke<void>('open_window', { route }),
  notify: (title, body, key, link) => invoke<boolean>('notify_os', { title, body, key, link }).then(() => undefined),
  writeClipboard: (text) => clipboardWriteText(text),
}

/**
 * La mise à jour annoncée par les releases GitHub (`plugins.updater` de tauri.conf.json), réduite à ce que la page
 * utilise : les classes du plugin ne sortent pas de ce module.
 */
export interface UpdateOffer {
  version: string
  /** Télécharge et installe : à n'appeler qu'après l'accord de l'utilisateur. */
  install(): Promise<void>
}

/** `null` : à jour, ou releases injoignables (l'appelant ne distingue pas — la vérification est une commodité). */
export async function checkUpdate(): Promise<UpdateOffer | null> {
  const update = await check()
  return update ? { version: update.version, install: () => update.downloadAndInstall() } : null
}

/** Relance l'application après installation d'une mise à jour. */
export const restartApp = (): Promise<void> => relaunch()

/** « autostart » de `desk.json` : `true` inscrit l'application au démarrage de la session, `false` la retire. */
export const setAutostart = (enabled: boolean): Promise<void> => invoke<void>('autostart_set', { enabled })

/** Les liens profonds : celui qui a LANCÉ l'application (démarrage à froid), puis ceux qui arrivent pendant qu'elle tourne. */
export async function watchDeepLinks(handler: (url: string) => void): Promise<void> {
  // Le lien de lancement n'est rejoué que par la fenêtre principale : une seconde fenêtre ouverte plus tard ne doit pas le retraiter.
  if (windowLabel() === 'main') for (const url of (await getCurrent().catch(() => null)) ?? []) handler(url)
  await onOpenUrl((urls) => urls.forEach(handler))
}

/**
 * Le clic sur une notification native : le processus a déjà ramené la fenêtre principale au premier plan et n'émet
 * l'événement qu'à ELLE — les autres fenêtres du Desk ne naviguent pas pour un clic qui ne les concerne pas.
 */
export async function watchNotificationOpens(handler: (link: string) => void): Promise<void> {
  await listen<string>('desk:notification-open', (e) => handler(e.payload))
}
