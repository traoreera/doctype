<script setup lang="ts">
import Button from 'primevue/button'
import Column from 'primevue/column'
import DataTable from 'primevue/datatable'
import Message from 'primevue/message'
import Paginator from 'primevue/paginator'
import { computed, onMounted, ref, shallowRef, watch } from 'vue'
import { useRouter } from 'vue-router'
import CellValue from '@/components/CellValue.vue'
import FilterBar from '@/components/FilterBar.vue'
import { describeError, useNotify } from '@/composables/useNotify'
import { t } from '@/i18n'
import { buildCsv, csvFilename, exportValue, isTextualColumn } from '@/lib/csv'
import { buildFilters, type FilterRow } from '@/lib/filters'
import { formatCell, todayIn } from '@/lib/format'
import { useHost } from '@/lib/host'
import { useServices } from '@/lib/services'
import type { DocRecord, DocTypeMeta, PluginReportResult } from '@/lib/types'
import { useMeta } from '@/stores/meta'

type PluginReport = { name: string; label: string; doctype: string; filters: string[]; page_size: number }
const props = defineProps<{ report?: string }>()
const { api } = useServices()
const metaStore = useMeta()
const router = useRouter()
const host = useHost()
const notify = useNotify()
const reports = ref<PluginReport[]>([])
const report = shallowRef<PluginReport | null>(null)
const meta = shallowRef<DocTypeMeta | null>(null)
const result = shallowRef<PluginReportResult | null>(null)
const filterRows = ref<FilterRow[]>([])
const offset = ref(0)
const loading = ref(true)
const exporting = ref(false)
const failure = ref('')
const filterFields = computed(() => meta.value?.fields.filter((field) => report.value?.filters.includes(field.fieldname)) ?? [])
const canExport = computed(() => !!meta.value && meta.value.rights.export !== undefined && meta.value.rights.export !== 'none')

async function load(): Promise<void> {
  loading.value = true
  failure.value = ''
  result.value = null
  try {
    reports.value = (await api.pluginReports()).items
    if (!props.report) {
      report.value = null
      meta.value = null
      return
    }
    const found = reports.value.find((item) => item.name === props.report)
    if (!found) throw new Error(t.reports.unavailable)
    report.value = found
    meta.value = await metaStore.get(found.doctype)
    filterRows.value = []
    offset.value = 0
    await run()
  } catch (error) {
    failure.value = describeError(error)
  } finally {
    loading.value = false
  }
}

async function run(): Promise<void> {
  if (!report.value) return
  loading.value = true
  failure.value = ''
  try {
    result.value = await api.runPluginReport(report.value.name, buildFilters(filterRows.value, filterFields.value), report.value.page_size, offset.value)
  } catch (error) {
    failure.value = describeError(error)
    result.value = null
  } finally {
    loading.value = false
  }
}

function fieldOf(name: string) {
  return meta.value?.fields.find((field) => field.fieldname === name)
}

function onPage(event: { first: number }): void {
  offset.value = event.first
  void run()
}

async function exportCsv(): Promise<void> {
  if (!result.value || !meta.value || !canExport.value) return
  exporting.value = true
  try {
    const fields = result.value.columns.map((column) => fieldOf(column.fieldname))
    const headers = result.value.columns.map((column, i) => fields[i]?.label ?? column.label)
    const records = result.value.items.map((row) => ({ name: row.name, data: row.data, docstatus: 0 }) as DocRecord)
    const rows = records.map((record) => result.value!.columns.map((column, i) => exportValue(fields[i], column.fieldname, record).text))
    const textual = fields.map((field) => isTextualColumn(field))
    const status = await host.saveText(csvFilename(report.value?.label ?? 'rapport', todayIn(meta.value.timezone)), buildCsv(headers, rows, textual))
    if (status === 'saved') notify.success(t.report.exported(rows.length))
  } catch (error) {
    notify.error(error)
  } finally {
    exporting.value = false
  }
}

watch(() => props.report, () => void load())
onMounted(load)
</script>

<template>
  <div class="desk-page" data-testid="plugin-reports">
    <div class="desk-page-head">
      <h1 data-testid="reports-title">{{ report?.label ?? t.reports.title }}</h1>
      <span class="desk-spacer" />
      <Button v-if="report" :label="t.reports.all" icon="pi pi-arrow-left" severity="secondary" text data-testid="reports-back" @click="router.push({ name: 'reports' })" />
      <Button v-if="report && canExport" :label="t.report.export" icon="pi pi-download" severity="secondary" outlined :loading="exporting" :disabled="loading || !result" data-testid="reports-export" @click="exportCsv" />
    </div>
    <p v-if="report" class="desk-muted">{{ report.doctype }}</p>
    <Message v-if="failure" severity="error" data-testid="reports-error">{{ failure }}</Message>
    <div v-if="loading && !result" class="desk-card" aria-busy="true">{{ t.loading }}</div>
    <template v-else-if="!report">
      <p v-if="!reports.length" class="desk-card" data-testid="reports-empty">{{ t.reports.empty }}</p>
      <ul v-else class="report-links">
        <li v-for="item in reports" :key="item.name" class="desk-card report-link">
          <div>
            <strong>{{ item.label }}</strong>
            <div class="desk-muted">{{ item.doctype }}</div>
          </div>
          <span class="desk-spacer" />
          <Button :label="t.reports.open" icon="pi pi-arrow-right" severity="secondary" outlined :data-testid="`report-open-${item.name}`" @click="router.push({ name: 'reports', params: { report: item.name } })" />
        </li>
      </ul>
    </template>
    <template v-else-if="meta && result">
      <FilterBar v-if="filterFields.length" v-model:rows="filterRows" :fields="filterFields" @apply="run" />
      <p class="desk-muted" data-testid="reports-count">{{ t.list.count(result.items.length, result.total) }}</p>
      <DataTable :value="result.items" :loading="loading" data-testid="reports-table">
        <Column v-for="column in result.columns" :key="column.fieldname" :header="fieldOf(column.fieldname)?.label ?? column.label">
          <template #body="slotProps">
            <CellValue
              v-if="fieldOf(column.fieldname)"
              :field="fieldOf(column.fieldname)!"
              :value="slotProps.data.data[column.fieldname]"
              :text="formatCell(fieldOf(column.fieldname)!, slotProps.data.data[column.fieldname])"
            />
            <span v-else>{{ slotProps.data.data[column.fieldname] ?? '' }}</span>
          </template>
        </Column>
      </DataTable>
      <Paginator v-if="result.total > result.limit" :first="result.offset" :rows="result.limit" :total-records="result.total" :rows-per-page-options="[result.limit]" @page="onPage" />
    </template>
  </div>
</template>

<style scoped>
.report-links {
  display: grid;
  gap: 0.65rem;
  margin: 0;
  padding: 0;
  list-style: none;
}

.report-link {
  display: flex;
  align-items: center;
  gap: 0.65rem;
  padding: 0.75rem;
}
</style>