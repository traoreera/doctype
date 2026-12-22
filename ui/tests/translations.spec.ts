import { flushPromises, mount, type VueWrapper } from '@vue/test-utils'
import PrimeVue from 'primevue/config'
import ConfirmationService from 'primevue/confirmationservice'
import ToastService from 'primevue/toastservice'
import { afterEach, describe, expect, it, vi } from 'vitest'
import TranslationsView from '@/views/TranslationsView.vue'
import { SERVICES } from '@/lib/services'
import type { TranslationCatalog } from '@/lib/types'
import { captureToasts } from './views-fixtures'

const inherited: TranslationCatalog = { messages: { Invoice: 'Plugin invoice', Customer: 'Plugin customer' }, context: { 'Invoice|Status': 'Plugin status' } }
const empty: TranslationCatalog = { messages: {}, context: {} }
const toasts = captureToasts()
let wrapper: VueWrapper | null = null

afterEach(() => {
  wrapper?.unmount()
  wrapper = null
  document.body.innerHTML = ''
})

function open(organization: TranslationCatalog = empty) {
  const tenantTranslations = vi.fn(async () => ({ language: 'fr', inherited, organization, catalog: inherited }))
  const saveTenantTranslations = vi.fn(async (_language: string, catalog: TranslationCatalog) => ({
    language: 'fr', inherited, organization: catalog, catalog,
  }))
  const deleteTenantTranslations = vi.fn(async () => {})
  const saveText = vi.fn(async () => 'saved' as const)
  wrapper = mount(TranslationsView, {
    attachTo: document.body,
    global: {
      plugins: [PrimeVue, ConfirmationService, ToastService],
      provide: { [SERVICES as symbol]: { api: { tenantTranslations, saveTenantTranslations, deleteTenantTranslations }, host: { saveText } } },
    },
  })
  return { w: wrapper, tenantTranslations, saveTenantTranslations, deleteTenantTranslations, saveText }
}

const query = (id: string) => document.body.querySelector<HTMLElement>(`[data-testid="${id}"]`)

describe('traductions de l’organisation', () => {
  it('surcharge un libellé hérité et l’enregistre dans le catalogue du tenant', async () => {
    const { saveTenantTranslations } = open()
    await flushPromises()
    expect(query('translation-row-messages-Invoice')?.textContent).toContain('Plugin invoice')
    await wrapper!.find('[data-testid="translation-input-messages-Invoice"]').setValue('Facture')
    expect((query('translations-save') as HTMLButtonElement).disabled).toBe(false)
    query('translations-save')!.click()
    await flushPromises()
    expect(saveTenantTranslations).toHaveBeenCalledWith('fr', { messages: { Invoice: 'Facture' }, context: {} })
    expect(toasts.summaries()).toContain('Traductions enregistrées pour cette organisation.')
  })

  it('importe et exporte un CSV, puis remet l’organisation au catalogue du plugin', async () => {
    const { deleteTenantTranslations, saveText } = open({ messages: { Invoice: 'Facture' }, context: {} })
    await flushPromises()
    const input = query('translations-file') as HTMLInputElement
    Object.defineProperty(input, 'files', { value: [new File(['type;key;translation\r\nmessage;New;Nouveau\r\n'], 'fr.csv')], configurable: true })
    input.dispatchEvent(new Event('change'))
    await flushPromises()
    expect(query('translation-row-messages-New')).not.toBeNull()
    query('translations-export')!.click()
    await flushPromises()
    expect(saveText).toHaveBeenCalledWith('translations-fr.csv', expect.stringContaining('message;New;Nouveau'))

    query('translations-reset')!.click()
    query('translations-save')!.click()
    await flushPromises()
    expect(deleteTenantTranslations).toHaveBeenCalledWith('fr')
  })
})