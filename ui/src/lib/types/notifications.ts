/** Les règles de notification : ce qu'on peut y choisir, et ce qu'un essai répond. */
import type { DocData } from './documents'
import type { Person } from './collaboration'

/** L'e-mail peut-il partir de cette installation ? Sinon, pourquoi (en clair). */
export interface MailState {
  available: boolean
  reason: string | null
}

export interface NotificationChoices {
  /** Les canaux d'envoi que des plugins fournissent, en plus de la cloche et de l'e-mail. */
  channels: { name: string; label: string }[]
  email: MailState
  /** L'adresse publique du Desk est réglée : un e-mail peut porter un lien. */
  desk_url: boolean
  /** L'appelant peut écrire à un membre sans passer par un document. */
  can_message: boolean
}

export interface RuleTryInput {
  /** La règle telle qu'elle est À L'ÉCRAN, enregistrée ou non. */
  data: DocData
  /** Le document sur lequel l'essayer ; absent : le plus récent que l'appelant lit. */
  name?: string
  /** Envoyer ce rendu à l'appelant, et à lui seul. */
  send?: boolean
}

export interface RuleTryResult {
  document: { doctype: string; name: string } | null
  /** La condition est-elle vraie sur ce document (`null` : pas de document pour le dire) ? */
  matches: boolean | null
  /** Pourquoi rien ne partirait, ou pas à l'appelant. */
  reason: string | null
  recipients: Person[]
  subject: string
  message: string
  link: string | null
  bell: boolean
  email: MailState & { asked: boolean }
  channel: string | null
  sent: boolean
}
