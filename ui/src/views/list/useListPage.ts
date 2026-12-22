import type { DataTablePageEvent, DataTableSortEvent } from 'primevue/datatable'
import { onBeforeUnmount, onMounted, reactive, ref, type Ref } from 'vue'
import { describeError } from '@/composables/useNotify'
import { t } from '@/i18n'
import { ApiError } from '@/lib/api'
import { useServices } from '@/lib/services'
import { supportsTags } from '@/lib/tags'
import type { DocRecord, DocTypeMeta } from '@/lib/types'
import { unitLinks } from '@/lib/units'
import { useFiles } from '@/stores/files'
import { useLinks } from '@/stores/links'
import type { ListColumns } from './useListColumns'
import type { ListFilters } from './useListFilters'
import type { ListTags } from './useListTags'

const failureOf = (e: unknown): string => (e instanceof ApiError && e.status === 404 ? t.errors.unknownDoctype : describeError(e))

/** La PAGE de lignes que montrent la Liste et la Galerie : sa lecture, sa pagination, son tri, et les documents cochés dedans. */
export function useListPage(doctype: () => string, meta: Readonly<Ref<DocTypeMeta | null>>, { filters, columns, tags }: { filters: ListFilters; columns: ListColumns; tags: ListTags }) {
  const { api } = useServices()
  const links = useLinks()
  const files = useFiles()

  const rows = ref<DocRecord[]>([])
  const total = ref(0)
  const loading = ref(false)
  const failure = ref<string | null>(null)
  const first = ref(0)
  const pageSize = ref(20)
  const sortField = ref('modified')
  const sortOrder = ref<1 | -1>(-1)
  const selection = ref<DocRecord[]>([])
  /** Les étiquettes des lignes de la page, lues en une requête après elles. */
  const rowTags = ref<Record<string, string[]>>({})
  let ticket = 0 // une réponse tardive d'une requête périmée ne doit pas écraser la dernière

  /** Le tri d'une liste « nue » : le plus récemment modifié d'abord ; un DocType virtuel n'a pas de date (sa source ne date rien) : par titre, croissant. */
  function resetSort(): void {
    const virtual = meta.value?.virtual === true
    sortField.value = virtual ? (meta.value?.title_field ?? 'name') : 'modified'
    sortOrder.value = virtual ? 1 : -1
  }

  /** On ouvre un type : plus rien du précédent, et une réponse encore en route pour lui ne compte plus. */
  function restart(): void {
    ticket++
    rows.value = []
    total.value = 0
    failure.value = null
    first.value = 0
    rowTags.value = {}
    resetSort() // meta est vide ici : le tri par défaut ; il se corrige dès que le type est lu
    loading.value = true
  }
  /** Le type lui-même n'a pas pu être lu. */
  function fail(e: unknown): void {
    loading.value = false
    failure.value = failureOf(e)
  }

  async function load(): Promise<void> {
    const m = meta.value
    if (!m) return
    const mine = ++ticket
    loading.value = true
    failure.value = null
    try {
      const res = await api.list(doctype(), {
        filters: filters.applied,
        order_by: sortField.value,
        order: sortOrder.value === 1 ? 'asc' : 'desc',
        limit: pageSize.value,
        offset: first.value,
      })
      if (mine !== ticket) return
      rows.value = res.items
      total.value = res.total
      selection.value = []
      resolveCells(m, res.items)
      void loadRowTags(m, res.items, mine)
    } catch (e) {
      if (mine !== ticket) return
      rows.value = []
      total.value = 0
      failure.value = failureOf(e)
    } finally {
      if (mine === ticket) loading.value = false
    }
  }

  /** Ce que les cellules citent sans le contenir (photos, unités, titres des liens) : une lecture pour toute la page, jamais une par ligne. */
  function resolveCells(m: DocTypeMeta, items: readonly DocRecord[]): void {
    // Les photos de la page, en une requête (un lien signé par fichier).
    if (m.image_field) void files.resolve(items.map((r) => r.data[m.image_field!]).filter((v): v is string => typeof v === 'string'))
    // Les unités (« kg ») des colonnes de quantités viennent des articles de ces lignes : une lecture pour toute la page.
    for (const [target, names] of unitLinks(m.fields, items.map((r) => r.data))) void links.resolve(target, names, { data: true })
    for (const f of columns.fields.filter((c) => c.fieldtype === 'Link' && typeof c.options === 'string')) {
      void links.resolve(f.options as string, items.map((r) => r.data[f.fieldname]).filter((v): v is string => typeof v === 'string'))
    }
  }

  /** Les étiquettes des lignes affichées : une requête pour la page, jamais une par ligne. Une erreur laisse la liste sans pastilles. */
  async function loadRowTags(m: DocTypeMeta, items: readonly DocRecord[], mine: number): Promise<void> {
    await tags.ready()
    if (mine !== ticket) return
    if (!supportsTags(m) || !tags.used || !items.length) {
      rowTags.value = {}
      return
    }
    try {
      const found = await api.tagsOf(doctype(), items.map((r) => r.name))
      if (mine === ticket) rowTags.value = found
    } catch {
      if (mine === ticket) rowTags.value = {}
    }
  }

  function onPage(e: Pick<DataTablePageEvent, 'first' | 'rows'>): void {
    first.value = e.first
    pageSize.value = e.rows
    void load()
  }

  function onSort(e: DataTableSortEvent): void {
    if (typeof e.sortField === 'string') {
      sortField.value = e.sortField
      sortOrder.value = e.sortOrder === 1 ? 1 : -1
      first.value = 0
      void load()
    }
  }

  /** Échap vide la sélection (sauf dans un champ de saisie ou une boîte ouverte, qui ont leur propre Échap). */
  function onEscape(e: KeyboardEvent): void {
    if (e.key !== 'Escape' || !selection.value.length) return
    // Une case cochée a le focus après un clic : Échap y vaut « tout désélectionner ». Un champ de saisie ou une boîte ouverte ont le leur.
    if ((e.target as HTMLElement | null)?.closest('input:not([type="checkbox"]):not([type="radio"]), textarea, [role="dialog"], [role="listbox"], [role="menu"]')) return
    selection.value = []
  }
  onMounted(() => window.addEventListener('keydown', onEscape))
  onBeforeUnmount(() => window.removeEventListener('keydown', onEscape))

  return reactive({
    rows, total, loading, failure, first, pageSize, sortField, sortOrder, selection, rowTags,
    restart, fail, resetSort, load, onPage, onSort,
  })
}

export type ListPage = ReturnType<typeof useListPage>
