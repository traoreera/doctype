/** L'automate métier d'un type (process/programme.md §3.2) : ce qu'il déclare, et ce que l'utilisateur peut y faire maintenant. */

/** Un état du workflow et l'état de document qu'il impose (0 brouillon, 1 soumis, 2 annulé). */
export interface WorkflowState {
  name: string
  docstatus?: 'draft' | 'submitted' | 'cancelled'
}

/** Une transition déclarée. Le Desk ne juge PAS qui peut la faire : il demande au serveur (`api.transitions`). */
export interface WorkflowTransition {
  action: string
  from: string
  to: string
  not_owner?: boolean
  /** Condition métier jugée par le SERVEUR sur le document stocké : le Desk ne l'évalue pas, il lit `api.transitions`. */
  condition?: string
  description?: string
  /** Le flux xflow que la transition lance après son commit (`flows.py`). */
  flow?: string
}

export interface WorkflowDef {
  states: WorkflowState[]
  transitions: WorkflowTransition[]
}

/** Ce que l'utilisateur peut faire sur CE document, maintenant : le serveur seul le sait (grants hors du jeton, `not_owner`). */
export interface AvailableTransition {
  action: string
  to: string
  docstatus: number
  description?: string
}

export interface AvailableTransitions {
  state: string | null
  docstatus?: number
  version?: number
  transitions: AvailableTransition[]
}
