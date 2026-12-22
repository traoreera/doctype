/** Un type de document tel que `/meta` le décrit : ses droits, sa disposition, ses vues, ses champs. */
import type { FieldMeta, Filters } from './fields'
import type { AggFunction } from './reports'
import type { WorkflowDef } from './workflow'
import type { DashboardBlock } from './workspaces'

export type Right = 'all' | 'restricted' | 'none'
export type BaseAction = 'read' | 'write' | 'create' | 'delete' | 'submit' | 'cancel'
export type Action = BaseAction | 'import' | 'export' | 'print' | 'email' | 'restore'
export type Rights = Record<BaseAction, Right> & Partial<Record<Exclude<Action, BaseAction>, Right>>

/** `docstatus` d'un document soumettable : brouillon, soumis (figé), annulé (figé). Un DocType ordinaire reste toujours à 0. */
export const DRAFT = 0
export const SUBMITTED = 1
export const CANCELLED = 2

export interface DocTypeSummary {
  name: string
  label: string
  module: string | null
  /** L'utilisateur peut créer ce type de document (l'accueil propose « Nouveau » seulement là). */
  create?: boolean
  /** Icône PrimeIcons sans préfixe (`receipt` pour `pi pi-receipt`). */
  icon?: string | null
  /** Document unique (des réglages) : pas de liste, on l'ouvre directement. */
  single?: boolean
  /** Source externe (xauth…) : le serveur ne stocke pas ces documents. */
  virtual?: boolean
  /** Un document par utilisateur (`naming: owner`, un profil) : jamais proposé dans « Créer », sa propre page l'ouvre. */
  per_user?: boolean
  /** `general` : un réglage GLOBAL de l'application, édité dans la rubrique « Général » des Paramètres (pas dans une rubrique à lui). */
  settings_group?: 'general'
}

// ── Vues d'un type ──────────────────────────────────────────

export type ViewName = 'list' | 'gallery' | 'report' | 'dashboard' | 'matrix' | 'kanban' | 'calendar' | 'gantt' | 'tree'

/** La vue « rapport mesuré » déclarée par le type (`views.matrix`) : la mesure de chaque case lignes × colonnes. */
export interface MatrixViewMeta {
  rows: string
  columns: string
  bucket?: 'day' | 'month' | 'year'
  periods?: number
  function: AggFunction
  field?: string
  filters?: Filters
  limit: number
}

export interface ViewsMeta {
  available: ViewName[]
  default: ViewName
  matrix?: MatrixViewMeta
  kanban?: { field: string; card_fields: string[] }
  calendar?: { start: string; end?: string; title?: string; color?: string }
  gantt?: { start: string; end: string; title?: string; color?: string }
  tree?: { parent: string }
  dashboard: DashboardBlock[]
  /** D'où vient le tableau de bord : `user` (le mien), `org` (celui de l'organisation), absent : celui du type ou le généré. */
  dashboard_layer?: 'user' | 'org'
  /** Je peux enregistrer le tableau de bord pour toute l'organisation (j'écris ce type). */
  dashboard_shareable?: boolean
}

export interface LayoutSection {
  /** L'onglet de la section, sur une fiche à onglets (absent sinon) : les sections d'un onglet se suivent. */
  tab?: string | null
  section: string | null
  collapsible: boolean
  collapsed: boolean
  columns: string[][]
}

/** Les lignes d'un champ Table : un DocType « enfant », sans droits ni routes propres. */
export interface ChildMeta {
  name: string
  label?: string
  fields: FieldMeta[]
}

export interface DocTypeMeta {
  /** Workflow : le libellé de chaque état et de chaque action dans la langue de la page. Les VALEURS restent celles du YAML. */
  state_labels?: Record<string, string>
  action_labels?: Record<string, string>
  name: string
  label?: string
  module?: string
  title_field?: string
  /** Document unique : un seul par organisation, nommé comme son type ; il s'ouvre sans liste et ne se supprime pas. */
  single?: boolean
  /** `general` : réglage global, édité dans la rubrique « Général » des Paramètres. */
  settings_group?: 'general'
  /** Le champ Image qui sert de photo au document (l'avatar de la liste, de la fiche, des cartes). */
  image_field?: string
  fields: FieldMeta[]
  layout: LayoutSection[]
  list_columns: string[]
  /** Les vues proposées (liste, rapport, tableau de bord, et celles que le type déclare). Absent d'un serveur plus ancien : liste seule. */
  views?: ViewsMeta
  rights: Rights
  /** `false` : ce DocType n'enregistre pas d'historique. */
  track_changes?: boolean
  /** DocType VIRTUEL : ses documents vivent chez une source externe (xauth…), le serveur ne les stocke pas : ni date de modification, ni historique. */
  virtual?: boolean
  source?: string
  /** Brouillon -> soumis -> annulé : un document soumis est figé (voir `docstatus`). */
  submittable?: boolean
  /** L'automate métier du type : c'est lui qui soumet et annule, `/submit` est alors refusé par le serveur. */
  workflow?: WorkflowDef
  /** Fuseau de l'organisation : « aujourd'hui » (défaut `today` des dates) s'y lit, comme sur le serveur. */
  timezone?: string
  /** `"hash"` : un identifiant aléatoire (sans sens pour un humain) ; `{series}` : un numéro lisible (`FA-2026-00001`). */
  naming?: 'hash' | 'owner' | 'prompt' | { series: string } | { field: string } | { template: string }
  /** Le document se renomme (`POST …/rename`) : les documents qui le citent suivent. */
  allow_rename?: boolean
  /** Par nom de DocType enfant, pour les champs Table de ce DocType. */
  children?: Record<string, ChildMeta>
}
