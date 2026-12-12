<script setup lang="ts">
import { useLiveDoctype } from '@/composables/useLive'
import Button from 'primevue/button'
import { computed, ref, watch } from 'vue'
import { describeError, useNotify } from '@/composables/useNotify'
import { t } from '@/i18n'
import { formatMetric, groupLabel, metricSpec } from '@/lib/aggregate'
import { buildCsv, csvFilename } from '@/lib/csv'
import { sumDecimals } from '@/lib/decimal'
import { todayIn } from '@/lib/format'
import { useHost } from '@/lib/host'
import { useServices } from '@/lib/services'
import type { AggregateGroup, AggregateResult, DocTypeMeta, Filters } from '@/lib/types'
import { useLinks } from '@/stores/links'

/**
 * La vue « rapport mesuré » d'un type (`views.matrix` dans le YAML) : la mesure de chaque case formée par une valeur de l'axe des
 * lignes et une de l'axe des colonnes — la balance d'un compte par période, le stock par article et entrepôt. Un seul appel
 * `/aggregate` à deux axes ; le serveur comble les cases vides d'un axe temporel, la matrice est donc rectangulaire. Les filtres de
 * la liste s'appliquent comme aux autres vues ; les droits de lecture bornent ce qui est compté.
 */
const props = defineProps<{ doctype: string; meta: DocTypeMeta; filters: Filters }>()

const { api } = useServices()
const host = useHost()
const links = useLinks()
const notify = useNotify()

type Key = string | number | boolean | null

const spec = computed(() => props.meta.views?.matrix ?? null)
const result = ref<AggregateResult | null>(null)
const loading = ref(false)
const failure = ref<string | null>(null)
let ticket = 0

async function load(): Promise<void> {
  const mine = ++ticket
  const m = spec.value
  if (!m) return
  loading.value = true
  failure.value = null
  try {
    const res = await api.aggregate(props.doctype, {
      group_by: m.rows,
      group_by2: m.columns,
      bucket: m.bucket,
      periods: m.periods,
      metrics: [metricSpec(m.function, m.field)],
      filters: { ...(m.filters ?? {}), ...props.filters },
      limit: m.limit,
    })
    // Les titres des documents liés se résolvent comme dans les autres vues (un nom opaque ne se lit pas en en-tête de colonne).
    const jobs: Promise<void>[] = []
    for (const [g, pick] of [
      [res.group, (k: unknown) => (Array.isArray(k) ? k[0] : k)],
      [res.group2, (k: unknown) => (Array.isArray(k) ? k[1] : k)],
    ] as const) {
      if (g?.fieldtype === 'Link' && typeof g.options === 'string') {
        jobs.push(links.resolve(g.options, res.rows.map((r) => pick(r.key)).filter((k): k is string => typeof k === 'string')))
      }
    }
    await Promise.all(jobs)
    if (mine !== ticket) return
    result.value = res
  } catch (e) {
    if (mine !== ticket) return
    result.value = null
    failure.value = describeError(e)
  } finally {
    if (mine === ticket) loading.value = false
  }
}
useLiveDoctype(() => props.doctype, () => void load())

watch(() => [props.doctype, JSON.stringify(props.filters), JSON.stringify(spec.value)], () => void load(), { immediate: true })

// ── La matrice ──────────────────────────────────────────────
const metric = computed(() => result.value?.metrics[0])
const canTotal = computed(() => metric.value?.function === 'count' || metric.value?.function === 'sum')

/** Le titre d'un axe : son libellé, ou le nom système traduit (`owner`, `docstatus`…). */
function axisTitle(g: AggregateGroup | null | undefined): string {
  if (!g) return ''
  return g.label ?? t.report.system[g.field] ?? g.field
}
const rowTitle = computed(() => axisTitle(result.value?.group))
const colTitle = computed(() => axisTitle(result.value?.group2))

const label = (g: AggregateGroup | null | undefined, key: Key): string => groupLabel(g ?? null, key, links.title)

interface Matrix {
  rows: { key: Key; label: string; cells: (number | string | null)[] }[]
  cols: { key: Key; label: string }[]
}

const table = computed<Matrix | null>(() => {
  const res = result.value
  const g1 = res?.group
  const g2 = res?.group2
  if (!res || !g1 || !g2) return null
  const rowIx = new Map<string, number>()
  const rows: Matrix['rows'] = []
  const colIx = new Map<string, number>()
  const cols: { key: Key }[] = []
  for (const r of res.rows) {
    if (!Array.isArray(r.key) || r.key.length !== 2) continue
    const [k1, k2] = r.key as [Key, Key]
    let ri = rowIx.get(JSON.stringify(k1))
    if (ri === undefined) {
      ri = rows.length
      rowIx.set(JSON.stringify(k1), ri)
      rows.push({ key: k1, label: label(g1, k1), cells: [] })
    }
    let ci = colIx.get(JSON.stringify(k2))
    if (ci === undefined) {
      ci = cols.length
      colIx.set(JSON.stringify(k2), ci)
      cols.push({ key: k2 })
    }
    rows[ri]!.cells[ci] = r.values[0] ?? null
  }
  for (const row of rows) while (row.cells.length < cols.length) row.cells.push(null)
  return { rows, cols: cols.map((c) => ({ key: c.key, label: label(g2, c.key) })) }
})

const cellText = (v: number | string | null | undefined): string => formatMetric(v ?? null, metric.value ?? undefined)

/** La somme d'une ligne ou d'une colonne : les Decimal s'additionnent en chaîne exacte, les autres en nombre. */
function totalOf(values: (number | string | null | undefined)[]): number | string | null {
  const present = values.filter((v): v is number | string => v !== null && v !== undefined)
  if (!present.length) return null
  if (present.every((v): v is string => typeof v === 'string')) return sumDecimals(present, metric.value?.decimals ?? 0)
  return present.reduce<number>((a, v) => a + Number(v), 0)
}
const rowTotal = (cells: (number | string | null)[]): number | string | null => (canTotal.value ? totalOf(cells) : null)
const colTotal = (ci: number): number | string | null => (canTotal.value ? totalOf(table.value?.rows.map((r) => r.cells[ci]) ?? []) : null)
const grandTotal = computed(() => (canTotal.value && table.value ? totalOf(table.value.rows.flatMap((r) => r.cells)) : null))

// ── Export CSV : la matrice telle qu'elle est affichée, avec ses totaux ──
const exporting = ref(false)
function csvValue(v: number | string | null | undefined): string {
  if (v === null || v === undefined) return ''
  return String(v).replace('.', ',')
}
async function exportCsv(): Promise<void> {
  const tb = table.value
  if (!tb) return
  exporting.value = true
  try {
    const headers = [rowTitle.value, ...tb.cols.map((c) => c.label), t.report.total]
    const body = tb.rows.map((r) => [r.label, ...r.cells.map(csvValue), csvValue(rowTotal(r.cells))])
    body.push([t.report.total, ...tb.cols.map((_, i) => csvValue(colTotal(i))), csvValue(grandTotal.value)])
    const textual = [true, ...tb.cols.map(() => false), false]
    if ((await host.saveText(csvFilename(props.doctype, todayIn(props.meta.timezone)), buildCsv(headers, body, textual))) !== 'saved') return
    notify.success(t.report.exported(tb.rows.length))
  } catch (e) {
    notify.error(e)
  } finally {
    exporting.value = false
  }
}
</script>

<template>
  <div class="report" data-testid="matrix">
    <div class="desk-toolbar report-bar">
      <span class="desk-muted" data-testid="matrix-title">{{ rowTitle }} × {{ colTitle }}</span>
      <span class="desk-spacer" />
      <Button
        v-if="meta.rights.export !== undefined && meta.rights.export !== 'none'"
        icon="pi pi-download"
        :label="t.report.export"
        size="small"
        severity="secondary"
        outlined
        :loading="exporting"
        :disabled="loading || !table?.rows.length"
        data-testid="matrix-export"
        @click="exportCsv"
      />
    </div>

    <p v-if="failure" class="desk-muted block-error" data-testid="matrix-error">{{ failure }}</p>

    <div v-if="table" class="desk-card">
      <table class="chart-table report-table matrix-table">
        <thead>
          <tr>
            <th scope="col">{{ rowTitle }}</th>
            <th v-for="c in table.cols" :key="JSON.stringify(c.key)" scope="col" class="num">{{ c.label }}</th>
            <th v-if="canTotal" scope="col" class="num">{{ t.report.total }}</th>
          </tr>
        </thead>
        <tbody>
          <tr v-for="(r, i) in table.rows" :key="JSON.stringify(r.key)" :data-testid="`matrix-row-${i}`">
            <th scope="row">{{ r.label }}</th>
            <td v-for="(v, j) in r.cells" :key="j" class="num">{{ cellText(v) }}</td>
            <td v-if="canTotal" class="num" data-testid="matrix-line-total">{{ cellText(rowTotal(r.cells)) }}</td>
          </tr>
          <tr v-if="!table.rows.length && !loading"><td class="desk-muted" :colspan="table.cols.length + 2">{{ t.list.emptyFiltered }}</td></tr>
        </tbody>
        <tfoot v-if="canTotal && table.rows.length">
          <tr data-testid="matrix-total">
            <th scope="row">{{ t.report.total }}</th>
            <td v-for="(_, j) in table.cols" :key="j" class="num">{{ cellText(colTotal(j)) }}</td>
            <td class="num">{{ cellText(grandTotal) }}</td>
          </tr>
        </tfoot>
      </table>
      <p v-if="result?.truncated" class="desk-muted block-foot">{{ t.matrix.truncated(result.rows.length) }}</p>
    </div>
  </div>
</template>
