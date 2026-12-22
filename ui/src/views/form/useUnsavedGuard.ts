import { useConfirm } from 'primevue/useconfirm'
import { onBeforeUnmount, onMounted } from 'vue'
import { onBeforeRouteLeave } from 'vue-router'
import { t } from '@/i18n'
import { askToLeave } from '@/lib/questions'
import type { FormState } from './useFormState'

/** La garde des modifications : quitter la page ou l'onglet demande d'abord. Et Ctrl+S enregistre. */
export function useUnsavedGuard({ touched, saving }: FormState, save: () => Promise<void>): void {
  const confirm = useConfirm()

  onBeforeRouteLeave(() => {
    if (!touched.value || saving.value) return true
    return askToLeave(confirm, t.form.unsaved)
  })

  function beforeUnload(e: BeforeUnloadEvent): void {
    if (touched.value) e.preventDefault()
  }
  function onKey(e: KeyboardEvent): void {
    if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === 's') {
      e.preventDefault()
      void save()
    }
  }
  onMounted(() => {
    window.addEventListener('beforeunload', beforeUnload)
    window.addEventListener('keydown', onKey)
  })
  onBeforeUnmount(() => {
    window.removeEventListener('beforeunload', beforeUnload)
    window.removeEventListener('keydown', onKey)
  })
}
