import { onBeforeUnmount, onMounted } from 'vue'
import { useLeaveGuard } from '@/composables/useLeaveGuard'
import { t } from '@/i18n'
import type { FormState } from './useFormState'

/** La garde des modifications : quitter la page, ouvrir une autre fiche ou fermer l'onglet demande d'abord. Et Ctrl+S enregistre. */
export function useUnsavedGuard({ props, touched, saving, loading, departing }: FormState, save: () => Promise<void>): void {
  // Pendant qu'une autre fiche se charge, l'écran montre encore la précédente : sa saisie est déjà enregistrée ou abandonnée, on n'en reparle pas.
  useLeaveGuard(() => touched.value && !loading.value, t.form.unsaved, {
    sending: () => saving.value,
    leaving: departing,
    // Un formulaire neuf se relit aussi quand sa source change (`?copy=`, `?from=`) ; une fiche ouverte, non. Dans Paramètres, la page demande elle-même.
    loses: props.embedded ? false : (to, from) => to.path !== from.path || (props.name === null && to.fullPath !== from.fullPath),
  })

  function onKey(e: KeyboardEvent): void {
    if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === 's') {
      e.preventDefault()
      void save()
    }
  }
  onMounted(() => window.addEventListener('keydown', onKey))
  onBeforeUnmount(() => window.removeEventListener('keydown', onKey))
}
