import { flushPromises, mount } from '@vue/test-utils'
import PrimeVue from 'primevue/config'
import { expect, it, vi } from 'vitest'
import { h } from 'vue'
import { lazyView } from '@/lib/lazyview'

it('un morceau introuvable (Desk mis à jour, réseau coupé) se dit, au lieu de laisser un vide', async () => {
  vi.spyOn(console, 'error').mockImplementation(() => {})
  const View = lazyView(() => Promise.reject(new TypeError('Failed to fetch dynamically imported module')))
  const w = mount({ render: () => h(View, { doctype: 'Task' }) }, { global: { plugins: [PrimeVue], config: { errorHandler: () => {} } } })
  await flushPromises()
  expect(w.find('[data-testid="lazy-failed"]').text()).toContain('Recharger la page')
  w.unmount()
})
