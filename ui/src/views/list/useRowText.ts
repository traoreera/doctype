import type { Ref } from 'vue'
import { formatCell } from '@/lib/format'
import type { DocRecord, DocTypeMeta, FieldMeta } from '@/lib/types'
import { unitOf } from '@/lib/units'
import { useLinks } from '@/stores/links'

/** Le TEXTE d'une ligne, le même en tableau, en cartes et en galerie : celui d'une cellule (unité comprise) et le titre du document. */
export function useRowText(meta: Readonly<Ref<DocTypeMeta | null>>) {
  const links = useLinks()

  function cell(field: FieldMeta, r: DocRecord): string {
    const v = r.data[field.fieldname]
    if (field.fieldtype === 'Link' && typeof v === 'string' && typeof field.options === 'string') return links.title(field.options, v)
    const text = formatCell(field, v)
    const unit = text && meta.value ? unitOf(field, meta.value.fields, r.data, links.field) : null
    return unit ? `${text} ${unit}` : text
  }

  function title(r: DocRecord): string {
    const f = meta.value?.title_field
    const v = f ? r.data[f] : undefined
    return typeof v === 'string' && v ? v : r.name
  }

  return { cell, title }
}
