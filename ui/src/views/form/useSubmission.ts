import { useConfirm } from 'primevue/useconfirm'
import { computed } from 'vue'
import { useRouter } from 'vue-router'
import { useNotify } from '@/composables/useNotify'
import { t } from '@/i18n'
import { ApiError } from '@/lib/api'
import { transitionsFor } from '@/lib/docstatus'
import { useServices } from '@/lib/services'
import type { DocRecord, DocTypeMeta } from '@/lib/types'
import type { FormErrors } from './useFormErrors'
import type { FormLoading } from './useFormLoading'
import type { Anchor, FormState } from './useFormState'

/** Soumission, annulation, amendement : les transitions passent par le serveur seul, lui seul sait si le stock le permet, si le document est encore à jour. */
export function useSubmission(page: FormState, { showRefusal }: FormErrors, { askReload }: FormLoading) {
  const { meta, record, saving, banner, errors, init, anchor } = page
  const { api } = useServices()
  const router = useRouter()
  const confirm = useConfirm()
  const notify = useNotify()

  const transitions = computed(() => transitionsFor(meta.value, record.value))

  async function transition(kind: 'submit' | 'cancel', m: DocTypeMeta, current: DocRecord, { target, here }: Anchor): Promise<void> {
    if (here()) {
      if (saving.value) return
      banner.value = null
      errors.value = {}
      saving.value = true
    }
    try {
      const next = kind === 'submit' ? await api.submit(target.doctype, current.name, current.version) : await api.cancel(target.doctype, current.name, current.version)
      notify.success(kind === 'submit' ? t.form.submittedToast : t.form.cancelledToast)
      if (here()) init(m, next, undefined, true)
    } catch (e) {
      if (!here()) return void notify.error(e)
      if (e instanceof ApiError && (e.isConflict || e.isStale)) return askReload(e.isStale)
      // Un refus du métier (stock insuffisant…) : son message est écrit pour l'utilisateur, sa ligne en cause est signalée.
      if (e instanceof ApiError && (e.status === 422 || e.code.startsWith('hook_'))) showRefusal(e, m)
      else notify.error(e)
    } finally {
      if (here()) saving.value = false
    }
  }

  /** La question porte sur CE document, dans la version qu'on a sous les yeux : on les retient en la posant, jamais au moment de la réponse. */
  function confirmTransition(kind: 'submit' | 'cancel'): void {
    const m = meta.value
    const current = record.value
    if (!m || !current) return
    const asked = anchor()
    confirm.require({
      header: kind === 'submit' ? t.form.submit : t.form.cancelDocument,
      message: kind === 'submit' ? t.form.confirmSubmit : t.form.confirmCancel,
      icon: 'pi pi-exclamation-triangle',
      acceptLabel: kind === 'submit' ? t.form.submit : t.form.cancelDocument,
      rejectLabel: t.cancel,
      acceptProps: { severity: kind === 'cancel' ? 'danger' : 'primary' },
      rejectProps: { severity: 'secondary', text: true },
      accept: () => void transition(kind, m, current, asked),
    })
  }

  async function amend(): Promise<void> {
    const current = record.value
    if (!current || saving.value) return
    banner.value = null
    saving.value = true
    const { target, here } = anchor()
    try {
      const copy = await api.amend(target.doctype, current.name)
      notify.success(t.form.amendedToast)
      if (here()) await router.push({ name: 'form', params: { doctype: target.doctype, name: copy.name } })
    } catch (e) {
      if (!here()) return void notify.error(e)
      if (e instanceof ApiError && e.isStale) return askReload(true)
      notify.error(e)
    } finally {
      if (here()) saving.value = false
    }
  }

  return { transitions, confirmTransition, amend }
}
