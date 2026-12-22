<script setup lang="ts">
import Button from 'primevue/button'
import Message from 'primevue/message'
import Paginator from 'primevue/paginator'
import Skeleton from 'primevue/skeleton'
import { computed, ref, shallowRef, watch } from 'vue'
import { RouterLink, useRoute, useRouter } from 'vue-router'
import BulkActions from '@/components/BulkActions.vue'
import ImportDialog from '@/components/ImportDialog.vue'
import ListSidebar from '@/components/ListSidebar.vue'
import PrintDialog from '@/components/PrintDialog.vue'
import RecordCards from '@/components/RecordCards.vue'
import ViewSwitcher from '@/components/ViewSwitcher.vue'
import { useLiveDoctype } from '@/composables/useLive'
import { useVisit } from '@/composables/useVisit'
import { useExtensions } from '@/extensions/host'
import { t } from '@/i18n'
import { parseFiltersParam } from '@/lib/filters'
import { piIcon } from '@/lib/icons'
import { lazyView } from '@/lib/lazyview'
import type { DocRecord, DocTypeMeta, ViewName } from '@/lib/types'
import { pickView, readView, writeView } from '@/lib/viewprefs'
import { useMeta } from '@/stores/meta'
import ActionMenu from './list/ActionMenu.vue'
import ListDashboard from './list/ListDashboard.vue'
import ListEmpty from './list/ListEmpty.vue'
import ListTable from './list/ListTable.vue'
import ListToolbar from './list/ListToolbar.vue'
import SaveViewDialog from './list/SaveViewDialog.vue'
import { useCompact } from './list/useCompact'
import { useListColumns } from './list/useListColumns'
import { useListFilters } from './list/useListFilters'
import { useListMenu } from './list/useListMenu'
import { useListPage } from './list/useListPage'
import { useListSidebar } from './list/useListSidebar'
import { useListTags } from './list/useListTags'
import { useRowActions } from './list/useRowActions'
import { useRowContextMenu } from './list/useRowContextMenu'
import { useRowText } from './list/useRowText'
import { useSavedViews } from './list/useSavedViews'

// Une liste s'ouvre le plus souvent en Liste : les autres vues ne se chargent que si on les choisit.
const CalendarView = lazyView(() => import('@/components/views/CalendarView.vue'))
const GalleryView = lazyView(() => import('@/components/views/GalleryView.vue'))
const GanttView = lazyView(() => import('@/components/views/GanttView.vue'))
const KanbanView = lazyView(() => import('@/components/views/KanbanView.vue'))
const MatrixView = lazyView(() => import('@/components/views/MatrixView.vue'))
const ReportView = lazyView(() => import('@/components/views/ReportView.vue'))
const TreeView = lazyView(() => import('@/components/views/TreeView.vue'))

/**
 * La page d'un type de document : un titre, le choix de la vue (Liste, Rapport, Tableau de bord, et Kanban, Calendrier, Gantt quand le type les
 * déclare) et, dessous, la vue. La recherche, les filtres et l'état sont COMMUNS à toutes les vues : changer de vue garde le même sous-ensemble
 * de documents. La vue et les filtres de départ peuvent venir de l'adresse (`?view=kanban`, `?filters={…}` : c'est ainsi qu'une carte de
 * chiffres ouvre la liste de ce qu'elle a compté).
 *
 * Ici : le plan de la page, l'ouverture d'un type et ce qui fait relire. Chaque domaine (filtres, colonnes, page de lignes, vues
 * sauvegardées, menus) tient dans son fichier de `./list/`.
 */
const props = defineProps<{ doctype: string; view?: string | null; filters?: string | null }>()
const doctypeName = (): string => props.doctype

const metaStore = useMeta()
const extensions = useExtensions()
const router = useRouter()
const route = useRoute()

const meta = shallowRef<DocTypeMeta | null>(null)
// Ce composant sert TOUS les types (la route change, l'instance reste) : ce qui répond après une autre ouverture, ou après que la page a été
// quittée, n'écrit plus rien ici. Sans cela la définition du type d'avant reviendrait, et la recherche tapée depuis s'effacerait.
const visit = useVisit()
async function refreshMeta(): Promise<void> {
  const here = visit.anchor()
  const fresh = await metaStore.refresh(props.doctype)
  if (here()) meta.value = fresh
}

const columns = useListColumns(doctypeName, meta)
const filters = useListFilters(meta, commit)
const tags = useListTags(meta)
const page = useListPage(doctypeName, meta, { filters, columns, tags })
const saved = useSavedViews(doctypeName, meta, { filters, page, columns, visit })
const sidebar = useListSidebar(meta, tags)
const compact = useCompact()

const label = computed(() => meta.value?.label ?? props.doctype)
const canCreate = computed(() => meta.value?.rights.create !== 'none')
/**
 * On coche des lignes quand une action en lot est possible : modifier, assigner, soumettre, annuler ou supprimer. Cela sert aux actions
 * groupées du Desk (selon les droits) ET à celles des extensions (D28 ; le serveur juge chaque appel).
 */
const selectable = computed(() => !!meta.value && ((['write', 'delete', 'submit', 'cancel'] as const).some((a) => meta.value!.rights[a] !== 'none') || extensions.hasListActions({ doctype: props.doctype, meta: meta.value })))

// ── La vue choisie ──────────────────────────────────────────
const views = computed<ViewName[]>(() => meta.value?.views?.available ?? ['list'])
const current = computed<ViewName>(() => pickView(meta.value?.views, props.view, readView(props.doctype)))
/** La Liste et la Galerie montrent la page de lignes lue ICI ; les autres vues lisent elles-mêmes, d'après les filtres en vigueur. */
const showsRows = (): boolean => current.value === 'list' || current.value === 'gallery'

function choose(view: ViewName): void {
  writeView(props.doctype, view)
  // Les filtres de départ de l'adresse ont fait leur office : la barre de filtres est maintenant la source.
  const { filters: _start, ...rest } = route.query
  void _start
  void router.replace({ name: 'list', params: { doctype: props.doctype }, query: { ...rest, view } })
}

/** Met en vigueur ce que l'utilisateur a saisi (recherche, filtres, état) : la liste se relit, les autres vues se rechargent d'elles-mêmes. */
function commit(): void {
  page.first = 0
  filters.apply()
  if (showsRows()) void page.load()
}

/** Une action en lot a abouti : la page se relit, et des étiquettes ont pu apparaître (la barre latérale recompte). */
async function afterBulk(): Promise<void> {
  tags.stamp++
  if (meta.value && !tags.used) await tags.look(meta.value)
  await page.load()
}

// ── Ouvrir un type ──────────────────────────────────────────
async function open(): Promise<void> {
  const here = visit.restart()
  meta.value = null
  page.restart()
  filters.reset()
  tags.used = false
  saved.reset()
  columns.picked = null
  let m: DocTypeMeta
  try {
    m = await metaStore.get(props.doctype)
  } catch (e) {
    if (here()) page.fail(e)
    return
  }
  if (!here()) return
  meta.value = m
  page.resetSort()
  if (m.single) {
    // Un document unique n'a pas de liste : c'est un réglage, qui vit dans la page Paramètres.
    page.loading = false
    void router.replace(m.settings_group ? { name: 'settings' } : { name: 'settings', params: { doctype: props.doctype } })
    return
  }
  // Les filtres de départ de l'adresse (une carte de chiffres) apparaissent dans la barre : on VOIT ce qui filtre, et on peut le retirer.
  filters.startFrom(m, parseFiltersParam(props.filters))
  filters.apply()
  void tags.look(m) // en même temps que la première page, pas avant elle
  // Une vue par défaut s'ouvre d'elle-même, SAUF si l'adresse impose déjà une vue ou des filtres (l'adresse est explicite), ou si l'utilisateur
  // a cherché ou filtré pendant qu'on la lisait : elle effacerait ce qu'il vient de taper.
  await saved.load()
  if (!here()) return
  const preferred = saved.all.find((v) => v.is_default)
  if (preferred && !props.view && !props.filters && !filters.any && !filters.filterRows.length) saved.apply(preferred)
  else columns.recall() // pas de vue par défaut : les colonnes que CET appareil avait choisies pour ce type
  if (showsRows()) await page.load()
  else page.loading = false
}

// Le type change, ou une adresse porte de nouveaux filtres : on repart de zéro. Une adresse qui PERD ses filtres (on vient de changer de vue) ne
// doit pas effacer ce que l'utilisateur a réglé depuis.
watch(
  () => [props.doctype, props.filters ?? ''] as const,
  ([doctype, given], old) => {
    if (old && old[0] === doctype && !given) return
    void open()
  },
  { immediate: true },
)

// Revenir à la liste : ses lignes ont pu vieillir pendant qu'on était ailleurs.
watch(current, (view, old) => {
  if ((view === 'list' || view === 'gallery') && old !== view && meta.value) void page.load()
})

// Temps réel : un document de ce type a changé dans l'organisation, la page de liste se relit (avec les droits de l'utilisateur).
useLiveDoctype(doctypeName, () => {
  if (showsRows() && meta.value && !page.loading) void page.load()
})

// ── Les menus : celui de la page, celui d'une ligne, celui du clic droit ─────────────────────
function openRow(row: DocRecord): void {
  void router.push({ name: 'form', params: { doctype: props.doctype, name: row.name } })
}
const { cell, title } = useRowText(meta)
const moreMenu = ref<InstanceType<typeof ActionMenu> | null>(null)
const { extPrimary, runExtAction, canImport, importing, moreItems } = useListMenu(doctypeName, meta, { current, reload: page.load, toggleSidebar: sidebar.toggle })
const { hasRowActions, rowMenu, rowMenuItems, rowActionsFor, openRowMenu } = useRowActions(doctypeName, meta, page.load)
const { contextHint, contextMenu, contextItems, printing, printVisible, openContextMenu } = useRowContextMenu(doctypeName, meta, { open: openRow, title, extra: rowActionsFor, changed: afterBulk })
</script>

<template>
  <div class="desk-page list-page">
    <div class="desk-page-head">
      <h1 data-testid="list-title">{{ label }}</h1>
      <ViewSwitcher v-if="meta && views.length > 1" :views="views" :model-value="current" @update:model-value="choose" />
      <span class="desk-spacer" />
      <Button
        v-for="a in extPrimary"
        :key="`${a.extension}:${a.label}`"
        :label="a.label"
        :icon="piIcon(a.icon, 'bolt')"
        :severity="a.danger ? 'danger' : 'secondary'"
        outlined
        size="small"
        :data-testid="`ext-action-${a.extension}-${a.label}`"
        @click="runExtAction(a)"
      />
      <Button v-if="meta" icon="pi pi-ellipsis-h" text severity="secondary" size="small" :aria-label="t.list.more" :title="t.list.more" aria-haspopup="menu" data-testid="more-actions" @click="moreMenu?.toggle($event)" />
      <ActionMenu ref="moreMenu" :model="moreItems" />
      <ActionMenu ref="rowMenu" :model="rowMenuItems" />
      <ActionMenu ref="contextMenu" :model="contextItems" />
      <ImportDialog v-if="meta && canImport" v-model:visible="importing" :doctype="doctype" :meta="meta" @imported="page.load" />
      <PrintDialog v-if="printing" v-model:visible="printVisible" :doctype="doctype" :name="printing.name" :label="printing.label" />
      <Button v-if="canCreate && meta" :as="RouterLink" :to="{ name: 'new', params: { doctype } }" :label="t.new" icon="pi pi-plus" size="small" data-testid="new-doc" />
    </div>

    <Message v-if="page.failure" severity="error" class="banner-error" data-testid="list-error">{{ page.failure }}</Message>

    <template v-if="meta">
      <ListToolbar v-if="current !== 'dashboard'" :meta="meta" :label="label" :current="current" :filters="filters" :columns="columns" :saved="saved" :sidebar="sidebar" :page="page" />

      <div v-if="current === 'list'" :class="['list-layout', { 'with-sidebar': sidebar.shown }]">
        <ListSidebar v-if="sidebar.shown" :key="tags.stamp" :meta="meta" :filters="filters.applied" :tags="tags.used" @pick="filters.pickValue" @pick-tag="filters.pickTag" />
        <div class="desk-card list-main">
          <div v-if="page.selection.length && selectable" class="selection-bar" role="region" :aria-label="t.list.selectionBar" data-testid="selection-bar">
            <strong>{{ t.list.selected(page.selection.length) }}</strong>
            <BulkActions :doctype="doctype" :meta="meta" :selection="page.selection" @done="void afterBulk()" />
            <span class="desk-spacer" />
            <Button :label="t.list.clearSelection" text severity="secondary" size="small" data-testid="clear-selection" @click="page.selection = []" />
          </div>
          <!-- Premier affichage : des lignes grises à la place d'un cadre vide (on voit venir la forme de la liste). -->
          <div v-if="page.loading && !page.rows.length" class="skeleton-rows" role="status" :aria-label="t.loading" data-testid="list-skeleton">
            <Skeleton v-for="n in 6" :key="n" height="1.4rem" :width="`${96 - n * 3}%`" />
          </div>
          <template v-else-if="compact">
            <RecordCards v-if="page.rows.length" v-model:selection="page.selection" :doctype="doctype" :meta="meta" :rows="page.rows" :columns="columns.fields" :selectable="selectable" :cell="cell" :title="title" :row-actions="rowActionsFor" :context-hint="contextHint" @open="openRow" @row-menu="openRowMenu" @context-menu="openContextMenu" />
            <ListEmpty v-else :doctype="doctype" :label="label" :filters="filters" :page="page" :can-create="canCreate" />
            <Paginator v-if="page.total > page.pageSize || page.first > 0" :rows="page.pageSize" :first="page.first" :total-records="page.total" :rows-per-page-options="[20, 50, 100]" @page="page.onPage" />
          </template>
          <ListTable
            v-else
            :doctype="doctype"
            :meta="meta"
            :page="page"
            :columns="columns.fields"
            :selectable="selectable"
            :cell="cell"
            :title="title"
            :row-actions="hasRowActions ? rowActionsFor : undefined"
            :context-hint="contextHint"
            :active-tag="filters.activeTag"
            @open="openRow"
            @row-menu="openRowMenu"
            @context-menu="openContextMenu"
            @pick-tag="filters.pickTag"
          >
            <template #empty>
              <ListEmpty :doctype="doctype" :label="label" :filters="filters" :page="page" :can-create="canCreate" />
            </template>
          </ListTable>
        </div>
      </div>

      <ReportView v-else-if="current === 'report'" :doctype="doctype" :meta="meta" :filters="filters.applied" @drill="filters.drill" />
      <MatrixView v-else-if="current === 'matrix'" :doctype="doctype" :meta="meta" :filters="filters.applied" />
      <GalleryView
        v-else-if="current === 'gallery'"
        v-model:selection="page.selection"
        :doctype="doctype"
        :meta="meta"
        :rows="page.rows"
        :columns="columns.fields"
        :selectable="selectable"
        :first="page.first"
        :page-size="page.pageSize"
        :total="page.total"
        :cell="cell"
        :title="title"
        :row-actions="rowActionsFor"
        :context-hint="contextHint"
        @page="page.onPage"
        @row-menu="openRowMenu"
        @context-menu="openContextMenu"
      >
        <template #empty>
          <ListEmpty :doctype="doctype" :label="label" :filters="filters" :page="page" :can-create="canCreate" />
        </template>
      </GalleryView>
      <ListDashboard v-else-if="current === 'dashboard'" :doctype="doctype" :meta="meta" :refresh="refreshMeta" />
      <KanbanView v-else-if="current === 'kanban'" :doctype="doctype" :meta="meta" :filters="filters.applied" @updated="refreshMeta" />
      <CalendarView v-else-if="current === 'calendar'" :doctype="doctype" :meta="meta" :filters="filters.applied" />
      <GanttView v-else-if="current === 'gantt'" :doctype="doctype" :meta="meta" :filters="filters.applied" />
      <TreeView v-else-if="current === 'tree'" :doctype="doctype" :meta="meta" />
    </template>

    <SaveViewDialog :saved="saved" />
  </div>
</template>
