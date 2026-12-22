import { useConfirm } from 'primevue/useconfirm'
import { onBeforeUnmount, onMounted } from 'vue'
import { onBeforeRouteLeave } from 'vue-router'
import { t } from '@/i18n'
import type { FormState } from './useFormState'

/** La garde des modifications : quitter la page ou l'onglet demande d'abord. Et Ctrl+S enregistre. */
export function useUnsavedGuard({ touched, saving }: FormState, save: () => Promise<void>): void {
  const confirm = useConfirm()

  onBeforeRouteLeave(() => {
    if (!touched.value || saving.value) return true
    return new Promise<boolean>((resolve) => {
      confirm.require({
        header: t.form.unsavedTitle,
        message: t.form.unsaved,
        icon: 'pi pi-exclamation-triangle',
        acceptLabel: t.form.leave,
        rejectLabel: t.form.stay,
        rejectProps: { severity: 'secondary', text: true },
        accept: () => resolve(true),
        reject: () => resolve(false),
        onHide: () => resolve(false),
      })
    })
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
