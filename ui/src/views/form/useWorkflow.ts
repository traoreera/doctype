import { useConfirm } from 'primevue/useconfirm'
import { computed, ref, watch } from 'vue'
import { describeError, useNotify } from '@/composables/useNotify'
import { t } from '@/i18n'
import { actionLabel, stateLabel } from '@/lib/format'
import { useServices } from '@/lib/services'
import type { AvailableTransition, AvailableTransitions, DocRecord, DocTypeMeta } from '@/lib/types'
import type { Anchor, FormState } from './useFormState'

/**
 * Workflow : ce que CET utilisateur peut faire sur CE document, demandé au serveur.
 *
 * Le Desk ne peut pas en juger : le jeton d'xauth ne porte pas les grants, et `not_owner` dépend du document. On relit donc
 * à chaque version (après un enregistrement comme après une transition), et jamais sur un document neuf.
 */
export function useWorkflow(page: FormState) {
  const { props, meta, record, isNew, saving, banner, init, anchor } = page
  const { api } = useServices()
  const confirm = useConfirm()
  const notify = useNotify()

  const flow = ref<AvailableTransitions | null>(null)
  let flowTicket = 0
  async function loadFlow(): Promise<void> {
    const rec = record.value
    if (!meta.value?.workflow || !rec || isNew.value) {
      flow.value = null
      return
    }
    const mine = ++flowTicket
    const target = { doctype: props.doctype, name: rec.name }
    try {
      const answer = await api.transitions(target.doctype, target.name)
      if (mine === flowTicket && props.doctype === target.doctype && record.value?.name === target.name) flow.value = answer
    } catch {
      if (mine === flowTicket) flow.value = null // pas de boutons plutôt qu'un bouton qui échouera
    }
  }
  watch(() => [record.value?.name, record.value?.version, meta.value?.name] as const, () => void loadFlow(), { immediate: true })

  // Le document que le serveur vient de rendre est la source la plus fraîche (une transition le met à jour avant que la
  // relecture des actions ouvertes n'arrive) ; l'état des transitions ne sert que de repli.
  const flowState = computed(() => record.value?.workflow_state ?? flow.value?.state ?? null)

  /** La question porte sur CE document, dans la version qu'on a sous les yeux : on les retient en la posant, jamais au moment de la réponse. */
  function confirmFlow(action: AvailableTransition): void {
    const m = meta.value
    const rec = record.value
    if (!m || !rec) return
    const asked = anchor()
    confirm.require({
      header: actionLabel(m, action.action),
      message: t.form.confirmTransition(actionLabel(m, action.action), stateLabel(m, action.to), action.docstatus !== 0),
      icon: 'pi pi-exclamation-triangle',
      acceptLabel: actionLabel(m, action.action),
      rejectLabel: t.cancel,
      acceptProps: { severity: action.docstatus === 2 ? 'danger' : 'primary' },
      rejectProps: { severity: 'secondary', text: true },
      accept: () => void runFlow(action, m, rec, asked),
    })
  }

  async function runFlow(action: AvailableTransition, m: DocTypeMeta, rec: DocRecord, { target, here }: Anchor): Promise<void> {
    if (here()) {
      if (saving.value) return
      banner.value = null
      saving.value = true
    }
    try {
      const moved = await api.transition(target.doctype, rec.name, action.action, rec.version)
      notify.success(actionLabel(m, action.action))
      if (!here()) return // la transition est faite, mais l'utilisateur est déjà ailleurs : on ne touche pas à ce qu'il regarde
      init(m, moved, undefined, true)
      await loadFlow()
    } catch (e) {
      if (!here()) return void notify.error(e)
      banner.value = describeError(e) // le serveur reste l'autorité : état changé entre-temps, droit retiré, document figé
      notify.error(e)
    } finally {
      if (here()) saving.value = false
    }
  }

  return { flow, flowState, confirmFlow }
}
