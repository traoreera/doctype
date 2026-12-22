<script setup lang="ts">
import Button from 'primevue/button'
import Column from 'primevue/column'
import DataTable, { type DataTableRowClickEvent, type DataTableRowContextMenuEvent } from 'primevue/datatable'
import { computed } from 'vue'
import { RouterLink } from 'vue-router'
import CellValue from '@/components/CellValue.vue'
import FileThumb from '@/components/FileThumb.vue'
import RowTags from '@/components/tags/RowTags.vue'
import { t } from '@/i18n'
import { statusLabel, statusTone } from '@/lib/docstatus'
import { hasReadableName, isNumeric, relativeTime, stateLabel } from '@/lib/format'
import type { DocRecord, DocTypeMeta, FieldMeta } from '@/lib/types'
import type { ListPage } from './useListPage'

/** La liste en TABLEAU (au-dessus de 700 px ; en dessous : `RecordCards`, qui reçoit les mêmes choses). Le texte vide vient par l'emplacement `empty`. */
const props = defineProps<{
  doctype: string
  meta: DocTypeMeta
  page: ListPage
  columns: readonly FieldMeta[]
  selectable: boolean
  /** Le texte d'une cellule (unité comprise), calculé par la liste. */
  cell: (field: FieldMeta, row: DocRecord) => string
  title: (row: DocRecord) => string
  /** Les actions d'extension d'une ligne ; absent : le type n'en a aucune, et pas de colonne pour elles. */
  rowActions?: (row: DocRecord) => unknown[]
  /** Un indice au survol, seulement quand l'hôte sait ouvrir un menu contextuel. */
  contextHint: string
  activeTag: string | null
}>()
const emit = defineEmits<{ open: [row: DocRecord]; 'row-menu': [event: Event, row: DocRecord]; 'context-menu': [event: Event, row: DocRecord]; 'pick-tag': [tag: string] }>()

/** Un DocType numéroté (factures, mouvements) montre son numéro en première colonne : sans lui, deux lignes ne se distinguent pas. */
const numbered = computed(() => hasReadableName(props.meta))
/** Un type à workflow montre son état métier ; un type seulement soumettable, Brouillon / Soumis / Annulé. */
const hasFlow = computed(() => !!props.meta.workflow?.states.length)

/** Un clic sur la ligne l'ouvre, sauf sur ce qui a son propre rôle (un lien, un bouton, la case à cocher). */
function onRowClick(e: DataTableRowClickEvent): void {
  const target = e.originalEvent.target as HTMLElement | null
  if (target?.closest('a, button, input, label, .p-checkbox')) return
  if (window.getSelection()?.toString()) return // on était en train de sélectionner du texte
  emit('open', e.data as DocRecord)
}
function onRowContextMenu(event: DataTableRowContextMenuEvent): void {
  emit('context-menu', event.originalEvent, event.data as DocRecord)
}
</script>

<template>
  <DataTable
    v-model:selection="page.selection"
    :row-class="() => 'row-open'"
    @row-click="onRowClick"
    @row-contextmenu="onRowContextMenu"
    :value="page.rows"
    data-key="name"
    lazy
    paginator
    :rows="page.pageSize"
    :first="page.first"
    :total-records="page.total"
    :rows-per-page-options="[20, 50, 100]"
    :loading="page.loading"
    scrollable
    :sort-field="page.sortField"
    :sort-order="page.sortOrder"
    removable-sort
    size="small"
    @page="page.onPage"
    @sort="page.onSort"
  >
    <Column v-if="selectable" selection-mode="multiple" header-style="width: 2.5rem" />
    <Column v-if="numbered" field="name" sort-field="name" :header="t.list.number" sortable>
      <template #body="{ data }">
        <span class="avatar-cell"><FileThumb v-if="meta.image_field" :id="data.data[meta.image_field]" :size="28" round /><RouterLink :to="{ name: 'form', params: { doctype, name: data.name } }" :title="contextHint || undefined" :data-testid="`open-${data.name}`" style="font-weight: 500; white-space: nowrap">{{ data.name }}</RouterLink><RowTags :tags="page.rowTags[data.name]" :active="activeTag" @pick="emit('pick-tag', $event)" /></span>
      </template>
    </Column>
    <Column
      v-for="(f, i) in columns"
      :key="f.fieldname"
      :field="`data.${f.fieldname}`"
      :sort-field="f.fieldname"
      :header="f.label ?? f.fieldname"
      :header-class="isNumeric(f) ? 'num' : ''"
      :body-class="isNumeric(f) ? 'num' : ''"
      sortable
    >
      <template #body="{ data }">
        <span v-if="i === 0 && !numbered" class="avatar-cell">
          <FileThumb v-if="meta.image_field" :id="data.data[meta.image_field]" :size="28" round />
          <RouterLink :to="{ name: 'form', params: { doctype, name: data.name } }" :title="contextHint || undefined" :data-testid="`open-${data.name}`" style="font-weight: 500">
            {{ cell(f, data) || title(data) }}
          </RouterLink>
          <RowTags :tags="page.rowTags[data.name]" :active="activeTag" @pick="emit('pick-tag', $event)" />
        </span>
        <CellValue v-else :field="f" :value="data.data[f.fieldname]" :text="cell(f, data)" />
      </template>
    </Column>
    <Column
      v-if="meta.submittable || hasFlow"
      :field="hasFlow ? 'workflow_state' : 'docstatus'"
      :sort-field="hasFlow ? 'workflow_state' : 'docstatus'"
      :header="t.list.status"
      sortable
    >
      <template #body="{ data }">
        <span :class="['status-pill', statusTone(data.docstatus)]" :data-testid="`status-${data.name}`" :data-state="data.workflow_state">
          {{ hasFlow ? stateLabel(meta, data.workflow_state) : statusLabel(data.docstatus) }}
        </span>
      </template>
    </Column>
    <Column v-if="!meta.virtual" field="modified" sort-field="modified" :header="t.list.modified" sortable>
      <template #body="{ data }"><span class="desk-muted">{{ relativeTime(data.modified) }}</span></template>
    </Column>
    <Column v-if="rowActions" class="row-actions-cell">
      <template #body="{ data }">
        <Button
          v-if="rowActions(data).length"
          icon="pi pi-ellipsis-v"
          text
          severity="secondary"
          size="small"
          :aria-label="t.list.rowActions(title(data))"
          aria-haspopup="menu"
          :data-testid="`row-actions-${data.name}`"
          @click="emit('row-menu', $event, data)"
        />
      </template>
    </Column>
    <template #empty><slot name="empty" /></template>
  </DataTable>
</template>
