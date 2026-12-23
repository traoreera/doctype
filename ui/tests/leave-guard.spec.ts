import { flushPromises, mount } from '@vue/test-utils'
import { createPinia } from 'pinia'
import PrimeVue from 'primevue/config'
import ConfirmationService from 'primevue/confirmationservice'
import ToastService from 'primevue/toastservice'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { computed, defineComponent, h, ref } from 'vue'
import { createMemoryHistory, createRouter, RouterView } from 'vue-router'
import { SEND_PATIENCE, useLeaveGuard } from '@/composables/useLeaveGuard'
import { ApiError } from '@/lib/api'
import { SERVICES } from '@/lib/services'
import type { DocRecord } from '@/lib/types'
import FormView from '@/views/FormView.vue'
import { CUSTOMER, INVOICE } from './fixtures'
import { menuItem, openMore } from './menu'
import { captureToasts } from './views-fixtures'

/** Une saisie non enregistrée ne se perd jamais sans une question : ni en quittant la page, ni en y montrant autre chose, ni en fermant l'onglet. */
interface Question { accept?: () => void; reject?: () => void }
const asked = vi.hoisted(() => [] as { accept?: () => void; reject?: () => void }[])
vi.mock('primevue/useconfirm', async (original) => ({
  ...(await original<object>()),
  useConfirm: () => ({ require: (o: Question) => asked.push(o), close: () => {} }),
}))
const toasts = captureToasts()
let wrapper: ReturnType<typeof mount> | null = null
beforeEach(() => void (asked.length = 0))
afterEach(() => { wrapper?.unmount(); wrapper = null; document.body.innerHTML = '' })

const closing = (): boolean => !window.dispatchEvent(new Event('beforeunload', { cancelable: true }))
/** Répond à la question posée (il doit y en avoir exactement une), et laisse la navigation finir. */
async function answer(what: 'accept' | 'reject'): Promise<void> {
  expect(asked).toHaveLength(1)
  asked.pop()![what]!()
  await flushPromises()
}

const rec = (doctype: string, name: string, data: Record<string, unknown>, version = 1): DocRecord => ({
  doctype, name, owner: 'u', creation: '2026-01-01T00:00:00+00:00', modified: '2026-01-01T00:00:00+00:00', version, docstatus: 0, amended_from: null, data,
})

describe('une fiche en cours de saisie', () => {
  async function setup(at: string, over: Record<string, unknown> = {}) {
    const api = {
      meta: vi.fn(async (d: string) => ({ Customer: { ...CUSTOMER, allow_rename: true }, Invoice: INVOICE })[d]),
      doctypes: vi.fn(async () => []),
      get: vi.fn(async (d: string, name: string) => rec(d, name, { customer_name: `Client ${name}` })),
      history: vi.fn(async () => ({ items: [], total: 0, limit: 20, offset: 0 })),
      search: vi.fn(async () => []),
      list: vi.fn(async () => ({ items: [], total: 0, limit: 1, offset: 0 })),
      rename: vi.fn(),
      ...over,
    }
    const router = createRouter({
      history: createMemoryHistory(),
      routes: [
        { path: '/app/:doctype/new', name: 'new', component: FormView, props: (r) => ({ doctype: r.params.doctype, name: null }) },
        { path: '/app/:doctype/:name', name: 'form', component: FormView, props: true },
        { path: '/app/:doctype', name: 'list', component: { render: () => h('div', 'liste') }, props: true },
      ],
    })
    wrapper = mount(defineComponent({ render: () => h(RouterView) }), {
      attachTo: document.body,
      global: { plugins: [PrimeVue, ToastService, ConfirmationService, createPinia(), router], provide: { [SERVICES as symbol]: { transport: {}, config: { baseUrl: '', loginUrl: null }, api } } },
    })
    await router.push(at)
    await flushPromises()
    const input = () => wrapper!.find('[data-field="customer_name"] input')
    const go = async (path: string) => { void router.push(path); await flushPromises() }
    return { api, router, input, go, typed: () => (input().element as HTMLInputElement).value, here: () => router.currentRoute.value.fullPath }
  }

  it.each([
    ['une autre fiche du même type', '/app/Customer/b'],
    ['une fiche d’un autre type', '/app/Invoice/f'],
    ['une fiche neuve', '/app/Customer/new'],
    ['la liste', '/app/Customer'],
  ])('%s : on demande ; « rester » garde ce qu’on a tapé, « quitter » y va', async (_what, to) => {
    const f = await setup('/app/Customer/a')
    await f.input().setValue('En cours de saisie')
    await f.go(to)
    expect(f.here()).toBe('/app/Customer/a')
    await answer('reject')
    expect([f.here(), f.typed()]).toEqual(['/app/Customer/a', 'En cours de saisie'])
    await f.go(to)
    await answer('accept')
    expect(f.here()).toBe(to)
  })

  it('« Précédent » vers une autre fiche demande aussi', async () => {
    const f = await setup('/app/Customer/a')
    await f.go('/app/Customer/b')
    await f.input().setValue('En cours')
    f.router.back()
    await flushPromises()
    await answer('reject')
    expect([f.here(), f.typed()]).toEqual(['/app/Customer/b', 'En cours'])
  })

  it('déjà partie, la fiche suivante se charge encore : on ne redemande pas pour la saisie abandonnée', async () => {
    const f = await setup('/app/Customer/a')
    await f.input().setValue('En cours')
    f.api.get.mockImplementationOnce(() => new Promise(() => {}))
    await f.go('/app/Customer/b')
    await answer('accept')
    await f.go('/app/Customer')
    expect(asked).toHaveLength(0)
    expect(f.here()).toBe('/app/Customer')
  })

  it('rien de tapé : on passe d’une fiche à l’autre sans question', async () => {
    const f = await setup('/app/Customer/a')
    await f.go('/app/Customer/b')
    expect(asked).toHaveLength(0)
    expect(f.typed()).toBe('Client b')
  })

  it('l’adresse change sans changer de fiche : pas de question, la saisie reste', async () => {
    const f = await setup('/app/Customer/a')
    await f.input().setValue('En cours')
    await f.go('/app/Customer/a?comment=1')
    expect(asked).toHaveLength(0)
    expect(f.typed()).toBe('En cours')
  })

  it('un formulaire neuf que l’on remplace par une copie : on demande', async () => {
    const f = await setup('/app/Customer/new')
    await f.input().setValue('En cours')
    await f.go('/app/Customer/new?copy=b')
    await answer('reject')
    expect(f.typed()).toBe('En cours')
  })

  it('créer un document l’enregistre : l’adresse prend son nom sans question', async () => {
    const f = await setup('/app/Customer/new', { create: vi.fn(async () => rec('Customer', 'c1', { customer_name: 'Neuf' })) })
    await f.input().setValue('Neuf')
    await wrapper!.find('[data-testid="save"]').trigger('click')
    await flushPromises()
    expect(asked).toHaveLength(0)
    expect(f.here()).toBe('/app/Customer/c1')
  })

  it('fermer l’onglet prévient, même pendant l’envoi ; plus une fois enregistré', async () => {
    let done!: (r: DocRecord) => void
    const f = await setup('/app/Customer/a', { update: vi.fn(() => new Promise<DocRecord>((r) => (done = r))) })
    expect(closing()).toBe(false)
    await f.input().setValue('Neuf')
    expect(closing()).toBe(true)
    await wrapper!.find('[data-testid="save"]').trigger('click')
    await flushPromises()
    expect(closing()).toBe(true)
    done(rec('Customer', 'a', { customer_name: 'Neuf' }, 2))
    await flushPromises()
    expect(closing()).toBe(false)
  })

  describe('partir pendant l’envoi', () => {
    /** Une fiche dont l’enregistrement est en vol : `settle` le fait répondre. */
    async function sending(at: string, call: 'update' | 'create') {
      let settle!: { ok: (r: DocRecord) => void; refuse: (e: unknown) => void }
      const pending = vi.fn(() => new Promise<DocRecord>((ok, refuse) => (settle = { ok, refuse })))
      const f = await setup(at, { [call]: pending })
      await f.input().setValue('En cours')
      await wrapper!.find('[data-testid="save"]').trigger('click')
      await flushPromises()
      expect(pending).toHaveBeenCalledTimes(1)
      return { ...f, settle: () => settle }
    }

    it('la navigation attend la réponse : acceptée, on part sans question', async () => {
      const f = await sending('/app/Customer/a', 'update')
      await f.go('/app/Customer')
      expect([f.here(), asked.length]).toEqual(['/app/Customer/a', 0]) // ni partie, ni question : elle attend
      f.settle().ok(rec('Customer', 'a', { customer_name: 'En cours' }, 2))
      await flushPromises()
      expect([f.here(), asked.length]).toEqual(['/app/Customer', 0])
    })

    it('refusée, on reste devant le refus, la saisie intacte', async () => {
      const f = await sending('/app/Customer/a', 'update')
      await f.go('/app/Customer/b')
      f.settle().refuse(new ApiError(422, 'validation_failed', 'Données invalides', [{ field: 'customer_name', message: 'Trop long', type: 'value_error' }]))
      await flushPromises()
      // Avant : on était déjà sur l’autre fiche, avec un message d’erreur pour toute trace de ce qu’on avait tapé.
      expect([f.here(), f.typed(), asked.length]).toEqual(['/app/Customer/a', 'En cours', 0])
      expect(wrapper!.find('[data-testid="error-customer_name"]').exists()).toBe(true) // le refus est là, sous son champ
      await f.go('/app/Customer/b') // repartir, cette fois sans envoi en vol : la question ordinaire
      await answer('accept')
      expect(f.here()).toBe('/app/Customer/b')
    })

    it('un document créé pendant qu’on part : il est enregistré, et on arrive où l’on allait', async () => {
      const f = await sending('/app/Customer/new', 'create')
      await f.go('/app/Customer')
      f.settle().ok(rec('Customer', 'c1', { customer_name: 'En cours' }))
      await flushPromises()
      expect([f.here(), asked.length]).toEqual(['/app/Customer', 0]) // pas ramené de force sur la fiche créée
      expect(toasts.summaries()).toContain('Document créé')
    })

    it('un envoi qui ne répond pas ne retient personne : passé un délai, la question ordinaire', async () => {
      vi.useFakeTimers()
      try {
        const f = await sending('/app/Customer/a', 'update')
        await f.go('/app/Customer')
        await vi.advanceTimersByTimeAsync(SEND_PATIENCE - 100)
        expect([f.here(), asked.length]).toEqual(['/app/Customer/a', 0])
        await vi.advanceTimersByTimeAsync(200)
        await answer('accept')
        expect(f.here()).toBe('/app/Customer')
      } finally {
        vi.useRealTimers()
      }
    })
  })

  it('renommer relirait la fiche : on enregistre d’abord', async () => {
    const f = await setup('/app/Customer/a')
    await f.input().setValue('En cours')
    await openMore(wrapper!)
    menuItem('rename')!.click()
    await flushPromises()
    expect(document.querySelector('[data-testid="rename-dialog"]')).toBeNull()
    expect(toasts.summaries()).toContain('Enregistrez vos modifications avant de renommer')
    expect(f.typed()).toBe('En cours')
  })
})

describe('un éditeur, même page pour plusieurs types', () => {
  const draft = ref('')
  async function setup(options: Parameters<typeof useLeaveGuard>[2] = {}) {
    draft.value = ''
    const Editor = defineComponent({ setup() { useLeaveGuard(() => !!draft.value, 'Partir ?', options); const n = computed(() => draft.value.length); return () => h('p', n.value) } })
    const router = createRouter({ history: createMemoryHistory(), routes: [{ path: '/edit/:doctype', component: Editor }, { path: '/ailleurs', component: { render: () => null } }] })
    await router.push('/edit/A?view=x')
    wrapper = mount(defineComponent({ render: () => h(RouterView) }), { global: { plugins: [PrimeVue, router] } })
    await flushPromises()
    draft.value = 'brouillon'
    return { go: async (path: string) => { void router.push(path); await flushPromises() }, here: () => router.currentRoute.value.fullPath }
  }

  it('demande pour un autre type, pas pour un paramètre d’adresse', async () => {
    const e = await setup()
    await e.go('/edit/A?view=y')
    expect(asked).toHaveLength(0)
    await e.go('/edit/B')
    await answer('reject')
    expect(e.here()).toBe('/edit/A?view=y')
  })

  it('une vue qui démonte l’éditeur se déclare ; une page qui demande elle-même ne pose pas deux questions', async () => {
    const e = await setup({ loses: (to, from) => to.query.view !== from.query.view })
    await e.go('/edit/A?view=y')
    await answer('accept')
    expect(e.here()).toBe('/edit/A?view=y')
    wrapper!.unmount()
    const embedded = await setup({ loses: false })
    await embedded.go('/edit/B')
    expect(asked).toHaveLength(0)
    await embedded.go('/ailleurs')
    expect(asked).toHaveLength(1) // quitter la page, elle, reste gardée
  })

  it('n’écoute plus l’onglet une fois partie', async () => {
    await setup()
    expect(closing()).toBe(true)
    wrapper!.unmount()
    wrapper = null
    expect(closing()).toBe(false)
  })
})

describe('aucun écran d’édition sans garde', () => {
  it('qui sait qu’il a une saisie non enregistrée la protège', () => {
    const views = import.meta.glob('/src/**/*.vue', { query: '?raw', import: 'default', eager: true }) as Record<string, string>
    const bare = Object.entries(views).filter(([, code]) => /const dirty = computed/.test(code) && !/useLeaveGuard\(/.test(code)).map(([path]) => path)
    expect(bare).toEqual([])
    expect(Object.values(views).filter((code) => /useLeaveGuard\(/.test(code)).length).toBeGreaterThan(6)
  })
})
