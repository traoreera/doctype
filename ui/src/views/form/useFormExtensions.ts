import { computed } from 'vue'
import { useExtensions, type Owned } from '@/extensions/host'
import type { FormAction, FormContext } from '@/extensions/types'
import type { FormLoading } from './useFormLoading'
import type { FormState } from './useFormState'

/** Extensions du Desk (D28) : actions et panneaux que des plugins ajoutent à cette fiche. */
export function useFormExtensions(page: FormState, { reloadRecord }: FormLoading) {
  const { props, meta, record, values, loading, touched, changedElsewhere } = page
  const extensions = useExtensions()

  /** Le contexte d'une extension : seulement quand la fiche montre CE document (pendant un changement de page, meta et record sont encore
   * ceux du document précédent : ni ses actions ni ses panneaux ne doivent alors s'évaluer ou s'afficher). */
  const extContext = computed<FormContext | null>(() => {
    if (!meta.value || meta.value.name !== props.doctype || loading.value) return null
    if (props.name !== null && record.value?.name !== props.name) return null
    return { doctype: props.doctype, name: props.name, record: record.value, meta: meta.value, values: values.value }
  })
  const extActions = computed(() => (extContext.value && !props.embedded ? extensions.formActions(extContext.value) : []))
  const extPrimary = computed(() => extActions.value.filter((a) => a.primary))
  /** Un panneau parle d'un document ENREGISTRÉ (il le lit par l'API) : pas sur un brouillon jamais sauvé ni sur un réglage. */
  const extPanels = computed(() => (extContext.value && record.value && record.value.version > 0 && !props.embedded && !meta.value?.single ? extensions.formPanels(extContext.value) : []))

  /** Une extension vient d'écrire et demande de relire. Si l'on tape au même moment, la saisie reste et le bandeau propose de relire, comme en temps réel. */
  async function reload(): Promise<void> {
    if (touched.value) changedElsewhere.value = true
    else await reloadRecord()
  }

  function runExtension(action: Owned<FormAction>): void {
    const ctx = extContext.value
    if (ctx) void extensions.run(action.extension, (tools) => action.run({ ...ctx, ...tools, reload }))
  }

  return { extActions, extPrimary, extPanels, runExtension }
}

export type FormExtensions = ReturnType<typeof useFormExtensions>
