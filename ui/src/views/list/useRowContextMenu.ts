import type { MenuItem } from 'primevue/menuitem'
import { useConfirm } from 'primevue/useconfirm'
import { computed, ref, type Ref } from 'vue'
import { useRouter } from 'vue-router'
import { useNotify } from '@/composables/useNotify'
import { t } from '@/i18n'
import { transitionsFor } from '@/lib/docstatus'
import { useHost } from '@/lib/host'
import { useServices } from '@/lib/services'
import type { DocRecord, DocTypeMeta } from '@/lib/types'
import type ActionMenu from './ActionMenu.vue'

interface RowGestures {
  open: (row: DocRecord) => void
  title: (row: DocRecord) => string
  /** Les actions d'extension de la ligne : elles suivent celles du Desk. */
  extra: (row: DocRecord) => MenuItem[]
  /** Un document a changé d'état : la page se relit. */
  changed: () => Promise<void>
}

/** Le clic droit sur une ligne : ouvrir, imprimer, dupliquer, soumettre, annuler. Sur le BUREAU seulement — le navigateur garde son propre menu. */
export function useRowContextMenu(doctype: () => string, meta: Readonly<Ref<DocTypeMeta | null>>, gestures: RowGestures) {
  const { api } = useServices()
  const confirm = useConfirm()
  const notify = useNotify()
  const router = useRouter()
  const host = useHost()
  const desktop = computed(() => host.kind === 'desktop')
  const contextHint = computed(() => (desktop.value ? t.list.contextHint : ''))
  const contextMenu = ref<InstanceType<typeof ActionMenu> | null>(null)
  const contextItems = ref<MenuItem[]>([])
  const printing = ref<{ name: string; label: string } | null>(null)
  const printVisible = ref(false)

  function openPrint(row: DocRecord): void {
    printing.value = { name: row.name, label: gestures.title(row) }
    printVisible.value = true
  }

  function confirmStatus(kind: 'submit' | 'cancel', row: DocRecord): void {
    const target = doctype() // retenu en posant la question : la liste a pu passer à un autre type quand la réponse arrive
    confirm.require({
      header: kind === 'submit' ? t.form.submit : t.form.cancelDocument,
      message: kind === 'submit' ? t.form.confirmSubmit : t.form.confirmCancel,
      icon: 'pi pi-exclamation-triangle',
      acceptLabel: kind === 'submit' ? t.form.submit : t.form.cancelDocument,
      rejectLabel: t.cancel,
      acceptProps: { severity: kind === 'cancel' ? 'danger' : 'primary' },
      rejectProps: { severity: 'secondary', text: true },
      accept: () => void changeStatus(kind, target, row),
    })
  }

  async function changeStatus(kind: 'submit' | 'cancel', target: string, row: DocRecord): Promise<void> {
    try {
      if (kind === 'submit') await api.submit(target, row.name, row.version)
      else await api.cancel(target, row.name, row.version)
      notify.success(kind === 'submit' ? t.form.submittedToast : t.form.cancelledToast)
      await gestures.changed()
    } catch (e) {
      notify.error(e)
    }
  }

  function contextItemsFor(row: DocRecord): MenuItem[] {
    const m = meta.value
    if (!m) return []
    const tr = transitionsFor(m, row)
    const items: MenuItem[] = [
      { label: t.list.contextOpen, icon: 'pi pi-pencil', testid: 'row-context-open', command: () => gestures.open(row) },
    ]
    if (!m.single && !m.virtual) {
      if (m.rights.print !== undefined && m.rights.print !== 'none') items.push({ label: t.print.menu, icon: 'pi pi-print', testid: 'row-context-print', command: () => openPrint(row) })
      if (m.naming !== 'owner' && m.rights.create !== 'none') {
        items.push({
          label: t.form.duplicate,
          icon: 'pi pi-clone',
          testid: 'row-context-duplicate',
          command: () => void router.push({ name: 'new', params: { doctype: doctype() }, query: { copy: row.name } }),
        })
      }
    }
    if (tr.submit || tr.cancel) {
      items.push({ separator: true })
      if (tr.submit) items.push({ label: t.form.submit, icon: 'pi pi-check-circle', testid: 'row-context-submit', command: () => confirmStatus('submit', row) })
      if (tr.cancel) items.push({ label: t.form.cancelDocument, icon: 'pi pi-ban', testid: 'row-context-cancel', command: () => confirmStatus('cancel', row) })
    }
    const exts = gestures.extra(row)
    if (exts.length) items.push({ separator: true }, ...exts)
    return items
  }

  function openContextMenu(event: Event, row: DocRecord): void {
    if (!desktop.value) return
    event.preventDefault()
    contextItems.value = contextItemsFor(row)
    if (contextItems.value.length) contextMenu.value?.show(event)
  }

  return { contextHint, contextMenu, contextItems, printing, printVisible, openContextMenu }
}
