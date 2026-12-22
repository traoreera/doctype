import type { FieldMeta } from '@/lib/types'

/** Ce que `FieldInput` donne à chaque aide à la saisie. La valeur est toujours le texte gardé (`null` : vide). */
export interface PickerProps {
  field: FieldMeta
  modelValue: unknown
  inputId: string
  invalid?: boolean
  /** Le type du document qui porte ce champ (celui de la fiche, même dans une ligne de table). */
  doctype?: string
  /** `picker_from` : le type de document choisi à côté (`null` tant qu'il ne l'est pas). */
  target?: string | null
}
