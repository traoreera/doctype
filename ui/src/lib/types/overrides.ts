/** Les habillages d'une organisation (`xdt_layout_override`) : ce qu'elle pose par-dessus le formulaire, l'automate ou l'espace d'un plugin. */
import type { LayoutSection } from './meta'
import type { WorkflowState, WorkflowTransition } from './workflow'
import type { WorkspaceBlock } from './workspaces'

/** Pour qui on enregistre une disposition : `user` (la mienne seulement) ou `org` (toute l'organisation). */
export type LayoutScope = 'user' | 'org'

/**
 * Les retouches d'un champ par l'habillage d'un formulaire. `label`, `hidden`, `description` ne changent que l'affichage ; `read_only`, `mandatory`
 * et `default` (création seulement) sont APPLIQUÉS par le serveur à l'écriture pour l'organisation, et ne font que resserrer le YAML.
 */
export interface FieldTweak {
  label?: string
  hidden?: boolean
  description?: string
  read_only?: boolean
  mandatory?: boolean
  default?: unknown
}

/** Ce que la DÉFINITION (le YAML) impose à un champ, habillage à part (`GET /override/form`, clé `definition` : seuls les champs qui en ont). */
export interface FieldBase {
  required?: boolean
  read_only?: boolean
  hidden?: boolean
  default?: unknown
}

/** Habillage d'un formulaire (`xdt_layout_override`, genre `form`) : disposition et retouches de champ, par-dessus le YAML. */
export interface FormOverride {
  layout?: LayoutSection[]
  fields?: Record<string, FieldTweak>
  /** Valeurs ajoutées par l'organisation aux Select déclarés par le type. */
  options?: Record<string, string[]>
  added?: Array<{
    fieldname: string
    fieldtype: string
    label?: string
    description?: string
    required?: boolean
    options?: string[]
    decimals?: number
    in_list_view?: boolean
  }>
}

/** Ce qu'une organisation RESSERRE sur une transition (genre `workflow`, process/programme.md §3.6) : jamais un desserrage. */
export interface TransitionTweak {
  closed?: boolean
  condition?: string
  not_owner?: boolean
  /** L'automatisation (flux xflow) lancée après la transition, quand l'application n'en lance pas. */
  flow?: string
}

/** Une transition qu'une ORGANISATION ajoute au circuit : elle s'ouvre par un droit que le type déclare déjà (`grant_choices`). */
export interface AddedTransition extends WorkflowTransition {
  grant: string
}

/** Habillage d'automate : des retouches par ACTION sur les transitions du YAML, et les états et transitions que l'organisation AJOUTE. */
export interface WorkflowOverride {
  transitions?: Record<string, TransitionTweak>
  states?: WorkflowState[]
  added?: AddedTransition[]
}

/** Habillage d'un espace de travail (genre `workspace`) : le corps d'un espace, sans `name`/`schema_version` (ils viennent de la cible). */
export interface WorkspaceOverride {
  label?: string
  icon?: string | null
  description?: string | null
  order?: number
  blocks?: WorkspaceBlock[]
}
