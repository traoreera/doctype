import { flushPromises, mount, type VueWrapper } from '@vue/test-utils'
import { createPinia } from 'pinia'
import PrimeVue from 'primevue/config'
import ToastService from 'primevue/toastservice'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { createMemoryHistory, createRouter } from 'vue-router'
import ReportsView from '@/views/ReportsView.vue'
import FilterBar from '@/components/FilterBar.vue'
import Paginator from 'primevue/paginator'
import { SERVICES } from '@/lib/services'
import type { PluginReportResult, Right } from '@/lib/types'
import { CUSTOMER } from './fixtures'

const report: PluginReportResult = {
  name: 'sales.customers',
  label: 'Customers by type',
  doctype: 'Customer',
  columns: [{ fieldname: 'customer_name', label: 'Customer', fieldtype: 'Text' }, { fieldname: 'type', label: 'Type', fieldtype: 'Select' }],
  items: [
    { name: 'c1', data: { customer_name: '=2+2', type: 'Particulier' } },
  ],
  total: 3,
  limit: 1,
  offset: 0,
}
const reportList = [{ name: 'sales.customers', label: 'Customers by type', doctype: 'Customer', filters: ['type'], page_size: 1 }]
let wrapper: VueWrapper | null = null

afterEach(() => {
  wrapper?.unmount()
  wrapper = null
  document.body.innerHTML = ''
})

async function open({ name, rights = 'all' }: { name?: string; rights?: Right } = {}) {
  const pluginReports = vi.fn(async () => ({ items: reportList }))
  const meta = vi.fn(async () => ({ ...CUSTOMER, rights: { ...CUSTOMER.rights, export: rights } }))
  const runPluginReport = vi.fn(async (_name: string, _filters: Record<string, unknown>, _limit?: number, offset = 0) => ({
    ...report,
    offset,
  }))
  const saveText = vi.fn(async () => 'saved' as const)
  const router = createRouter({ history: createMemoryHistory(), routes: [{ path: '/reports/:report?', name: 'reports', component: ReportsView, props: true }] })
  await router.push(name ? `/reports/${name}` : '/reports')
  await router.isReady()
  wrapper = mount(ReportsView, {
    props: { report: name },
    global: {
      plugins: [createPinia(), PrimeVue, ToastService, router],
      provide: { [SERVICES as symbol]: { api: { pluginReports, meta, runPluginReport }, host: { saveText } } },
    },
  })
  await flushPromises()
  return { w: wrapper, pluginReports, runPluginReport, saveText }
}

describe('rapports déclarés par plugin', () => {
  it('liste les rapports, filtre avec les champs déclarés et pagine', async () => {
    const { w, runPluginReport } = await open({ name: 'sales.customers' })
    expect(w.find('[data-testid="reports-title"]').text()).toBe('Customers by type')
    expect(w.find('[data-testid="reports-table"]').text()).toContain('=2+2')
    const filters = w.findComponent(FilterBar)
    filters.vm.$emit('update:rows', [{ id: 1, field: 'type', op: '=', value: 'Particulier' }])
    filters.vm.$emit('apply')
    await flushPromises()
    expect(runPluginReport).toHaveBeenLastCalledWith('sales.customers', { type: 'Particulier' }, 1, 0)
    w.findComponent(Paginator).vm.$emit('page', { first: 1, rows: 1 })
    await flushPromises()
    expect(runPluginReport).toHaveBeenLastCalledWith('sales.customers', { type: 'Particulier' }, 1, 1)
  })

  it('neutralise les cellules de formule à l’export et respecte le droit export', async () => {
    const allowed = await open({ name: 'sales.customers' })
    allowed.w.find('[data-testid="reports-export"]').element.dispatchEvent(new MouseEvent('click', { bubbles: true }))
    await flushPromises()
    expect(allowed.saveText).toHaveBeenCalledWith(expect.stringMatching(/^customers-by-type-\d{4}-\d{2}-\d{2}\.csv$/), expect.stringContaining("'=2+2"))
    allowed.w.unmount()
    wrapper = null
    document.body.innerHTML = ''

    const denied = await open({ name: 'sales.customers', rights: 'none' })
    expect(denied.w.find('[data-testid="reports-export"]').exists()).toBe(false)
  })
})