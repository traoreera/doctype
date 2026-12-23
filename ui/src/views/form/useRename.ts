import { ref, watch } from 'vue'
import { useRouter } from 'vue-router'
import { useNotify } from '@/composables/useNotify'
import { t } from '@/i18n'
import { ApiError } from '@/lib/api'
import { useServices } from '@/lib/services'
import type { FormState } from './useFormState'

/** Renommer le document ouvert (`allow_rename`) : l'état du dialogue et l'envoi. */
export function useRename(page: FormState) {
  const { props, record, values, saved, touched, anchor } = page
  const { api } = useServices()
  const router = useRouter()
  const notify = useNotify()

  const visible = ref(false)
  const draft = ref('')
  const busy = ref(false)
  const error = ref<string | null>(null)

  function open(): void {
    // Renommer relit le document sous son nouveau nom : une saisie en cours partirait avec l'ancien.
    if (touched.value) return void notify.warn(t.form.renameSaveFirst)
    draft.value = record.value?.name ?? ''
    error.value = null
    visible.value = true
  }

  // La boîte appartient au document pour lequel on l'a ouverte : changer de page la referme. Un envoi encore en vol ne bloque pas la page
  // suivante (comme `saving` au chargement).
  watch(
    () => `${props.doctype}/${props.name}`,
    () => {
      visible.value = false
      busy.value = false
      error.value = null
    },
  )

  async function rename(): Promise<void> {
    const current = record.value
    const next = draft.value.trim()
    if (!current || busy.value) return
    if (!next || next === current.name) {
      error.value = next ? t.form.renameSame : t.form.required
      return
    }
    busy.value = true
    error.value = null
    const { target, here } = anchor()
    try {
      const renamed = await api.rename(target.doctype, current.name, next)
      notify.success(t.form.renamedToast)
      if (!here()) return // renommé, mais l'utilisateur est déjà ailleurs : on ne l'y ramène pas
      visible.value = false
      // Le document porte un autre nom : les titres résolus et les récents l'ignorent encore, la route suit le nouveau nom.
      saved.value = { ...values.value }
      await router.replace({ name: 'form', params: { doctype: target.doctype, name: renamed.name } })
    } catch (e) {
      if (!here()) return void notify.error(e)
      if (e instanceof ApiError && (e.status === 422 || e.status === 409)) error.value = e.details[0]?.msg ?? e.message
      else notify.error(e)
    } finally {
      if (here()) busy.value = false
    }
  }

  return { visible, draft, busy, error, open, rename }
}

export type Rename = ReturnType<typeof useRename>
