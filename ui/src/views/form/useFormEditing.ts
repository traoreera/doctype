import { watch } from 'vue'
import { cellKey, childOf, type Row, type Values } from '@/lib/form'
import type { FieldMeta } from '@/lib/types'
import { unitLinks, unitOf } from '@/lib/units'
import { useLinks } from '@/stores/links'
import type { FormLayout } from './useFormLayout'
import type { FormState } from './useFormState'
import { useFetchPreview } from './useFetchPreview'

/** La saisie : ce qu'un champ (ou une cellule) qui change entraîne dans le reste de la fiche. */
export function useFormEditing(page: FormState, { fieldOf }: FormLayout) {
  const { meta, values, errors } = page
  const links = useLinks()
  const previewFetch = useFetchPreview()

  /** Les unités (« kg ») viennent des documents que les champs Link désignent : on les lit dès que ces liens changent. */
  watch(values, (v) => {
    if (!meta.value) return
    for (const [target, names] of unitLinks(meta.value.fields, [v])) void links.resolve(target, names, { data: true })
  })
  const unitFor = (f: FieldMeta) => (meta.value ? unitOf(f, meta.value.fields, values.value, links.field) : null)

  /** DynamicLink : le DocType que le champ de type désigne en ce moment (`null` tant qu'on ne l'a pas choisi). */
  const dynamicTarget = (f: FieldMeta): string | null => {
    if (f.fieldtype !== 'DynamicLink' || typeof f.options !== 'string') return null
    const v = values.value[f.options]
    return typeof v === 'string' && v ? v : null
  }

  function edit(name: string, value: unknown): void {
    const next: Values = { ...values.value, [name]: value }
    // Un DynamicLink dépend du champ qui dit DANS quel type de document chercher : changer ce type efface la valeur, qui ne signifie plus rien.
    for (const f of meta.value?.fields ?? []) if (f.fieldtype === 'DynamicLink' && f.options === name) next[f.fieldname] = null
    values.value = next
    if (meta.value && fieldOf(name)?.fieldtype === 'Link') {
      void previewFetch(meta.value.fields, name, value, (fn, v) => (values.value = { ...values.value, [fn]: v }), () => values.value[name] === value)
    }
    // L'erreur d'un champ disparaît dès qu'on le corrige ; pour un champ Table, celles de ses cellules (`items.0.qty`) aussi.
    const prefix = `${name}.`
    const stale = Object.keys(errors.value).filter((k) => k === name || k.startsWith(prefix))
    if (stale.length) errors.value = Object.fromEntries(Object.entries(errors.value).filter(([k]) => !stale.includes(k)))
  }

  /** Une cellule d'un champ Table : on remplace la ligne, et seule l'erreur de cette cellule disparaît. */
  function editCell(table: string, i: number, col: string, value: unknown): void {
    const child = meta.value && fieldOf(table) ? childOf(meta.value, fieldOf(table)!) : undefined
    const rows = (values.value[table] as Row[]).map((r, j) => {
      if (j !== i) return r
      const next: Row = { ...r, [col]: value }
      for (const cf of child?.fields ?? []) if (cf.fieldtype === 'DynamicLink' && cf.options === col) next[cf.fieldname] = null
      return next
    })
    values.value = { ...values.value, [table]: rows }
    if (child && child.fields.find((c) => c.fieldname === col)?.fieldtype === 'Link') {
      const setCell = (fn: string, v: unknown) => {
        const list = values.value[table] as Row[]
        if (list[i]) values.value = { ...values.value, [table]: list.map((r, j) => (j === i ? { ...r, [fn]: v } : r)) }
      }
      void previewFetch(child.fields, col, value, setCell, () => (values.value[table] as Row[])[i]?.[col] === value)
    }
    const key = cellKey(table, i, col)
    if (errors.value[key]) errors.value = Object.fromEntries(Object.entries(errors.value).filter(([k]) => k !== key))
  }

  return { unitFor, dynamicTarget, edit, editCell }
}
