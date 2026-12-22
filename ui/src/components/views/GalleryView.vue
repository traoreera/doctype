<script setup lang="ts">
import Button from 'primevue/button'
import Checkbox from 'primevue/checkbox'
import Paginator from 'primevue/paginator'
import { computed } from 'vue'
import CellValue from '@/components/CellValue.vue'
import FileThumb from '@/components/FileThumb.vue'
import { t } from '@/i18n'
import { statusLabel, statusTone } from '@/lib/docstatus'
import type { DocRecord, DocTypeMeta, FieldMeta } from '@/lib/types'

const props = defineProps<{
  doctype: string
  meta: DocTypeMeta
  rows: readonly DocRecord[]
  columns: readonly FieldMeta[]
  selection: readonly DocRecord[]
  selectable: boolean
  first: number
  pageSize: number
  total: number
  cell: (field: FieldMeta, row: DocRecord) => string
  title: (row: DocRecord) => string
  rowActions?: (row: DocRecord) => unknown[]
  contextHint?: string
}>()

const emit = defineEmits<{
  'update:selection': [value: DocRecord[]]
  page: [event: { first: number; rows: number }]
  'row-menu': [event: Event, row: DocRecord]
  'context-menu': [event: Event, row: DocRecord]
}>()

const details = computed(() => props.columns.filter((field) => field.fieldname !== props.meta.title_field).slice(0, 2))
const picked = (row: DocRecord) => props.selection.some((item) => item.name === row.name)

function toggle(row: DocRecord, on: boolean): void {
  emit('update:selection', on ? [...props.selection, row] : props.selection.filter((item) => item.name !== row.name))
}

function onPage(event: { first: number; rows: number }): void {
  emit('page', { first: event.first, rows: event.rows })
}
</script>

<template>
  <ul class="image-gallery" data-testid="image-gallery">
    <li
      v-for="row in rows"
      :key="row.name"
      :class="['gallery-card', { picked: picked(row) }]"
      :data-testid="`gallery-card-${row.name}`"
      :title="contextHint || undefined"
      @contextmenu="emit('context-menu', $event, row)"
    >
      <div class="gallery-actions">
        <Checkbox v-if="selectable" :model-value="picked(row)" binary :aria-label="t.list.selectRow(title(row))" :data-testid="`gallery-pick-${row.name}`" @update:model-value="toggle(row, $event as boolean)" />
        <Button
          v-if="rowActions && rowActions(row).length"
          icon="pi pi-ellipsis-v"
          text
          severity="secondary"
          size="small"
          :aria-label="t.list.rowActions(title(row))"
          aria-haspopup="menu"
          :data-testid="`gallery-actions-${row.name}`"
          @click="emit('row-menu', $event, row)"
        />
      </div>
      <RouterLink class="gallery-link" :to="{ name: 'form', params: { doctype, name: row.name } }" :data-testid="`gallery-open-${row.name}`">
        <div class="gallery-photo">
          <FileThumb :id="meta.image_field ? row.data[meta.image_field] : null" :size="320" :alt="title(row)" />
        </div>
        <span class="gallery-title">{{ title(row) }}</span>
      </RouterLink>
      <dl v-if="details.length" class="gallery-fields">
        <template v-for="field in details" :key="field.fieldname">
          <template v-if="row.data[field.fieldname] !== undefined && row.data[field.fieldname] !== null && row.data[field.fieldname] !== ''">
            <dt>{{ field.label ?? field.fieldname }}</dt>
            <dd><CellValue :field="field" :value="row.data[field.fieldname]" :text="cell(field, row)" /></dd>
          </template>
        </template>
      </dl>
      <span v-if="meta.submittable" :class="['status-pill', statusTone(row.docstatus)]">{{ statusLabel(row.docstatus) }}</span>
    </li>
  </ul>
  <!-- Le texte vide vient de la liste, comme pour le tableau et les cartes : elle seule sait si un filtre cache les documents. -->
  <div v-if="!rows.length" data-testid="gallery-empty"><slot name="empty" /></div>
  <Paginator
    v-if="total > pageSize || first > 0"
    :rows="pageSize"
    :first="first"
    :total-records="total"
    :rows-per-page-options="[20, 50, 100]"
    @page="onPage"
  />
</template>

<style scoped>
.image-gallery {
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(min(100%, 13rem), 1fr));
  gap: 0.8rem;
  list-style: none;
  margin: 0;
  padding: 0;
}

.gallery-card {
  position: relative;
  min-width: 0;
  padding: 0.55rem;
  border: 1px solid var(--p-content-border-color);
  border-radius: var(--desk-radius);
  background: var(--p-content-background);
}

.gallery-card.picked {
  border-color: var(--p-text-muted-color);
  background: var(--p-highlight-background);
}

.gallery-actions {
  position: absolute;
  z-index: 1;
  top: 0.65rem;
  right: 0.65rem;
  display: flex;
  align-items: center;
  gap: 0.3rem;
}

.gallery-link {
  display: grid;
  gap: 0.5rem;
  color: var(--p-text-color);
  text-decoration: none;
}

.gallery-photo {
  aspect-ratio: 4 / 3;
  overflow: hidden;
  border-radius: calc(var(--desk-radius) - 0.2rem);
}

.gallery-photo :deep(.thumb) {
  width: 100%;
  height: 100%;
  object-fit: cover;
}

.gallery-photo :deep(.thumb-empty) {
  width: 100% !important;
  height: 100% !important;
  display: grid;
  place-items: center;
  color: var(--p-text-muted-color);
  background: var(--p-content-hover-background);
  font-size: 2rem;
}

.gallery-title {
  overflow: hidden;
  font-weight: 600;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.gallery-fields {
  display: grid;
  grid-template-columns: auto 1fr;
  gap: 0.15rem 0.6rem;
  margin: 0.45rem 0;
  font-size: 0.88rem;
}

.gallery-fields dt {
  color: var(--p-text-muted-color);
}

.gallery-fields dd {
  min-width: 0;
  margin: 0;
  overflow-wrap: anywhere;
}
</style>