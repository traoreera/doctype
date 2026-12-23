import { flushPromises, mount, type VueWrapper } from '@vue/test-utils'
import { createPinia } from 'pinia'
import PrimeVue from 'primevue/config'
import Select from 'primevue/select'
import ConfirmationService from 'primevue/confirmationservice'
import ToastService from 'primevue/toastservice'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { createMemoryHistory, createRouter } from 'vue-router'
import type { DevDefinition } from '@/lib/doctypebuilder'
import { SERVICES } from '@/lib/services'
import type { AuthPermission } from '@/lib/xauth'
import DoctypeBuilderView from '@/views/DoctypeBuilderView.vue'

/**
 * Le constructeur en mode ORGANISATION (`/custom-doctypes`) : la section « Droits » du panneau du type écrit `permissions:` dans la
 * définition que `saveCustomDocType` envoie — des grants existants (`@authenticated` ou les permissions délégables du tenant), jamais de code.
 */
const perm = (name: string): AuthPermission => ({ id: name, name, description: `${name} descr`, source_plugin: 'sales', tenant_grantable: true, group: 'Ventes', active: true })

let wrapper: VueWrapper | null = null
afterEach(() => {
  wrapper?.unmount()
  wrapper = null
  document.body.innerHTML = ''
})

async function open(api: Record<string, unknown> = {}, auth: Record<string, unknown> | null = null) {
  const services = {
    doctypes: vi.fn(async () => [{ name: 'Country', label: 'Pays' }]),
    customDocTypes: vi.fn(async () => ({ items: [] })),
    checkCustomDocType: vi.fn(async (d: DevDefinition) => ({ name: d.name, views: ['list', 'report'], grants: [] })),
    saveCustomDocType: vi.fn(async (d: DevDefinition) => ({ name: d.name, definition: d, views: ['list', 'report'], grants: [] })),
    deleteCustomDocType: vi.fn(async () => ({ deleted: true })),
    ...api,
  }
  const router = createRouter({
    history: createMemoryHistory(),
    routes: [
      { path: '/custom-doctypes', name: 'tenant-doctypes', component: { render: () => null } },
      { path: '/custom-doctypes/new', name: 'tenant-doctype-new', component: DoctypeBuilderView, props: { organization: true } },
      { path: '/custom-doctypes/:doctype', name: 'tenant-doctype', component: DoctypeBuilderView, props: (r) => ({ doctype: String(r.params.doctype), organization: true }) },
    ],
  })
  await router.push('/custom-doctypes/new')
  await router.isReady()
  wrapper = mount({ template: '<RouterView />' }, {
    attachTo: document.body,
    global: {
      plugins: [PrimeVue, ConfirmationService, ToastService, createPinia(), router],
      provide: { [SERVICES as symbol]: { transport: {}, config: { baseUrl: '', loginUrl: null }, api: services, auth } },
    },
  })
  await flushPromises()
  return { w: wrapper, api: services, router }
}
const q = (id: string) => document.body.querySelector<HTMLElement>(`[data-testid="${id}"]`)
const click = async (id: string) => {
  q(id)!.click()
  await flushPromises()
}
const type = async (id: string, value: string) => {
  const input = q(id) as HTMLInputElement
  input.value = value
  input.dispatchEvent(new Event('input'))
  await flushPromises()
}
const select = async (testid: string, value: unknown) => {
  const found = wrapper!.findAllComponents(Select).find((c) => c.attributes('data-testid') === testid)
  expect(found, `Select ${testid}`).toBeTruthy()
  found!.vm.$emit('update:modelValue', value)
  await flushPromises()
}

describe('le constructeur de DocTypes (mode organisation)', () => {
  it('la section « Droits » ouvre une action aux grants choisis, et la définition enregistrée les porte', async () => {
    const grantable = vi.fn(async () => [perm('sales:invoice:read'), perm('stock:item:read')])
    const { api } = await open({}, { grantable })
    expect(q('dev-perm-read')).not.toBeNull()
    expect(q('dev-perm-submit')).toBeNull() // pas soumettable : pas d'actions submit/cancel
    expect(q('dev-perm-mode-read')?.textContent).toContain('Administrateurs')

    await select('dev-perm-mode-read', 'custom')
    expect(q('dev-perm-grant-read-0')).not.toBeNull() // une première ligne, ouverte sur « tous les connectés »
    await click('dev-perm-add-read')
    await select('dev-perm-grant-read-1', 'stock:item:read')
    const own = wrapper!.findAllComponents({ name: 'Checkbox' }).find((c) => c.attributes('data-testid') === 'dev-perm-own-read-1')
    own!.vm.$emit('update:modelValue', true)
    await flushPromises()

    await type('dev-type-name', 'Note')
    await click('custom-doctype-save')
    const sent = api.saveCustomDocType.mock.calls.at(-1)![0] as DevDefinition
    expect(sent.permissions).toMatchObject({
      read: ['@authenticated', { grant: 'stock:item:read', if_owner: true }],
    })
    // Les actions non touchées ne sont PAS dans la définition : le serveur y met les administrateurs.
    expect((sent.permissions as Record<string, unknown>).write).toBeUndefined()
  })

  it('« Personne » ferme l’action (`[]`), « Administrateurs » retire la clé', async () => {
    const { api } = await open()
    await select('dev-perm-mode-write', 'closed')
    await select('dev-perm-mode-read', 'custom')
    await select('dev-perm-mode-read', 'default')
    await type('dev-type-name', 'Note')
    await click('custom-doctype-save')
    const sent = api.saveCustomDocType.mock.calls.at(-1)![0] as DevDefinition
    expect((sent.permissions as Record<string, unknown>).write).toEqual([])
    expect((sent.permissions as Record<string, unknown>).read).toBeUndefined()
  })

  it('pas de section « Droits » en mode développeur (le YAML du plugin garde ses propres grants)', async () => {
    const services = {
      doctypes: vi.fn(async () => [{ name: 'Order', label: 'Commande' }]),
      devDefinition: vi.fn(async () => { throw new Error('absent') }),
      devCheck: vi.fn(),
    }
    const router = createRouter({ history: createMemoryHistory(), routes: [{ path: '/dev/doctype', name: 'dev-doctype', component: DoctypeBuilderView, props: true }] })
    await router.push('/dev/doctype')
    await router.isReady()
    wrapper = mount({ template: '<RouterView />' }, {
      attachTo: document.body,
      global: { plugins: [PrimeVue, ConfirmationService, ToastService, createPinia(), router], provide: { [SERVICES as symbol]: { transport: {}, config: { baseUrl: '', loginUrl: null, developer: true }, api: services } } },
    })
    await flushPromises()
    expect(q('dev-perm-read')).toBeNull()
  })
})
