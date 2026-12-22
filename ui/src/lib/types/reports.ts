/** Ce qui se compte : les agrégats (cartes de nombres, graphiques, matrices) et les rapports qu'un plugin calcule. */
import type { FieldType, Filters } from './fields'

export type AggFunction = 'count' | 'sum' | 'avg' | 'min' | 'max'

export interface AggregateQuery {
  group_by?: string
  /** Second axe de regroupement : la réponse est alors une matrice (lignes × colonnes). */
  group_by2?: string
  bucket?: 'day' | 'month' | 'year'
  /** `count`, `sum:champ`, `avg:champ`, `min:champ`, `max:champ`. */
  metrics?: string[]
  filters?: Filters
  periods?: number
  limit?: number
}

export interface AggregateMetric {
  function: AggFunction
  field: string | null
  label: string | null
  /** Decimal : le nombre de décimales (la valeur arrive en chaîne exacte). */
  decimals: number | null
}

export interface AggregateGroup {
  field: string
  bucket: 'day' | 'month' | 'year' | null
  fieldtype: FieldType | null
  /** Select : ses valeurs. Link : le DocType cible. */
  options?: string[] | string
  label?: string
}

export interface AggregateRow {
  /** Une clé, ou `[clé1, clé2]` à deux axes (`group_by2`). */
  key: string | number | boolean | null | (string | number | boolean | null)[]
  /** Un entier (`count`), une chaîne exacte (Decimal), un nombre, ou `null` (moyenne d'aucun document). */
  values: (number | string | null)[]
}

export interface AggregateResult {
  group: AggregateGroup | null
  /** Le second axe quand la requête en portait un (`group_by2`). */
  group2?: AggregateGroup | null
  metrics: AggregateMetric[]
  rows: AggregateRow[]
  /** Il y avait plus de groupes que la limite : seuls les premiers sont là. */
  truncated: boolean
}

export interface PluginReportResult {
  name: string
  label: string
  doctype: string
  columns: { fieldname: string; label: string; fieldtype: FieldType }[]
  items: { name: string; data: Record<string, unknown> }[]
  total: number
  limit: number
  offset: number
}
