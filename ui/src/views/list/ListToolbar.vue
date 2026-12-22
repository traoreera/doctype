<script setup lang="ts">
import Button from 'primevue/button'
import IconField from 'primevue/iconfield'
import InputIcon from 'primevue/inputicon'
import InputText from 'primevue/inputtext'
import Menu from 'primevue/menu'
import MultiSelect from 'primevue/multiselect'
import SelectButton from 'primevue/selectbutton'
import { ref } from 'vue'
import FilterBar from '@/components/FilterBar.vue'
import { t } from '@/i18n'
import { tagFilterLabel } from '@/lib/tags'
import type { DocTypeMeta, ViewName } from '@/lib/types'
import type { ListColumns } from './useListColumns'
import type { ListFilters } from './useListFilters'
import type { ListPage } from './useListPage'
import type { ListSidebarState } from './useListSidebar'
import type { SavedViews } from './useSavedViews'

/**
 * La barre d'outils et, dessous, la barre de filtres : COMMUNES à toutes les vues (sauf le tableau de bord). Colonnes, vues sauvegardées et
 * barre latérale n'ont de sens que pour la Liste.
 */
defineProps<{
  meta: DocTypeMeta
  label: string
  current: ViewName
  filters: ListFilters
  columns: ListColumns
  saved: SavedViews
  sidebar: ListSidebarState
  page: ListPage
}>()

const viewsMenu = ref<InstanceType<typeof Menu> | null>(null)
</script>

<template>
  <div class="desk-toolbar">
    <IconField>
      <InputIcon class="pi pi-search" />
      <InputText v-model="filters.quick" size="small" :placeholder="t.list.searchIn(label)" :aria-label="t.search" data-testid="quick-search" />
    </IconField>
    <Button
      icon="pi pi-filter"
      :label="filters.activeFilters ? `${t.list.filters} · ${filters.activeFilters}` : t.list.filters"
      size="small"
      :severity="filters.activeFilters ? 'primary' : 'secondary'"
      :outlined="!!filters.activeFilters"
      :text="!filters.activeFilters"
      data-testid="toggle-filters"
      @click="filters.showFilters = !filters.showFilters"
    />
    <SelectButton
      v-if="meta.submittable || filters.flowStates.length"
      :model-value="filters.status"
      :options="filters.statusChoices"
      option-label="label"
      option-value="value"
      :allow-empty="false"
      size="small"
      :aria-label="t.list.status"
      data-testid="status-filter"
      @update:model-value="filters.pickStatus"
    />
    <MultiSelect
      v-if="current === 'list'"
      v-model="columns.chosen"
      :options="columns.choices"
      option-label="label"
      option-value="value"
      display="chip"
      :max-selected-labels="0"
      :placeholder="t.list.columns"
      :selected-items-label="`${t.list.columns} · {0}`"
      :aria-label="t.list.columns"
      size="small"
      class="list-columns"
      data-testid="list-columns"
    />
    <Button
      v-if="current === 'list' && columns.custom"
      :label="t.list.resetColumns"
      text
      size="small"
      severity="secondary"
      data-testid="list-columns-reset"
      @click="columns.reset"
    />
    <Button
      v-if="current === 'list'"
      icon="pi pi-bookmark"
      :label="saved.active ?? t.list.views"
      size="small"
      :severity="saved.active ? 'primary' : 'secondary'"
      :outlined="!!saved.active"
      :text="!saved.active"
      data-testid="views-menu"
      @click="viewsMenu?.toggle($event)"
    />
    <Menu ref="viewsMenu" :model="saved.menuItems" :popup="true" />
    <Button
      v-if="current === 'list' && sidebar.filled"
      icon="pi pi-align-left"
      size="small"
      :severity="sidebar.wanted ? 'primary' : 'secondary'"
      text
      :aria-pressed="sidebar.wanted"
      :aria-label="t.sidebar.toggle"
      :title="t.sidebar.toggle"
      class="sidebar-toggle"
      data-testid="sidebar-toggle"
      @click="sidebar.toggle"
    />
    <span v-if="filters.tagFilter" class="tag-chip on" data-testid="tag-filter">
      <span class="pi pi-tag" aria-hidden="true" style="margin-right: 0.3rem" />{{ t.tags.filtered(tagFilterLabel(filters.tagFilter)) }}
      <button type="button" class="tag-remove" :aria-label="t.tags.clearFilter" :title="t.tags.clearFilter" data-testid="tag-filter-clear" @click="filters.clearTag">
        <span class="pi pi-times" aria-hidden="true" />
      </button>
    </span>
    <span class="desk-spacer" />
    <span v-if="current === 'list' || current === 'gallery'" class="desk-muted" data-testid="list-count">{{ t.list.count(page.rows.length, page.total) }}</span>
  </div>

  <FilterBar v-if="filters.showFilters" v-model:rows="filters.filterRows" :fields="meta.fields" @apply="filters.commit" />
</template>
