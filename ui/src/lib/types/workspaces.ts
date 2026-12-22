/** Les espaces de travail et les blocs qui les composent (un tableau de bord de type emploie une partie des mêmes). */
import type { Filters } from './fields'
import type { AggFunction } from './reports'

/** Les blocs d'un espace de travail ou du tableau de bord d'un type (voir `dashboards.py`) : des DESCRIPTIONS, le Desk calcule. */
export type ChartKind = 'bar' | 'line' | 'pie' | 'donut' | 'percentage'
export type BlockColor = 'blue' | 'green' | 'orange' | 'red' | 'purple' | 'teal' | 'gray'
/** Une teinte de la palette (nom), ou une couleur libre `#rrggbb`. */
export type BlockTone = BlockColor | (string & {})

/** Un titre de section d'un espace de travail. */
export interface WorkspaceHeader {
  type: 'header'
  text: string
}

export interface WorkspaceParagraph {
  type: 'paragraph'
  text: string
  cols?: number
}

export interface WorkspaceSpacer {
  type: 'spacer'
}

/** Un raccourci vers la liste d'un type de document ; `create` : l'utilisateur peut en créer un (le « + »). */
export interface WorkspaceShortcut {
  type: 'shortcut'
  doctype: string
  label: string
  icon?: string | null
  create: boolean
  single?: boolean
}

/** Un chiffre : combien de documents, ou la somme / moyenne / minimum / maximum d'un champ. */
export interface NumberCardBlock {
  type: 'number_card'
  label: string
  doctype: string
  function: AggFunction
  field?: string
  filters?: Filters
  color?: BlockTone
  cols?: number
}

/** Un graphique : la mesure PAR valeur d'un champ, ou par période si ce champ est une date. */
export interface ChartBlock {
  type: 'chart'
  label: string
  doctype: string
  kind: ChartKind
  group_by: string
  bucket?: 'day' | 'month' | 'year'
  periods?: number
  function: AggFunction
  field?: string
  filters?: Filters
  limit: number
  /** La teinte des barres ou de la courbe (`bar`, `line`) ; un camembert garde la palette. */
  color?: BlockTone
  cols?: number
}

/** Les derniers documents d'un type. */
export interface QuickListBlock {
  type: 'quick_list'
  label: string
  doctype: string
  filters?: Filters
  limit: number
  title_field?: string | null
  submittable?: boolean
  cols?: number
}

export interface LinksCardLink {
  doctype: string
  label: string
  icon?: string | null
}

export interface LinksCardBlock {
  type: 'card'
  title: string
  links: LinksCardLink[]
  cols?: number
}

/** Un bloc dessiné par une extension du Desk (D28) : `component` = `<plugin>.<nom>`, `props` lui est transmis tel quel. */
export interface ExtensionBlock {
  type: 'extension'
  component: string
  label?: string
  props?: Record<string, unknown>
  cols?: number
}

export type WorkspaceBlock =
  | WorkspaceHeader
  | WorkspaceParagraph
  | WorkspaceSpacer
  | WorkspaceShortcut
  | NumberCardBlock
  | ChartBlock
  | QuickListBlock
  | LinksCardBlock
  | ExtensionBlock

/** Ce qu'un tableau de bord de type accepte. */
export type DashboardBlock = WorkspaceHeader | NumberCardBlock | ChartBlock

/** La page d'accueil d'un module, déjà FILTRÉE par les droits de l'utilisateur (le serveur ne renvoie que ce qu'il peut voir). */
export interface Workspace {
  /** D'où vient la disposition : `user` (la mienne), `org` (celle de l'organisation), absent : celle du plugin. */
  layer?: 'user' | 'org' | null
  /** Je peux l'enregistrer pour toute l'organisation (j'écris ce qu'elle montre). */
  shareable?: boolean
  name: string
  label: string
  icon?: string | null
  description?: string | null
  blocks: WorkspaceBlock[]
}
