import type { MenuItem } from 'primevue/menuitem'
import { useConfirm } from 'primevue/useconfirm'
import { computed, reactive, ref, type Ref } from 'vue'
import { useNotify } from '@/composables/useNotify'
import type { Visit } from '@/composables/useVisit'
import { t } from '@/i18n'
import { useServices } from '@/lib/services'
import type { DocTypeMeta, SavedView } from '@/lib/types'
import type { ListColumns } from './useListColumns'
import type { ListFilters } from './useListFilters'
import type { ListPage } from './useListPage'

/** Vues sauvegardées (phase C) : une configuration de liste (filtres, tri, colonnes), privée à l'utilisateur. La rejouer, l'enregistrer, la supprimer. */
export function useSavedViews(doctype: () => string, meta: Readonly<Ref<DocTypeMeta | null>>, { filters, page, columns, visit }: { filters: ListFilters; page: ListPage; columns: ListColumns; visit: Visit }) {
  const { api } = useServices()
  const confirm = useConfirm()
  const notify = useNotify()

  const all = ref<SavedView[]>([])
  /** Le nom de la vue appliquée, ou null : la liste « nue ». */
  const active = ref<string | null>(null)
  const showSave = ref(false)
  const saveName = ref('')
  const saveDefault = ref(false)
  const saveBusy = ref(false)

  let ticket = 0 // une réponse tardive (le type quitté) ne doit pas remplacer les vues du type ouvert depuis
  function reset(): void {
    ticket++
    all.value = []
    active.value = null
    showSave.value = false
    saveBusy.value = false // un enregistrement encore en vol appartient à la page qu'on quitte
  }

  async function load(): Promise<void> {
    const mine = ++ticket
    let found: SavedView[] = []
    try {
      found = await api.listViews(doctype())
    } catch {
      // un serveur plus ancien n'a pas la route : la liste reste utilisable
    }
    if (mine === ticket) all.value = found
  }

  /** Rejoue une vue : ses filtres, son tri et ses colonnes remplacent l'état courant. */
  function apply(v: SavedView): void {
    const m = meta.value
    if (!m) return
    filters.startFrom(m, v.config.filters ?? {})
    if (typeof v.config.order_by === 'string') page.sortField = v.config.order_by
    page.sortOrder = v.config.descending === false ? 1 : -1
    columns.picked = v.config.columns ?? null
    active.value = v.name
    filters.commit()
  }

  function openSave(): void {
    saveName.value = active.value ?? ''
    saveDefault.value = false
    showSave.value = true
  }

  async function save(): Promise<void> {
    const m = meta.value
    const name = saveName.value.trim()
    if (!m || !name) return
    saveBusy.value = true
    const here = visit.anchor()
    try {
      const target = active.value ?? name
      const saved = await api.saveView(doctype(), target, {
        label: name,
        kind: 'list',
        config: { columns: columns.picked ?? m.list_columns, filters: filters.applied, order_by: page.sortField, descending: page.sortOrder === -1 },
        is_default: saveDefault.value,
        previous: active.value && active.value !== target ? active.value : undefined,
      })
      notify.success(t.list.viewSaved)
      if (!here()) return // enregistrée, mais la liste montre déjà un autre type : cette vue n'est pas la sienne
      active.value = saved.name
      showSave.value = false
      await load()
    } catch (e) {
      notify.error(e)
    } finally {
      if (here()) saveBusy.value = false
    }
  }

  function removeActive(): void {
    const name = active.value
    if (!name) return
    // Retenus en posant la question, jamais au moment de la réponse : une vue du même nom peut exister sur le type ouvert depuis.
    const target = doctype()
    const here = visit.anchor()
    confirm.require({
      header: t.delete,
      message: t.list.confirmDeleteView(name),
      icon: 'pi pi-exclamation-triangle',
      acceptLabel: t.delete,
      rejectLabel: t.cancel,
      acceptProps: { severity: 'danger' },
      rejectProps: { severity: 'secondary', text: true },
      accept: async () => {
        try {
          await api.removeView(target, name)
          notify.success(t.list.viewDeleted)
          if (!here()) return
          active.value = null
          columns.picked = null
          await load()
        } catch (e) {
          notify.error(e)
        }
      },
    })
  }

  const menuItems = computed(() => {
    const items: MenuItem[] = all.value.map((v) => ({
      label: v.label,
      icon: v.is_default ? 'pi pi-bookmark-fill' : 'pi pi-bookmark',
      command: () => apply(v),
    }))
    if (items.length) items.push({ separator: true })
    items.push({ label: t.list.saveView, icon: 'pi pi-plus', command: openSave })
    if (active.value) items.push({ label: t.list.deleteView, icon: 'pi pi-trash', command: removeActive })
    return items
  })

  return reactive({ all, active, showSave, saveName, saveDefault, saveBusy, menuItems, reset, load, apply, save })
}

export type SavedViews = ReturnType<typeof useSavedViews>
