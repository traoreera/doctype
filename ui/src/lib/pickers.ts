/**
 * Les aides à la saisie (`picker`) d'un champ Texte : un type de document, un champ, un membre… se CHOISIT au lieu de se taper.
 * La valeur gardée est la même qu'à la frappe (un nom technique, une adresse), et le serveur la juge comme avant : rien n'est permis par un picker.
 */
import type { DocTypeMeta, DocTypeSummary, FieldMeta, FieldType } from './types'

/** Une ligne d'une liste de choix : la valeur gardée, et ce qu'on lit. */
export interface Choice {
  value: string
  label: string
  /** En second, plus discret : le module d'un type, la nature d'un champ. */
  hint?: string
  icon?: string | null
}

const text = (v: unknown): string | null => (typeof v === 'string' && v ? v : null)

/** Le type de document dont ce champ dépend (`picker_from`), lu dans SON conteneur : la fiche, la ligne ou la saisie rapide. */
export const pickerTarget = (f: FieldMeta, container: Readonly<Record<string, unknown>>): string | null => (f.picker_from ? text(container[f.picker_from]) : null)

/**
 * Les types qu'on propose : ceux qui ont une liste de documents stockés ici. `own` : le type de la fiche elle-même (une règle ne porte pas
 * sur les règles). Un réglage (`single`) n'a pas de liste, mais une règle de notification peut le surveiller, et elle seule.
 */
export function pickableDoctypes(summaries: readonly DocTypeSummary[], own?: string): DocTypeSummary[] {
  const singles = own === 'Notification Rule'
  return summaries.filter((d) => (singles || !d.single) && !d.virtual && d.name !== own).sort((a, b) => a.label.localeCompare(b.label) || a.name.localeCompare(b.name))
}

/** Les champs qu'on propose : visibles, ni table ni secret, ni réservés (`access` : leur valeur ne doit pas partir vers d'autres). */
export function pickableFields(meta: DocTypeMeta, types?: readonly FieldType[]): FieldMeta[] {
  return meta.fields.filter((f) => !f.hidden && !f.access && f.fieldtype !== 'Table' && f.fieldtype !== 'Password' && (!types?.length || types.includes(f.fieldtype)))
}

// ── Modèles de message ──────────────────────────────────────────────────────

/** Ce qui ne se cite pas dans un message en texte brut (miroir de `notification_rules.UNQUOTABLE_TYPES`). */
const UNQUOTABLE: readonly FieldType[] = ['Password', 'Table', 'JSON', 'TextEditor', 'Image', 'Attach']
export const quotableFields = (meta: DocTypeMeta): FieldMeta[] => pickableFields(meta).filter((f) => !UNQUOTABLE.includes(f.fieldtype))

/** Les variables communes à tous les types, dans l'ordre où on les propose. */
export const TEMPLATE_WORDS = ['name', 'doctype', 'actor', 'event', 'link'] as const
export type TemplateWord = (typeof TEMPLATE_WORDS)[number]
export const isTemplateWord = (v: string): v is TemplateWord => (TEMPLATE_WORDS as readonly string[]).includes(v)

/** Un morceau d'un modèle : du texte, ou une variable (`name`, `doc.total`). */
export type TemplatePart = { text: string } | { variable: string }

export function templateParts(source: string): TemplatePart[] {
  const out: TemplatePart[] = []
  let at = 0
  for (const m of source.matchAll(/\{\{([^{}]*)\}\}/g)) {
    if (m.index > at) out.push({ text: source.slice(at, m.index) })
    out.push({ variable: m[1]!.trim() })
    at = m.index + m[0].length
  }
  if (at < source.length) out.push({ text: source.slice(at) })
  return out
}

/** Pose `{{ variable }}` à la place de la sélection, et rend où remettre le curseur (juste après). */
export function insertVariable(source: string, variable: string, start: number, end: number): { text: string; caret: number } {
  const token = `{{ ${variable} }}`
  return { text: source.slice(0, start) + token + source.slice(end), caret: start + token.length }
}
