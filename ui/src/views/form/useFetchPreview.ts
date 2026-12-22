import { fetchDependents, fetchSource } from '@/lib/form'
import type { FieldMeta } from '@/lib/types'
import { useLinks } from '@/stores/links'

/**
 * Les champs `fetch_from` suivent le Link qui les fournit : on lit le document choisi et on montre ce qu'il contient, avant même d'enregistrer.
 * Le serveur les recalcule de toute façon à l'écriture (ce que le navigateur montre ici n'est qu'un aperçu).
 *
 * La même lecture sert un champ du document, une cellule de table et une copie : `apply` dit où poser la valeur, `still` si le lien est
 * encore celui qu'on a lu.
 */
export function useFetchPreview() {
  const links = useLinks()
  return async function previewFetch(fields: readonly FieldMeta[], linkName: string, value: unknown, apply: (fieldname: string, v: unknown) => void, still: () => boolean): Promise<void> {
    const deps = fetchDependents(fields, linkName)
    if (!deps.length) return
    const link = fields.find((f) => f.fieldname === linkName)
    const target = typeof link?.options === 'string' ? link.options : ''
    if (typeof value !== 'string' || !value || !target) return void deps.forEach((d) => apply(d.fieldname, null))
    await links.resolve(target, [value], { data: true })
    if (!still()) return // le lien a encore changé pendant la lecture
    for (const d of deps) apply(d.fieldname, links.field(target, value, fetchSource(d)) ?? null)
  }
}
