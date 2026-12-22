/** Les documents eux-mêmes : une fiche, une liste, son historique, sa corbeille, et ce qu'on fait de plusieurs à la fois. */
import type { Filters } from './fields'
import type { ViewName } from './meta'

export type DocData = Record<string, unknown>

export interface DocRecord {
  doctype: string
  name: string
  owner: string
  creation: string
  modified: string
  version: number
  /** 0 brouillon, 1 soumis, 2 annulé. */
  docstatus: number
  /** Le document annulé dont celui-ci est l'amendement. */
  amended_from: string | null
  /** L'état du workflow, pour un type qui en a un (absent sinon). */
  workflow_state?: string | null
  data: DocData
}

export interface ListResult {
  items: DocRecord[]
  total: number
  limit: number
  offset: number
}

export interface ListQuery {
  filters?: Filters
  order_by?: string
  order?: 'asc' | 'desc'
  limit?: number
  offset?: number
}

/** La configuration d'une liste, telle qu'une vue sauvegardée la rejoue. */
export interface ViewConfig {
  columns?: string[]
  filters?: Filters
  order_by?: string
  descending?: boolean
}

/** Une vue de liste sauvegardée : privée à son propriétaire, rejouable sur le type. */
export interface SavedView {
  name: string
  label: string
  kind: ViewName
  config: ViewConfig
  is_default: boolean
  owner: string
  creation: string
  modified: string
}

export interface SavedViewInput {
  label: string
  kind?: ViewName
  config?: ViewConfig
  is_default?: boolean
  /** En cas de renommage : l'ancien nom, supprimé après la copie. */
  previous?: string
}

/** Un nœud de la forêt d'un type arborescent (`views.tree`). */
export interface TreeNode {
  name: string
  title: string
  children: TreeNode[]
}

export interface TreeResult {
  parent: string
  items: TreeNode[]
  total: number
  truncated: boolean
}

export interface SearchItem {
  name: string
  title: string | null
}

/** Un résultat de la recherche GLOBALE (Awesomebar) : un document, son type et le libellé de ce type. */
export interface GlobalSearchItem {
  doctype: string
  label: string
  name: string
  title: string | null
}

/** Une entrée d'historique : la DIFFÉRENCE d'une création (`old` nul partout), d'une modification ou d'une suppression. */
export interface VersionEntry {
  id: number
  version: number
  action: 'create' | 'update' | 'delete' | 'submit' | 'cancel' | 'rename' | 'restore'
  user: string
  owner: string
  creation: string
  changes: Record<string, { old: unknown; new: unknown }>
}

export interface HistoryResult {
  items: VersionEntry[]
  total: number
  limit: number
  offset: number
}

/** Un document à la corbeille, tel qu'il était (secrets masqués) : `id` le désigne dans la corbeille, `name` est son nom d'avant. */
export interface TrashItem {
  id: string
  name: string
  title: string | null
  owner: string
  deleted_by: string
  deleted_at: string
  creation: string
  workflow_state: string | null
  data: DocData
}

export interface TrashResult {
  items: TrashItem[]
  total: number
  limit: number
  offset: number
}

/** Un type que l'on peut créer DEPUIS le document ouvert (process/mapper.md). Le Desk ne juge rien : une source
 *  entièrement servie n'est simplement pas dans la réponse du serveur, donc le bouton n'existe pas. */
export interface AvailableMapping {
  doctype: string
  label: string
}

export interface AvailableMappings {
  mappings: AvailableMapping[]
}

/** Les valeurs d'un brouillon prérempli depuis un autre document. Rien n'est écrit : le client enregistre ensuite. */
export interface MappedDraft {
  doctype: string
  from: { doctype: string; name: string }
  values: Record<string, unknown>
}

/** Les documents d'un type qui en citent un autre : `table` renseigné = par les lignes d'un champ Table (la liste ne s'y filtre pas). */
export interface Connection {
  doctype: string
  label: string
  field: string
  field_label: string
  table: string | null
  count: number
  /** DynamicLink : le champ qui dit DANS quel type de document le lien est lu (la liste filtrée pose aussi celui-là). */
  type_field?: string
}

/** Une action en lot, document par document : `ok`, ou le code et le message du refus (écrit pour l'utilisateur). */
export interface BulkItem {
  name: string
  ok: boolean
  code?: string
  message?: string
  details?: { field?: string; msg?: string }[]
}

export interface BulkResult {
  results: BulkItem[]
  done: number
  failed: number
}

/** Une ligne d'un import CSV : `row` est son numéro dans le fichier (l'en-tête est la ligne 1). */
export interface ImportItem {
  row: number
  ok: boolean
  name?: string
  code?: string
  message?: string
  details?: { field?: string; msg?: string }[]
}

export interface ImportResult {
  results: ImportItem[]
  done: number
  failed: number
}
