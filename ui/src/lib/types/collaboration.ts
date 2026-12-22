/** Ce qui entoure un document sans être dans ses données : commentaires, assignations, pièces jointes, partages, étiquettes. */

/** Une personne de l'organisation : `id` est l'identité (un UUID chez xauth, jamais fait pour être lu), `name` ce qu'on affiche (l'e-mail). */
export interface Person {
  id: string
  email: string | null
  name: string
}

export interface CommentItem {
  id: string
  doctype: string
  docname: string
  owner: string
  content: string
  edited: boolean
  creation: string
  modified: string
}

export type AssignmentStatus = 'open' | 'done' | 'cancelled'

export interface AssignmentItem {
  id: string
  doctype: string
  docname: string
  assignee: string
  assigned_by: string
  description: string | null
  due_date: string | null
  status: AssignmentStatus
  creation: string
  modified: string
  /** Présent dans « mes tâches » : le libellé du type du document. */
  doctype_label?: string
}

export interface AttachmentItem {
  id: string
  file_id: string
  owner: string
  creation: string
  filename: string
  content_type: string
  size: number
}

export interface Collab {
  comments: CommentItem[]
  assignments: AssignmentItem[]
  attachments: AttachmentItem[]
  /** Je peux assigner et joindre (j'écris ce document). */
  can_assign: boolean
  can_attach: boolean
  /** Mon identité : ce qui me désigne comme auteur ou assigné. */
  me: string
}

/** Un partage d'un document avec un membre (`write` : il peut aussi le modifier). */
export interface ShareItem {
  member: string
  write: boolean
  owner: string
  creation: string
}

export interface SharesResult {
  items: ShareItem[]
  /** L'appelant peut-il partager ou retirer un partage (il peut ÉCRIRE le document) ? Sinon il ne voit que le sien. */
  can_share: boolean
  me: string
}

/** Un document partagé avec moi (« Partagés avec moi »). */
export interface SharedDoc {
  doctype: string
  label: string
  name: string
  title: string | null
  write: boolean
  owner: string
  creation: string
}

/** Une étiquette en usage et son nombre de documents (lisibles, dans les filtres demandés). */
export interface TagCount {
  tag: string
  count: number
}

/** Ce que l'organisation peut utiliser pour prévenir (`GET /notification-choices`). Rien de secret : une raison lisible quand l'e-mail ne part pas. */
export interface NotificationChoices {
  channels: { name: string; label: string }[]
  email: { available: boolean; reason: string | null }
  /** L'adresse publique du Desk est connue : un e-mail peut donner un lien. */
  desk_url: boolean
  /** L'appelant peut écrire à un membre SANS citer de document. */
  can_message: boolean
}
