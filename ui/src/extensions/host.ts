/**
 * L'hôte des extensions (D28) : ce que chacune enregistre dans `setup`, rangé par extension pour pouvoir tout retirer d'un coup
 * quand elle échoue. Le Desk lit ces listes (fiche, liste, barre latérale, palette, blocs) ; rien n'est global : une instance par Desk.
 */
import { defineComponent, h, inject, markRaw, ref, shallowReactive, type Component } from 'vue'
import type { Router } from 'vue-router'
import type { ApiClient } from '@/lib/api'
import type { RealtimeClient, RealtimeMessage } from '@/lib/realtime'
import ExtensionPage from './ExtensionPage.vue'
import { EXTENSIONS } from './keys'
import {
  EXTENSION_API_VERSION,
  type CommandContribution,
  type DeskHandle,
  type ExtensionContext,
  type FormAction,
  type FormContext,
  type FormPanel,
  type ListAction,
  type ListContext,
  type Notifier,
  type PluginClient,
  type RealtimeHandle,
  type RouteContribution,
  type RowAction,
  type RowContext,
  type SidebarLink,
  type Tools,
} from './types'

export type Owned<T> = T & { extension: string }

export interface ExtensionFailure {
  name: string
  reason: string
}

export interface HostDeps {
  api: ApiClient
  router: Router
  notify: Notifier
  plugin(name: string): PluginClient
  /** Le flux xpulse du Desk, s'il existe (`config.json` `realtime`). */
  realtime?: RealtimeClient | null
}

const NAME_RE = /^[a-z0-9_]+$/
const ROUTE_RE = /^[a-z0-9][a-z0-9_:/-]{0,120}$/
const BLOCK_RE = /^[a-z0-9_-]{1,40}$/
const MESSAGE_TYPE_RE = /^(?:\*|[a-z0-9_.:-]{1,64})$/

function need(ok: unknown, what: string): void {
  if (!ok) throw new TypeError(what)
}
const text = (v: unknown): v is string => typeof v === 'string' && v.trim().length > 0 && v.length <= 140
const isComponent = (v: unknown): v is Component => (typeof v === 'object' && v !== null) || typeof v === 'function'
const internal = (to: unknown): to is string => typeof to === 'string' && to.startsWith('/') && !to.startsWith('//') && !to.includes('\\')
const matches = (target: string, doctype: string) => target === '*' || target === doctype

/** `when` ne doit jamais casser la page qui l'appelle : une condition qui lève vaut « caché ». */
function shown<C>(item: { when?(ctx: C): boolean; extension: string }, ctx: C): boolean {
  if (!item.when) return true
  try {
    return item.when(ctx) === true
  } catch (e) {
    console.warn(`[extension ${item.extension}] when() a levé une erreur : contribution cachée`, e)
    return false
  }
}

export class ExtensionHost {
  readonly formActionItems = shallowReactive<Owned<FormAction>[]>([])
  readonly formPanelItems = shallowReactive<Owned<FormPanel>[]>([])
  readonly listActionItems = shallowReactive<Owned<ListAction>[]>([])
  readonly rowActionItems = shallowReactive<Owned<RowAction>[]>([])
  readonly sidebarItems = shallowReactive<Owned<SidebarLink>[]>([])
  readonly commandItems = shallowReactive<Owned<CommandContribution>[]>([])
  readonly routeItems = shallowReactive<Owned<RouteContribution & { fullPath: string }>[]>([])
  readonly blockItems = shallowReactive(new Map<string, { extension: string; component: Component }>())
  readonly loaded = shallowReactive<string[]>([])
  readonly failures = shallowReactive<ExtensionFailure[]>([])
  /**
   * Les extensions que l'utilisateur peut VOIR (D28, `/extensions`) : le serveur ne garde que celles de son plugin quand il
   * peut écrire un de ses DocTypes — un rôle qui ne donne que la lecture ne voit rien du module. `null` : pas encore filtré
   * (tests, Desk sans session évaluée) ; un `Set` : seules celles-là apparaissent, partout (liens, commandes, actions, pages).
   */
  readonly visible = ref<Set<string> | null>(null)
  private readonly removers = new Map<string, (() => void)[]>()
  private readonly closed = new Set<string>()

  constructor(private readonly deps: HostDeps | null = null) {}

  /** Ce qu'une action reçoit pour parler au serveur et à l'utilisateur, au nom de son extension. */
  tools(name: string): Tools {
    const d = this.required()
    return { api: d.api, plugin: d.plugin(name), notify: d.notify, router: d.router, realtime: this.realtime(name) }
  }

  /** Le temps réel au nom d'une extension : chaque abonnement est retiré avec elle (échec, délai), ou plus tôt par ce que `on` renvoie. */
  realtime(name: string): RealtimeHandle {
    const client = this.required().realtime ?? null
    const host = this
    return Object.freeze({
      available: client !== null,
      on(type: string, cb: (message: RealtimeMessage) => void): () => void {
        need(typeof type === 'string' && MESSAGE_TYPE_RE.test(type) && typeof cb === 'function', `realtime.on : type (${MESSAGE_TYPE_RE}) et fonction attendus`)
        if (!client || host.closed.has(name)) return () => {}
        let off: (() => void) | null = client.onMessage((m) => {
          if (type !== '*' && m.type !== type) return
          try {
            cb(m)
          } catch (e) {
            console.warn(`[extension ${name}] realtime.on(${type}) a levé une erreur`, e)
          }
        })
        const undo = () => {
          off?.()
          off = null
        }
        host.onDrop(name, undo)
        return undo
      },
    })
  }

  /** Ce qu'un composant d'extension reçoit par `useDesk()`. */
  context(name: string): ExtensionContext {
    return Object.freeze({ name, ...this.tools(name) })
  }

  /** La poignée donnée au `setup` d'une extension. Chaque enregistrement est vérifié (une forme fausse fait échouer l'extension entière). */
  handle(name: string): DeskHandle {
    need(NAME_RE.test(name), `nom d'extension invalide : ${name}`)
    const d = this.required()
    const add = <T>(list: T[], item: T): void => {
      if (this.closed.has(name)) return // une extension écartée (délai dépassé) ne revient pas par un appel tardif
      list.push(item)
      this.onDrop(name, () => {
        const i = list.indexOf(item)
        if (i >= 0) list.splice(i, 1)
      })
    }
    const host = this
    return Object.freeze({
      name,
      apiVersion: EXTENSION_API_VERSION,
      api: d.api,
      plugin: d.plugin(name),
      router: d.router,
      notify: d.notify,
      realtime: host.realtime(name),
      routes: {
        add(route: RouteContribution) {
          need(route && typeof route.path === 'string' && ROUTE_RE.test(route.path), `routes.add : chemin invalide ${route?.path}`)
          need(isComponent(route.component), 'routes.add : composant manquant')
          need(route.title === undefined || text(route.title), 'routes.add : titre invalide')
          if (host.closed.has(name)) return
          const fullPath = `/x/${name}/${route.path}`
          const page = markRaw(defineComponent({ name: `Ext_${name}`, setup: () => () => h(ExtensionPage, { extension: name, title: route.title ?? null, component: route.component }) }))
          const remove = d.router.addRoute({ path: fullPath, name: `x:${name}:${route.path}`, component: page, meta: { extension: name } })
          host.onDrop(name, remove)
          add(host.routeItems, { ...route, component: markRaw(route.component), fullPath, extension: name })
        },
      },
      sidebar: {
        add(link: SidebarLink) {
          need(text(link?.label) && internal(link.to), 'sidebar.add : libellé et chemin interne (« /… ») attendus')
          need(link.workspace === undefined || typeof link.workspace === 'string', 'sidebar.add : espace invalide')
          add(host.sidebarItems, { ...link, extension: name })
        },
      },
      form: {
        action(action: FormAction) {
          need(text(action?.label) && typeof action.doctype === 'string' && typeof action.run === 'function', 'form.action : doctype, libellé et run attendus')
          add(host.formActionItems, { ...action, extension: name })
        },
        panel(panel: FormPanel) {
          need(panel && typeof panel.doctype === 'string' && isComponent(panel.component), 'form.panel : doctype et composant attendus')
          add(host.formPanelItems, { ...panel, component: markRaw(panel.component), extension: name })
        },
      },
      list: {
        action(action: ListAction) {
          need(text(action?.label) && typeof action.doctype === 'string' && typeof action.run === 'function', 'list.action : doctype, libellé et run attendus')
          // Vocabulaire FERMÉ : une valeur inventée rangerait l'action nulle part, et personne ne verrait pourquoi.
          need(action.selection === undefined || action.selection === 'some' || action.selection === 'none', "list.action : `selection` vaut 'some' ou 'none'")
          add(host.listActionItems, { ...action, extension: name })
        },
        rowAction(action: RowAction) {
          need(text(action?.label) && typeof action.doctype === 'string' && typeof action.run === 'function', 'list.rowAction : doctype, libellé et run attendus')
          add(host.rowActionItems, { ...action, extension: name })
        },
      },
      blocks: {
        add(block: string, component: Component) {
          need(typeof block === 'string' && BLOCK_RE.test(block) && isComponent(component), `blocks.add : nom (${BLOCK_RE}) et composant attendus`)
          const key = `${name}.${block}`
          need(!host.blockItems.has(key), `blocks.add : ${key} déjà enregistré`)
          if (host.closed.has(name)) return
          host.blockItems.set(key, { extension: name, component: markRaw(component) })
          host.onDrop(name, () => host.blockItems.delete(key))
        },
      },
      commands: {
        add(command: CommandContribution) {
          need(text(command?.label) && typeof command.run === 'function', 'commands.add : libellé et run attendus')
          add(host.commandItems, { ...command, extension: name })
        },
      },
      styles: {
        add(href: string) {
          need(typeof href === 'string', 'styles.add : une URL attendue')
          const url = new URL(href, document.baseURI)
          need(url.origin === location.origin && /^https?:$/.test(url.protocol), `styles.add : même origine seulement (${href})`)
          if (host.closed.has(name)) return
          const link = document.createElement('link')
          link.rel = 'stylesheet'
          link.href = url.href
          link.dataset.extension = name
          document.head.append(link)
          host.onDrop(name, () => link.remove())
        },
      },
    } satisfies DeskHandle)
  }

  /** Retire tout ce qu'une extension a enregistré (elle a échoué) ; ses appels tardifs sont ignorés. */
  drop(name: string): void {
    this.closed.add(name)
    for (const undo of this.removers.get(name) ?? []) undo()
    this.removers.delete(name)
    const i = this.loaded.indexOf(name)
    if (i >= 0) this.loaded.splice(i, 1)
  }

  /** L'extension `name` est-elle visible pour l'utilisateur ? (`visible === null` : rien n'est filtré.) */
  isVisible(name: string): boolean {
    const v = this.visible.value
    return v === null || v.has(name)
  }

  /** Le serveur a jugé les extensions de cette session (ou `null` pour ne plus filtrer, ex. vieil endpoint absent). */
  setVisibility(names: Iterable<string> | null): void {
    this.visible.value = names === null ? null : new Set(names)
  }

  // ── Ce que le Desk lit ────────────────────────────────────
  formActions(ctx: FormContext): Owned<FormAction>[] {
    return this.formActionItems.filter((a) => this.isVisible(a.extension) && matches(a.doctype, ctx.doctype) && shown(a, ctx))
  }

  formPanels(ctx: FormContext): Owned<FormPanel>[] {
    return this.formPanelItems.filter((p) => this.isVisible(p.extension) && matches(p.doctype, ctx.doctype) && shown(p, ctx))
  }

  /** Les actions qui portent sur les documents COCHÉS (la barre groupée). Celles qui ne demandent rien sont ailleurs (`listPageActions`). */
  listActions(ctx: ListContext): Owned<ListAction>[] {
    return this.listActionItems.filter((a) => this.isVisible(a.extension) && (a.selection ?? 'some') === 'some' && matches(a.doctype, ctx.doctype) && shown(a, ctx))
  }

  /**
   * Les actions de la LISTE elle-même (`selection: 'none'`) : un bouton de la barre si `primary`, sinon le menu « ⋯ ».
   * Atteignables sans rien cocher, à la façon des actions de fiche.
   */
  listPageActions(ctx: ListContext): Owned<ListAction>[] {
    return this.listActionItems.filter((a) => this.isVisible(a.extension) && a.selection === 'none' && matches(a.doctype, ctx.doctype) && shown(a, ctx))
  }

  /** Les actions d'UNE ligne (son menu « ⋯ ») : `when` est jugé sur CE document. */
  rowActions(ctx: RowContext): Owned<RowAction>[] {
    return this.rowActionItems.filter((a) => this.isVisible(a.extension) && matches(a.doctype, ctx.doctype) && shown(a, ctx))
  }

  /**
   * Ce type a-t-il des actions de ligne ? La colonne qui les porte n'existe que si oui — une colonne vide par ligne
   * serait de la place prise pour rien. `when` n'est pas jugé ici (il demande un document) : la colonne peut donc
   * exister pour des lignes dont aucune action ne s'affiche, et chaque ligne sans action ne montre pas de bouton.
   */
  hasRowActions(ctx: Omit<RowContext, 'record'>): boolean {
    return this.rowActionItems.some((a) => this.isVisible(a.extension) && matches(a.doctype, ctx.doctype))
  }

  /** Un type a-t-il des actions de liste d'extension (pour offrir la sélection même sans droit d'écriture) ? */
  hasListActions(ctx: Omit<ListContext, 'names'>): boolean {
    // `when` est évalué avec une sélection VIDE : une action qui se cache pour ce type n'offre pas, à elle seule, les cases à cocher.
    // Une action `selection: 'none'` n'en offre JAMAIS : elle ne lit pas ce qui est coché, les cases ne lui serviraient à rien.
    return this.listActions({ ...ctx, names: [] }).length > 0
  }

  /** Les liens d'un espace (`workspace` donné), ou ceux qui n'en nomment aucun connu (`known` : les espaces affichés). */
  sidebarLinks(workspace: string | null, known: readonly string[] = []): Owned<SidebarLink>[] {
    return this.sidebarItems.filter((l) => this.isVisible(l.extension) && (workspace === null ? !l.workspace || !known.includes(l.workspace) : l.workspace === workspace))
  }

  /** Les commandes de palette des extensions VISIBLES (les autres sont ignorées, comme leurs liens). */
  commands(): Owned<CommandContribution>[] {
    return this.commandItems.filter((c) => this.isVisible(c.extension))
  }

  block(component: string): { extension: string; component: Component } | undefined {
    const found = this.blockItems.get(component)
    return found !== undefined && this.isVisible(found.extension) ? found : undefined
  }

  /** Lancer une action d'extension sans que son erreur remonte dans la page : elle devient une notification. */
  async run(extension: string, fn: (tools: Tools) => unknown): Promise<void> {
    const tools = this.tools(extension)
    try {
      await fn(tools)
    } catch (e) {
      console.error(`[extension ${extension}] action en échec`, e)
      tools.notify.error(e)
    }
  }

  private onDrop(name: string, undo: () => void): void {
    const list = this.removers.get(name) ?? []
    list.push(undo)
    this.removers.set(name, list)
  }

  private required(): HostDeps {
    if (!this.deps) throw new Error('hôte d’extensions sans services (Desk non initialisé)')
    return this.deps
  }
}

const EMPTY = new ExtensionHost()

/** L'hôte du Desk courant ; sans Desk (un composant monté seul dans un test), un hôte vide : aucune contribution. */
export function useExtensions(): ExtensionHost {
  return inject(EXTENSIONS, EMPTY)
}

export { EXTENSIONS, EXTENSION_CONTEXT } from './keys'
