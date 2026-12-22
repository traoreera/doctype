import { computed } from 'vue'
import { isFrozen } from '@/lib/docstatus'
import { fieldStates } from '@/lib/form'
import { SUBMITTED } from '@/lib/types'
import type { FormState } from './useFormState'

/** Ce que CET utilisateur peut faire de CE document, d'après ses droits, l'état du document et sa définition (le serveur reste l'autorité). */
export function useFormRights(page: FormState) {
  const { props, meta, record, values, saved, isNew } = page

  const states = computed(() => (meta.value ? fieldStates(meta.value, values.value, saved.value, record.value?.docstatus ?? 0) : {}))
  /** Un document soumis ou annulé est figé : ni saisie, ni enregistrement, ni suppression (le serveur le refuse aussi). */
  const frozen = computed(() => isFrozen(record.value))
  /** Un document SOUMIS dont certains champs restent modifiables (`allow_on_submit`) : on peut l'enregistrer, le serveur ne laisse bouger que ceux-là. */
  const editableAfterSubmit = computed(() => record.value?.docstatus === SUBMITTED && !!meta.value?.fields.some((f) => f.allow_on_submit) && meta.value.rights.write !== 'none')
  const writable = computed(() => (!frozen.value || editableAfterSubmit.value) && (isNew.value ? meta.value?.rights.create : meta.value?.rights.write) !== 'none')
  const canDelete = computed(() => !isNew.value && !frozen.value && meta.value?.rights.delete !== 'none')
  const canDuplicate = computed(
    () => !isNew.value && !props.embedded && !meta.value?.single && !meta.value?.virtual && meta.value?.naming !== 'owner' && meta.value?.rights.create !== 'none',
  )
  const canRename = computed(() => !isNew.value && !frozen.value && !props.embedded && !!meta.value?.allow_rename && meta.value?.rights.write !== 'none')
  // Imprimer exige le droit `print` en plus de la lecture. Un document NEUF n'a rien à imprimer, et un type unique ou virtuel ne s'imprime pas.
  const canPrint = computed(() => !isNew.value && !!record.value && !!meta.value && meta.value.rights.print !== undefined && meta.value.rights.print !== 'none' && !meta.value.single && !meta.value.virtual)
  const submittable = computed(() => !!meta.value?.submittable && !isNew.value)

  return { states, frozen, editableAfterSubmit, writable, canDelete, canDuplicate, canRename, canPrint, submittable }
}

export type FormRights = ReturnType<typeof useFormRights>
