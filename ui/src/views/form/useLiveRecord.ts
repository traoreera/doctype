import { useLiveDoctype } from '@/composables/useLive'
import { useServices } from '@/lib/services'
import type { DocRecord } from '@/lib/types'
import type { FormLoading } from './useFormLoading'
import type { FormState } from './useFormState'

/**
 * Temps réel : un document de ce type a changé quelque part. On relit le MIEN (avec mes droits) ; s'il a une version plus récente, une
 * page intacte suit en silence, une page en cours de saisie le dit sans rien écraser.
 */
export function useLiveRecord(page: FormState, { reloadRecord, currentTicket }: FormLoading) {
  const { props, meta, record, isNew, saving, touched, changedElsewhere, init } = page
  const { api } = useServices()

  useLiveDoctype(() => props.doctype, () => void onLiveChange())
  async function onLiveChange(): Promise<void> {
    const rec = record.value
    if (!meta.value || !rec || rec.version <= 0 || isNew.value || saving.value) return
    const mine = currentTicket()
    let fresh: DocRecord
    try {
      fresh = await api.get(props.doctype, rec.name)
    } catch {
      return // supprimé ou plus lisible : la prochaine action le dira
    }
    if (mine !== currentTicket() || record.value?.name !== fresh.name || fresh.version <= (record.value?.version ?? 0)) return
    if (touched.value) changedElsewhere.value = true
    else init(meta.value, fresh, undefined, true)
  }

  async function reloadElsewhere(): Promise<void> {
    changedElsewhere.value = false
    await reloadRecord()
  }

  return { reloadElsewhere }
}
