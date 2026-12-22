import { useConfirm } from 'primevue/useconfirm'
import { watch } from 'vue'
import { useRoute } from 'vue-router'
import { describeError, useNotify } from '@/composables/useNotify'
import { t } from '@/i18n'
import { ApiError } from '@/lib/api'
import { useServices } from '@/lib/services'
import { useMeta } from '@/stores/meta'
import { draftSource, readDraft } from './draftSource'
import type { FormState } from './useFormState'

/** Lire et relire le document de la page. */
export function useFormLoading(page: FormState) {
  const { props, meta, record, loading, loadError, copiedFrom, mappedFrom, init, anchor, arrive } = page
  const { api } = useServices()
  const metaStore = useMeta()
  const route = useRoute()
  const confirm = useConfirm()
  const notify = useNotify()

  // Ce composant sert TOUS les documents (la route change, l'instance reste) : une réponse qui arrive après qu'on a changé de
  // page ne doit jamais toucher la page où l'on est. Chaque chargement porte un numéro ; seul le dernier a le droit d'écrire.
  let loadTicket = 0

  async function load(): Promise<void> {
    const mine = ++loadTicket
    const { doctype, name } = props
    loading.value = true
    loadError.value = null
    try {
      const m = await metaStore.get(doctype)
      if (mine !== loadTicket) return
      if (name === null) {
        const source = draftSource(route.query)
        if (!source) return init(m, null)
        const draft = await readDraft(api, m, doctype, source)
        if (mine !== loadTicket) return
        init(m, null, draft.values)
        if (draft.copiedFrom) copiedFrom.value = draft.copiedFrom
        if (draft.mappedFrom) mappedFrom.value = draft.mappedFrom
        if ('error' in draft) notify.error(draft.error)
        return
      }
      const rec = await api.get(doctype, name)
      if (mine !== loadTicket) return
      init(m, rec)
    } catch (e) {
      if (mine !== loadTicket) return
      meta.value = null
      record.value = null
      if (e instanceof ApiError && e.status === 404) loadError.value = { title: t.form.notFound, detail: t.form.notFoundDetail }
      else loadError.value = { title: t.errors.generic, detail: describeError(e) }
    } finally {
      if (mine === loadTicket) loading.value = false
    }
  }
  watch(
    () => [props.doctype, props.name, route.query] as const,
    ([doctype, name], old) => {
      // Sur un formulaire neuf, une autre `?…` est une autre source ; sur un document déjà ouvert, elle ne change rien à ce qu'on y tape.
      if (old && name !== null && doctype === old[0] && name === old[1]) return
      if (arrive()) return load()
      loadTicket++ // le document créé est déjà à l'écran : rien à relire, et une lecture encore en route ne doit pas l'écraser
      loading.value = false
    },
    { immediate: true },
  )

  /** Relit le document affiché, sans changer d'onglet (demandé par une extension, ou par le bandeau « modifié ailleurs »). */
  async function reloadRecord(): Promise<void> {
    if (!meta.value || !record.value) return
    const mine = ++loadTicket // comme `load` : une relecture tardive ne doit pas réécrire la page où l'utilisateur est allé entre-temps
    const { doctype } = props
    const m = meta.value
    const rec = await api.get(doctype, record.value.name)
    if (mine !== loadTicket || props.doctype !== doctype || props.name !== rec.name) return
    init(m, rec, undefined, true)
  }

  /** Le serveur a refusé parce que le document a changé : on propose de le relire. */
  function askReload(stale = false): void {
    const { here } = anchor()
    confirm.require({
      header: stale ? t.form.staleTitle : t.form.conflictTitle,
      message: stale ? t.form.stale : t.form.conflict,
      icon: 'pi pi-exclamation-triangle',
      acceptLabel: t.reload,
      rejectLabel: t.cancel,
      rejectProps: { severity: 'secondary', text: true },
      accept: () => {
        if (here()) return load()
      },
    })
  }

  return { reloadRecord, askReload, currentTicket: () => loadTicket }
}

export type FormLoading = ReturnType<typeof useFormLoading>
