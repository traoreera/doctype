import { ref } from 'vue'
import { useRouter } from 'vue-router'
import { useNotify } from '@/composables/useNotify'
import { t } from '@/i18n'
import { ApiError } from '@/lib/api'
import { useServices } from '@/lib/services'
import type { FormState } from './useFormState'

/** Renommer le document ouvert (`allow_rename`) : l'état du dialogue et l'envoi. */
export function useRename(page: FormState) {
  const { props, record, values, saved } = page
  const { api } = useServices()
  const router = useRouter()
  const notify = useNotify()

  const visible = ref(false)
  const draft = ref('')
  const busy = ref(false)
  const error = ref<string | null>(null)

  function open(): void {
    draft.value = record.value?.name ?? ''
    error.value = null
    visible.value = true
  }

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
    try {
      const renamed = await api.rename(props.doctype, current.name, next)
      visible.value = false
      notify.success(t.form.renamedToast)
      // Le document porte un autre nom : les titres résolus et les récents l'ignorent encore, la route suit le nouveau nom.
      saved.value = { ...values.value }
      await router.replace({ name: 'form', params: { doctype: props.doctype, name: renamed.name } })
    } catch (e) {
      if (e instanceof ApiError && (e.status === 422 || e.status === 409)) error.value = e.details[0]?.msg ?? e.message
      else notify.error(e)
    } finally {
      busy.value = false
    }
  }

  return { visible, draft, busy, error, open, rename }
}

export type Rename = ReturnType<typeof useRename>
