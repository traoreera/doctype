import { flushPromises, mount } from '@vue/test-utils'
import { createPinia } from 'pinia'
import PrimeVue from 'primevue/config'
import ConfirmationService from 'primevue/confirmationservice'
import ToastService from 'primevue/toastservice'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { defineComponent, h } from 'vue'
import Select from 'primevue/select'
import { createMemoryHistory, createRouter, RouterView, type Router } from 'vue-router'
import FormView from '@/views/FormView.vue'
import { ApiError } from '@/lib/api'
import { SEND_PATIENCE } from '@/composables/useLeaveGuard'
import { SERVICES } from '@/lib/services'
import type { DocRecord, DocTypeMeta } from '@/lib/types'
import { formatDate, todayIn } from '@/lib/format'
import { recentsKey } from '@/lib/recents'
import { CUSTOMER, INVOICE, MOVE, STOCK_ENTRY } from './fixtures'
import { menuItem, openMore } from './menu'
import { captureToasts } from './views-fixtures'

// PrimeVue monte la boîte de confirmation dans un composant à part : ici on garde seulement ce qu'on lui demande, pour
// pouvoir « cliquer » sur Supprimer en appelant `accept` au moment voulu.
const asked = vi.hoisted(() => [] as { accept?: () => unknown | Promise<unknown> }[])
vi.mock('primevue/useconfirm', async (original) => ({
  ...(await original<object>()),
  useConfirm: () => ({ require: (o: { accept?: () => unknown }) => asked.push(o) }),
}))

const toasts = captureToasts()

/**
 * Partir pendant l'envoi d'une SAISIE. La navigation attend maintenant la réponse (`useLeaveGuard`) : c'est ce qui garde l'utilisateur devant
 * un refus. Il reste un chemin vers « ailleurs pendant que l'envoi vole encore », celui que les tests ci-dessous défendent : la réponse ne
 * vient pas, la patience s'épuise, la question ordinaire tombe, et l'utilisateur choisit de quitter.
 */
async function leaveUnanswered(router: Router, path: string): Promise<void> {
  const before = asked.length
  vi.useFakeTimers()
  try {
    const gone = router.push(path)
    await vi.advanceTimersByTimeAsync(SEND_PATIENCE)
    expect(asked.length).toBe(before + 1)
    asked.at(-1)!.accept!()
    await gone
  } finally {
    vi.useRealTimers()
  }
  await flushPromises()
}

/** Une promesse qu'on résout à la main : pour fixer l'ordre dans lequel les réponses du serveur arrivent. */
function deferred<T>() {
  let resolve!: (v: T) => void
  let reject!: (e: unknown) => void
  const promise = new Promise<T>((res, rej) => ((resolve = res), (reject = rej)))
  return { promise, resolve, reject }
}

const rec = (doctype: string, name: string, data: Record<string, unknown>, version = 1): DocRecord => ({
  doctype, name, owner: 'u', creation: '2026-01-01T00:00:00+00:00', modified: '2026-01-01T00:00:00+00:00', version, docstatus: 0, amended_from: null, data,
})

function setup(overrides: Record<string, unknown> = {}, attach = false) {
  const metas: Record<string, DocTypeMeta> = { Customer: CUSTOMER, Invoice: INVOICE, 'Stock Entry': STOCK_ENTRY, Move: MOVE }
  const api = {
    meta: vi.fn(async (d: string) => metas[d]),
    doctypes: vi.fn(async () => []),
    get: vi.fn(),
    create: vi.fn(),
    update: vi.fn(),
    remove: vi.fn(),
    submit: vi.fn(),
    cancel: vi.fn(),
    amend: vi.fn(),
    history: vi.fn(async () => ({ items: [], total: 0, limit: 20, offset: 0 })),
    search: vi.fn(async () => []),
    list: vi.fn(async () => ({ items: [], total: 0, limit: 1, offset: 0 })),
    ...overrides,
  }
  const router = createRouter({
    history: createMemoryHistory(),
    routes: [
      { path: '/app/:doctype/new', name: 'new', component: FormView, props: (r) => ({ doctype: r.params.doctype, name: null }) },
      { path: '/app/:doctype/:name', name: 'form', component: FormView, props: true },
      { path: '/app/:doctype', name: 'list', component: { render: () => h('div', 'liste') }, props: true },
    ],
  })
  const Root = defineComponent({ render: () => h(RouterView) })
  const w = mount(Root, {
    ...(attach ? { attachTo: document.body } : {}),
    global: {
      plugins: [PrimeVue, ToastService, ConfirmationService, createPinia(), router],
      provide: { [SERVICES as symbol]: { transport: {}, config: { baseUrl: '', loginUrl: null }, api } },
    },
  })
  return { w, api, router }
}

const nameInput = (w: ReturnType<typeof setup>['w']) => w.find('[data-field="customer_name"] input')
const title = (w: ReturnType<typeof setup>['w']) => w.find('[data-testid="form-title"]').text()

describe('FormView : une réponse tardive ne touche pas la page où l’on est', () => {
  it('un chargement lent, dépassé par une autre page, ne l’écrase pas', async () => {
    const slow = deferred<DocRecord>()
    const { w, api, router } = setup({
      get: vi.fn((_d: string, name: string) => (name === 'a' ? slow.promise : Promise.resolve(rec('Customer', 'b', { customer_name: 'Bravo' })))),
    })
    await router.push('/app/Customer/a')
    await flushPromises()
    await router.push('/app/Customer/b')
    await flushPromises()
    expect(title(w)).toBe('Bravo')
    slow.resolve(rec('Customer', 'a', { customer_name: 'Alpha (arrivé trop tard)' }))
    await flushPromises()
    expect(title(w)).toBe('Bravo')
    expect(api.get).toHaveBeenCalledTimes(2)
  })

  it('une erreur tardive d’un chargement dépassé ne montre pas « introuvable » sur la bonne page', async () => {
    const slow = deferred<DocRecord>()
    const { w, router } = setup({
      get: vi.fn((_d: string, name: string) => (name === 'a' ? slow.promise : Promise.resolve(rec('Customer', 'b', { customer_name: 'Bravo' })))),
    })
    await router.push('/app/Customer/a')
    await flushPromises()
    await router.push('/app/Customer/b')
    await flushPromises()
    slow.reject(new ApiError(404, 'document_not_found', 'introuvable'))
    await flushPromises()
    expect(title(w)).toBe('Bravo')
    expect(w.find('[data-testid="form-error"]').exists()).toBe(false)
  })

  it('une création encore en vol quand on change de page n’y envoie pas l’utilisateur', async () => {
    const created = deferred<DocRecord>()
    const { w, api, router } = setup({ create: vi.fn(() => created.promise) })
    await router.push('/app/Customer/new')
    await flushPromises()
    await nameInput(w).setValue('Alpha')
    await w.find('[data-testid="save"]').trigger('click')
    await flushPromises()
    expect(api.create).toHaveBeenCalledWith('Customer', expect.objectContaining({ customer_name: 'Alpha' }))

    await leaveUnanswered(router, '/app/Invoice/new') // l'utilisateur est déjà parti
    created.resolve(rec('Customer', 'c9', { customer_name: 'Alpha' }))
    await flushPromises()

    expect(router.currentRoute.value.fullPath).toBe('/app/Invoice/new') // jamais /app/Invoice/c9
    expect(title(w)).toBe('Nouveau Facture')
    expect(api.get).not.toHaveBeenCalled()
    // Le bouton de la page où l'on est ne reste pas en « envoi » à cause de l'enregistrement de la page quittée.
    expect(w.find('[data-testid="save"]').classes()).not.toContain('p-button-loading')
    expect(w.find('[data-testid="save"]').attributes('disabled')).toBeUndefined()
  })

  it('une mise à jour en vol ne réécrit pas le document ouvert entre-temps', async () => {
    const saved = deferred<DocRecord>()
    const { w, router } = setup({
      get: vi.fn(async (_d: string, name: string) => rec('Customer', name, { customer_name: name === 'a' ? 'Alpha' : 'Bravo' })),
      update: vi.fn(() => saved.promise),
    })
    await router.push('/app/Customer/a')
    await flushPromises()
    await nameInput(w).setValue('Alpha 2')
    await w.find('[data-testid="save"]').trigger('click')
    await flushPromises()
    await leaveUnanswered(router, '/app/Customer/b')
    saved.resolve(rec('Customer', 'a', { customer_name: 'Alpha 2' }, 2))
    await flushPromises()
    expect(title(w)).toBe('Bravo')
    expect((nameInput(w).element as HTMLInputElement).value).toBe('Bravo')
  })

  it('une erreur d’enregistrement d’une page quittée n’affiche pas ses erreurs sur la suivante', async () => {
    const saved = deferred<DocRecord>()
    const { w, router } = setup({
      get: vi.fn(async (_d: string, name: string) => rec('Customer', name, { customer_name: name })),
      update: vi.fn(() => saved.promise),
    })
    await router.push('/app/Customer/a')
    await flushPromises()
    await nameInput(w).setValue('A2')
    await w.find('[data-testid="save"]').trigger('click')
    await flushPromises()
    await leaveUnanswered(router, '/app/Customer/b')
    saved.reject(new ApiError(422, 'validation_failed', 'x', [{ field: 'customer_name', msg: 'Champ obligatoire', type: 'missing' }]))
    await flushPromises()
    expect(w.find('[data-testid="form-banner"]').exists()).toBe(false)
    expect(w.find('[data-testid="error-customer_name"]').exists()).toBe(false)
  })

  it('un enregistrement refusé liste les erreurs et met le focus sur le premier champ en cause', async () => {
    const { w, router } = setup({}, true)
    await router.push('/app/Customer/new')
    await flushPromises()
    await w.find('[data-testid="save"]').trigger('click') // le nom est obligatoire et vide
    await flushPromises()
    const list = w.find('[data-testid="error-list"]')
    expect(list.exists()).toBe(true)
    expect(list.text()).toContain('Nom')
    expect(document.activeElement).toBe(nameInput(w).element)
    ;(document.activeElement as HTMLElement).blur()
    await w.find('[data-testid="error-link-customer_name"]').trigger('click') // l'erreur de la liste mène au champ
    expect(document.activeElement).toBe(nameInput(w).element)
    w.unmount()
  })

  it('une création normale mène au document créé, sans le relire', async () => {
    const { w, api, router } = setup({ create: vi.fn(async () => rec('Customer', 'c1', { customer_name: 'Alpha' })) })
    await router.push('/app/Customer/new')
    await flushPromises()
    await nameInput(w).setValue('Alpha')
    await w.find('[data-testid="save"]').trigger('click')
    await flushPromises()
    expect(router.currentRoute.value.fullPath).toBe('/app/Customer/c1')
    expect(title(w)).toBe('Alpha')
    expect(api.get).not.toHaveBeenCalled() // le document vient d'être reçu : inutile de le relire
    expect(w.find('[data-testid="status"]').text()).toBe('Enregistré')
  })

  it('une suppression en vol quand on change de page ne ramène pas à la liste', async () => {
    const removed = deferred<void>()
    const { w, api, router } = setup({
      get: vi.fn(async (d: string, name: string) => rec(d, name, { customer: 'c' })),
      remove: vi.fn(() => removed.promise),
    })
    asked.length = 0
    await router.push('/app/Invoice/FA-1')
    await flushPromises()
    await openMore(w)
    menuItem('delete')!.click()
    expect(asked).toHaveLength(1)
    const deleting = asked[0]!.accept!()
    await flushPromises()
    expect(api.remove).toHaveBeenCalledWith('Invoice', 'FA-1')

    await router.push('/app/Invoice/FA-2') // l'utilisateur est déjà sur un autre document
    await flushPromises()
    removed.resolve()
    await deleting
    await flushPromises()
    expect(router.currentRoute.value.fullPath).toBe('/app/Invoice/FA-2') // pas renvoyé à la liste
  })

  it('une suppression qui aboutit sur la page courante ramène à la liste', async () => {
    const { w, router } = setup({
      get: vi.fn(async (d: string, name: string) => rec(d, name, { customer: 'c' })),
      remove: vi.fn(async () => undefined),
    })
    asked.length = 0
    await router.push('/app/Invoice/FA-1')
    await flushPromises()
    await openMore(w)
    menuItem('delete')!.click()
    await asked[0]!.accept!()
    await flushPromises()
    expect(router.currentRoute.value.fullPath).toBe('/app/Invoice')
  })
})


// ── Documents soumettables ─────────────────────────────────────────────────────────────────────────────────
const entry = (docstatus: number, over: Partial<DocRecord> = {}): DocRecord => ({
  ...rec('Stock Entry', 'MS-2026-00001', {
    purpose: 'Réception', posting_date: '2026-06-15', items: [{ item: 'vis', qty: '3.000', target_warehouse: 'paris' }],
  }, 2),
  docstatus,
  ...over,
})
const has = (w: ReturnType<typeof setup>['w'], id: string) => w.find(`[data-testid="${id}"]`).exists()
const openEntry = async (docstatus: number, over: Partial<DocRecord> = {}, api: Record<string, unknown> = {}) => {
  const ctx = setup({ get: vi.fn(async () => entry(docstatus, over)), ...api })
  asked.length = 0
  await ctx.router.push('/app/Stock Entry/MS-2026-00001')
  await flushPromises()
  return ctx
}
const status = (w: ReturnType<typeof setup>['w']) => w.find('[data-testid="status"]').text()

describe('FormView : documents soumettables', () => {
  it('un brouillon propose Enregistrer, Supprimer et Soumettre, rien d’autre', async () => {
    const { w } = await openEntry(0)
    expect(status(w)).toBe('Brouillon')
    expect(['save', 'submit'].map((id) => has(w, id))).toEqual([true, true])
    await openMore(w) // Supprimer vit dans le menu « ⋯ »
    expect(menuItem('delete')).not.toBeNull()
    expect(['cancel-doc', 'amend', 'form-frozen'].map((id) => has(w, id))).toEqual([false, false, false])
  })

  it('soumettre exige d’avoir enregistré : le bouton se désactive dès qu’on modifie', async () => {
    const { w } = await openEntry(0)
    expect(w.find('[data-testid="submit"]').attributes('disabled')).toBeUndefined()
    await w.find('[data-field="remarks"] input').setValue('urgent')
    expect(w.find('[data-testid="submit"]').attributes('disabled')).toBeDefined()
    expect(status(w)).toBe('Non enregistré')
  })

  it('soumettre demande confirmation, envoie la version lue, puis fige le formulaire', async () => {
    const submit = vi.fn(async () => entry(1, { version: 3 }))
    const { w } = await openEntry(0, {}, { submit })
    await w.find('[data-testid="submit"]').trigger('click')
    expect(asked).toHaveLength(1)
    expect(submit).not.toHaveBeenCalled() // rien ne part avant la confirmation
    await asked[0]!.accept!()
    await flushPromises()
    expect(submit).toHaveBeenCalledWith('Stock Entry', 'MS-2026-00001', 2)
    expect(status(w)).toBe('Soumis')
    // Figé : ni saisie, ni enregistrement, ni suppression, ni nouvelle soumission ; on peut annuler.
    expect(['save', 'submit'].map((id) => has(w, id))).toEqual([false, false])
    if (has(w, 'more-actions')) {
      await openMore(w)
      expect(menuItem('delete')).toBeNull() // un document soumis ne se supprime pas
    }
    expect(has(w, 'cancel-doc')).toBe(true)
    expect(has(w, 'form-frozen')).toBe(true)
    expect(w.find('[data-field="purpose"] input').exists()).toBe(false)
    expect(w.find('[data-testid="value-purpose"]').text()).toBe('Réception')
  })

  it('Ctrl+S sur un document figé n’envoie rien', async () => {
    const update = vi.fn()
    const { w } = await openEntry(1, {}, { update })
    window.dispatchEvent(new KeyboardEvent('keydown', { key: 's', ctrlKey: true }))
    await flushPromises()
    expect(update).not.toHaveBeenCalled()
    expect(w.exists()).toBe(true)
  })

  it('un refus du métier (stock insuffisant) reste sur le brouillon et désigne la ligne en cause', async () => {
    const submit = vi.fn(async () => {
      throw new ApiError(422, 'hook_rejected', 'Stock insuffisant pour « Vis » dans « Paris » : 2.000 disponible, 3.000 demandé', [
        { field: 'items.0.qty', msg: 'Stock disponible : 2.000', type: 'insufficient_stock' },
      ])
    })
    const { w } = await openEntry(0, {}, { submit })
    await w.find('[data-testid="submit"]').trigger('click')
    await asked[0]!.accept!()
    await flushPromises()
    expect(w.find('[data-testid="form-banner"]').text()).toContain('Stock insuffisant')
    expect(w.find('[data-testid="error-items.0.qty"]').text()).toBe('Stock disponible : 2.000')
    expect(status(w)).toBe('Brouillon') // rien n'a été soumis
    expect(has(w, 'submit')).toBe(true) // on peut corriger puis réessayer
  })

  it('un document devenu soumis ailleurs propose de recharger plutôt que d’échouer en silence', async () => {
    const submit = vi.fn(async () => {
      throw new ApiError(409, 'invalid_docstatus', 'déjà soumis')
    })
    const { w } = await openEntry(0, {}, { submit })
    await w.find('[data-testid="submit"]').trigger('click')
    await asked[0]!.accept!()
    await flushPromises()
    expect(asked).toHaveLength(2) // la confirmation, puis la proposition de recharger
    expect(asked[1]).toMatchObject({ header: 'Le document a changé d’état' })
  })

  it('annuler un document soumis demande confirmation et le montre annulé, avec Amender', async () => {
    const cancel = vi.fn(async () => entry(2, { version: 4 }))
    const { w } = await openEntry(1, { version: 3 }, { cancel })
    await w.find('[data-testid="cancel-doc"]').trigger('click')
    expect(asked[0]).toMatchObject({ header: 'Annuler le document' })
    await asked[0]!.accept!()
    await flushPromises()
    expect(cancel).toHaveBeenCalledWith('Stock Entry', 'MS-2026-00001', 3)
    expect(status(w)).toBe('Annulé')
    expect(['cancel-doc', 'save', 'submit'].map((id) => has(w, id))).toEqual([false, false, false])
    expect(has(w, 'amend')).toBe(true)
  })

  it('amender mène à la copie en brouillon', async () => {
    const amend = vi.fn(async () => entry(0, { name: 'MS-2026-00001-1', amended_from: 'MS-2026-00001', version: 1 }))
    const get = vi.fn(async (_d: string, name: string) => (name === 'MS-2026-00001' ? entry(2) : entry(0, { name, amended_from: 'MS-2026-00001', version: 1 })))
    const { w, router } = await openEntry(2, {}, { amend, get })
    await w.find('[data-testid="amend"]').trigger('click')
    await flushPromises()
    expect(amend).toHaveBeenCalledWith('Stock Entry', 'MS-2026-00001')
    expect(router.currentRoute.value.fullPath).toBe('/app/Stock%20Entry/MS-2026-00001-1')
    expect(status(w)).toBe('Brouillon')
    expect(w.find('[data-testid="amended-from"]').text()).toBe('MS-2026-00001') // la filiation est visible, et cliquable
  })

  it('un document figé montre le titre de l’article, pas son identifiant', async () => {
    const itemMeta = { ...CUSTOMER, name: 'Item', title_field: 'customer_name' }
    const list = vi.fn(async () => ({ items: [rec('Item', 'vis', { customer_name: 'Vis à bois' })], total: 1, limit: 1, offset: 0 }))
    const { w } = await openEntry(1, {}, { list, meta: vi.fn(async (d: string) => (d === 'Item' ? itemMeta : STOCK_ENTRY)) })
    const row = w.find('[data-row="0"] [data-col="item"]')
    await vi.waitFor(() => expect(row.text()).toBe('Vis à bois')) // le titre arrive après le chargement du document
    expect(list).toHaveBeenCalledWith('Item', expect.objectContaining({ filters: { name: ['in', ['vis']] } }))
  })

  it('sans le droit de soumettre, pas de bouton', async () => {
    const restricted = { ...STOCK_ENTRY, rights: { ...STOCK_ENTRY.rights, submit: 'none' as const } }
    const ctx = setup({ get: vi.fn(async () => entry(0)), meta: vi.fn(async () => restricted) })
    await ctx.router.push('/app/Stock Entry/MS-2026-00001')
    await flushPromises()
    expect(has(ctx.w, 'submit')).toBe(false)
    expect(has(ctx.w, 'save')).toBe(true)
  })

  it('un DocType ordinaire n’affiche jamais d’état ni de transition', async () => {
    const { w, router } = setup({ get: vi.fn(async () => rec('Customer', 'c1', { customer_name: 'Alpha' })) })
    await router.push('/app/Customer/c1')
    await flushPromises()
    expect(status(w)).toBe('Enregistré')
    expect(['submit', 'cancel-doc', 'amend', 'form-frozen'].map((id) => has(w, id))).toEqual([false, false, false, false])
  })
})


describe('FormView : saisie', () => {
  beforeEach(() => localStorage.clear())

  it('un nouveau mouvement porte la date du jour de l’organisation', async () => {
    const { w, router } = setup()
    await router.push('/app/Move/new')
    await flushPromises()
    expect((w.find('[data-field="posting_date"] input').element as HTMLInputElement).value).toBe(formatDate(todayIn('Europe/Paris')))
  })

  it('les colonnes de la grille suivent la nature choisie', async () => {
    const { w, router } = setup()
    await router.push('/app/Move/new')
    await flushPromises()
    const heads = () => w.findAll('.form-table th').map((h) => h.text())
    expect(heads()).toEqual(['N°', 'Article*', 'Quantité*', 'Entrepôt source', 'Entrepôt cible', '']) // nature pas encore choisie : tout est là, rien d'obligatoire
    w.findComponent(Select).vm.$emit('update:modelValue', 'Sortie') // le choix dans la liste déroulante (la première liste du formulaire : la nature)
    await flushPromises()
    expect(heads()).toEqual(['N°', 'Article*', 'Quantité*', 'Entrepôt source*', ''])
  })

  it('un document ouvert est mémorisé pour l’accueil, avec son titre', async () => {
    const { router } = setup({ get: vi.fn(async () => rec('Customer', 'c1', { customer_name: 'ACME SAS' })) })
    await router.push('/app/Customer/c1')
    await flushPromises()
    const stored = JSON.parse(localStorage.getItem(recentsKey(null, '')) ?? '[]')
    expect(stored).toMatchObject([{ doctype: 'Customer', name: 'c1', title: 'ACME SAS' }])
  })

  it('un nouveau document n’est pas mémorisé : il n’existe pas encore', async () => {
    const { router } = setup()
    await router.push('/app/Customer/new')
    await flushPromises()
    expect(localStorage.getItem(recentsKey(null, ''))).toBeNull()
  })
})

// ── Workflow : les boutons viennent du SERVEUR, pas d'une déduction du Desk ────────────────────────────────────────
const FLOW: DocTypeMeta = {
  ...CUSTOMER,
  name: 'Leave Request',
  label: 'Demande de congé',
  submittable: true,
  workflow: {
    states: [{ name: 'Brouillon' }, { name: 'À approuver' }, { name: 'Approuvée', docstatus: 'submitted' }],
    transitions: [
      { action: 'Soumettre', from: 'Brouillon', to: 'À approuver' },
      { action: 'Approuver', from: 'À approuver', to: 'Approuvée', not_owner: true },
    ],
  },
}

function flowSetup(transitions: { action: string; to: string; docstatus: number }[], state = 'Brouillon') {
  const doc = rec('Leave Request', 'CG-1', { customer_name: 'Congés d’août' })
  // Les mocks sont tenus ici : `setup` ne les expose pas dans son type (il infère celui de son littéral).
  const play = vi.fn(async (_d: string, _n: string, action: string) => ({
    ...doc, version: 2, workflow_state: transitions.find((t) => t.action === action)?.to ?? state,
    docstatus: transitions.find((t) => t.action === action)?.docstatus ?? 0,
  }))
  const ctx = setup({
    meta: vi.fn(async () => FLOW),
    get: vi.fn(async () => ({ ...doc, workflow_state: state })),
    transitions: vi.fn(async () => ({ state, docstatus: 0, version: 1, transitions })),
    transition: play,
  })
  return { ...ctx, play }
}

describe('FormView : workflow', () => {
  beforeEach(() => { asked.length = 0 })

  it('affiche un bouton par transition ouverte, et JAMAIS « Soumettre »', async () => {
    const { w, router } = flowSetup([{ action: 'Soumettre', to: 'À approuver', docstatus: 0 }])
    await router.push('/app/Leave Request/CG-1')
    await flushPromises()
    expect(w.find('[data-testid="flow-Soumettre"]').exists()).toBe(true)
    // `/submit` est refusé par le serveur sur un type à workflow : offrir le bouton serait un piège.
    expect(w.find('[data-testid="submit"]').exists()).toBe(false)
  })

  it('n’offre que ce que le serveur autorise : l’auteur ne voit pas « Approuver »', async () => {
    const { w, router } = flowSetup([], 'À approuver') // le serveur a écarté la transition (not_owner)
    await router.push('/app/Leave Request/CG-1')
    await flushPromises()
    expect(w.find('[data-testid="flow-Approuver"]').exists()).toBe(false)
    expect(w.find('[data-testid="status"]').text()).toBe('À approuver')
  })

  it('la pastille montre l’état métier, pas « Brouillon »', async () => {
    const { w, router } = flowSetup([], 'À approuver')
    await router.push('/app/Leave Request/CG-1')
    await flushPromises()
    const pill = w.find('[data-testid="status"]')
    expect(pill.text()).toBe('À approuver')
    expect(pill.attributes('data-state')).toBe('À approuver')
  })

  it('jouer une transition : confirmation, appel du serveur, état relu', async () => {
    const { w, play, router } = flowSetup([{ action: 'Soumettre', to: 'À approuver', docstatus: 0 }])
    await router.push('/app/Leave Request/CG-1')
    await flushPromises()
    await w.find('[data-testid="flow-Soumettre"]').trigger('click')
    expect(asked).toHaveLength(1) // on confirme toujours : une transition n'est pas annulable
    await asked[0]!.accept!()
    await flushPromises()
    expect(play).toHaveBeenCalledWith('Leave Request', 'CG-1', 'Soumettre', 1)
    expect(w.find('[data-testid="status"]').text()).toBe('À approuver')
  })

  it('une transition réussie se dit avec le libellé traduit du bouton, pas avec le code de l’action', async () => {
    const translated = { ...FLOW, action_labels: { Soumettre: 'Envoyer pour accord' } }
    const { w, router } = setup({
      meta: vi.fn(async () => translated),
      get: vi.fn(async () => ({ ...rec('Leave Request', 'CG-1', {}), workflow_state: 'Brouillon' })),
      transitions: vi.fn(async () => ({ state: 'Brouillon', docstatus: 0, version: 1, transitions: [{ action: 'Soumettre', to: 'À approuver', docstatus: 0 }] })),
      transition: vi.fn(async () => ({ ...rec('Leave Request', 'CG-1', {}, 2), workflow_state: 'À approuver' })),
    })
    await router.push('/app/Leave Request/CG-1')
    await flushPromises()
    expect(w.find('[data-testid="flow-Soumettre"]').text()).toBe('Envoyer pour accord')
    await w.find('[data-testid="flow-Soumettre"]').trigger('click')
    await asked[0]!.accept!()
    await flushPromises()
    expect(toasts.summaries()).toEqual(['Envoyer pour accord'])
  })

  /** Une transition partie de CG-1 et encore sans réponse, alors que l'utilisateur est déjà sur CG-2. */
  async function leftDuringTransition() {
    const played = deferred<DocRecord>()
    const ctx = setup({
      meta: vi.fn(async () => FLOW),
      get: vi.fn(async (_d: string, name: string) => ({ ...rec('Leave Request', name, { customer_name: name === 'CG-1' ? 'Alpha' : 'Bravo' }), workflow_state: 'Brouillon' })),
      transitions: vi.fn(async () => ({ state: 'Brouillon', docstatus: 0, version: 1, transitions: [{ action: 'Soumettre', to: 'À approuver', docstatus: 0 }] })),
      transition: vi.fn(() => played.promise),
    })
    await ctx.router.push('/app/Leave Request/CG-1')
    await flushPromises()
    await ctx.w.find('[data-testid="flow-Soumettre"]').trigger('click')
    await asked[0]!.accept!()
    await ctx.router.push('/app/Leave Request/CG-2')
    await flushPromises()
    return { ...ctx, played }
  }

  it('une transition en vol ne remplace pas le document ouvert entre-temps ; sa réussite est quand même dite', async () => {
    const { w, played } = await leftDuringTransition()
    await nameInput(w).setValue('Bravo, en cours de saisie')
    played.resolve({ ...rec('Leave Request', 'CG-1', { customer_name: 'Alpha' }, 2), workflow_state: 'À approuver' })
    await flushPromises()
    expect(title(w)).toBe('Bravo')
    expect((nameInput(w).element as HTMLInputElement).value).toBe('Bravo, en cours de saisie')
    expect(w.find('[data-testid="status"]').attributes('data-state')).not.toBe('À approuver')
    expect(toasts.summaries()).toEqual(['Soumettre'])
  })

  it('le refus tardif d’une transition ne s’affiche pas en tête du document ouvert entre-temps', async () => {
    const { w, played } = await leftDuringTransition()
    played.reject(new ApiError(422, 'transition_condition', 'Le solde de congés est épuisé'))
    await flushPromises()
    expect(w.find('[data-testid="form-banner"]').exists()).toBe(false)
    expect(toasts.summaries()).toEqual(['Le solde de congés est épuisé'])
  })
})

// ── « Encore la même visite ? » ─────────────────────────────────────────────────────────────────────────────
type Ctx = ReturnType<typeof setup>
/** Un geste envoyé depuis la fiche `a`, dont le serveur n'a pas encore répondu. */
interface Gesture { doctype: string; docstatus?: number; api: string; start: (w: Ctx['w']) => Promise<void> }
const GESTURES: Record<string, Gesture> = {
  enregistrer: {
    doctype: 'Customer', api: 'update',
    start: async (w) => {
      await nameInput(w).setValue('Retouché')
      await w.find('[data-testid="save"]').trigger('click')
    },
  },
  soumettre: { doctype: 'Move', api: 'submit', start: (w) => confirmed(w, 'submit') },
  annuler: { doctype: 'Move', docstatus: 1, api: 'cancel', start: (w) => confirmed(w, 'cancel-doc') },
  'jouer une transition': { doctype: 'Leave Request', api: 'transition', start: (w) => confirmed(w, 'flow-Soumettre') },
}
async function confirmed(w: Ctx['w'], button: string): Promise<void> {
  await w.find(`[data-testid="${button}"]`).trigger('click')
  asked.at(-1)!.accept!()
}
const SUBMITTABLE: DocTypeMeta = { ...CUSTOMER, name: 'Move', submittable: true, rights: { ...CUSTOMER.rights, delete: 'all', submit: 'all', cancel: 'all' } }

describe('FormView : une réponse ne vaut que pour la visite qui l’a demandée', () => {
  beforeEach(() => { asked.length = 0 })

  async function sent(name: string) {
    const g = GESTURES[name]!
    const replies: ReturnType<typeof deferred<DocRecord>>[] = []
    const of = (n: string, data: Record<string, unknown>, version = 1): DocRecord => ({ ...rec(g.doctype, n, data, version), docstatus: g.docstatus ?? 0, workflow_state: 'Brouillon' })
    const call = vi.fn(() => {
      const d = deferred<DocRecord>()
      replies.push(d)
      return d.promise
    })
    const ctx = setup({
      meta: vi.fn(async (d: string) => (d === 'Move' ? SUBMITTABLE : d === 'Leave Request' ? FLOW : CUSTOMER)),
      get: vi.fn(async (_d: string, n: string) => of(n, { customer_name: n === 'a' ? 'Alpha' : 'Bravo' })),
      transitions: vi.fn(async () => ({ state: 'Brouillon', docstatus: 0, version: 1, transitions: [{ action: 'Soumettre', to: 'À approuver', docstatus: 0 }] })),
      [g.api]: call,
    })
    let typing = false // une SAISIE en vol retient la navigation (`leaveUnanswered`) ; soumettre, annuler ou jouer une transition n'ont rien tapé
    const go = async (path: string) => {
      if (typing) {
        typing = false
        return leaveUnanswered(ctx.router, path)
      }
      await ctx.router.push(path)
      await flushPromises()
    }
    await go(`/app/${g.doctype}/a`)
    await g.start(ctx.w)
    await flushPromises()
    expect(call).toHaveBeenCalledTimes(1)
    typing = name === 'enregistrer'
    return { ...ctx, g, call, replies, of, go }
  }
  const refusal = () => new ApiError(422, 'hook_rejected', 'Stock insuffisant')
  const busy = (w: Ctx['w']) => w.findAll('.p-button-loading').length > 0

  it.each(Object.keys(GESTURES))('%s, puis partir par la liste : le refus tardif est dit, il ne se perd pas dans la page quittée', async (name) => {
    const { replies, go, g } = await sent(name)
    await go(`/app/${g.doctype}`)
    replies[0]!.reject(refusal())
    await flushPromises()
    expect(toasts.summaries()).toEqual(['Stock insuffisant'])
  })

  it.each(Object.keys(GESTURES))('%s, aller ailleurs et REVENIR : c’est une autre visite, ni le refus ni la réponse ne touchent ce qu’on y tape', async (name) => {
    for (const late of ['refus', 'réponse'] as const) {
      const { w, replies, go, g, of } = await sent(name)
      await go(`/app/${g.doctype}/b`)
      await go(`/app/${g.doctype}/a`)
      if (g.docstatus !== 1) await nameInput(w).setValue('Tapé depuis')
      if (late === 'refus') replies[0]!.reject(refusal())
      else replies[0]!.resolve({ ...of('a', { customer_name: 'Vieille réponse' }, 2) })
      await flushPromises()
      expect(w.find('[data-testid="form-banner"]').exists()).toBe(false)
      if (g.docstatus !== 1) expect((nameInput(w).element as HTMLInputElement).value).toBe('Tapé depuis')
      else expect(title(w)).toBe('Alpha')
      w.unmount()
    }
  })

  it.each(Object.keys(GESTURES))('%s sur deux documents de suite : la réponse du premier ne libère pas les boutons du second', async (name) => {
    const { w, call, replies, go, g, of } = await sent(name)
    await go(`/app/${g.doctype}/b`)
    expect(busy(w)).toBe(false) // l'envoi du premier ne bloque pas le second…
    await g.start(w)
    await flushPromises()
    expect(call).toHaveBeenCalledTimes(2)
    expect(busy(w)).toBe(true)
    replies[0]!.resolve(of('a', { customer_name: 'Alpha' }, 2))
    await flushPromises()
    expect(busy(w)).toBe(true) // … et sa réponse non plus ne le regarde pas
    replies[1]!.resolve(of('b', { customer_name: 'Bravo' }, 2))
    await flushPromises()
    expect(busy(w)).toBe(false)
  })

  it('revenir sur un document quitté pendant son enregistrement le relit : on n’y retape pas sur une version dépassée', async () => {
    const { w, api, replies, go, of } = await sent('enregistrer')
    api.get.mockImplementationOnce(() => new Promise(() => {})) // « b » n'a pas le temps d'arriver : la fiche montre encore « a »
    await go('/app/Customer/b')
    await go('/app/Customer/a')
    replies[0]!.resolve(of('a', { customer_name: 'Retouché' }, 2))
    await flushPromises()
    expect(api.get.mock.calls.at(-1)).toEqual(['Customer', 'a'])
    expect((nameInput(w).element as HTMLInputElement).value).toBe('Alpha') // ce que le serveur vient de rendre
    expect(w.find('[data-testid="status"]').text()).not.toBe('Non enregistré')
  })

  it('une création, un amendement ou une suppression partis de la page quittée n’y ramènent pas', async () => {
    for (const [path, gesture, method] of [
      ['/app/Customer/new', async (w: Ctx['w']) => { await nameInput(w).setValue('Alpha'); await w.find('[data-testid="save"]').trigger('click') }, 'create'],
      ['/app/Move/a', (w: Ctx['w']) => w.find('[data-testid="amend"]').trigger('click'), 'amend'],
      ['/app/Move/a', async (w: Ctx['w']) => { await openMore(w); menuItem('delete')!.click(); asked.at(-1)!.accept!() }, 'remove'],
    ] as [string, (w: Ctx['w']) => Promise<void>, string][]) {
      const reply = deferred<DocRecord>()
      const call = vi.fn(() => reply.promise)
      const { w, router } = setup({
        meta: vi.fn(async (d: string) => (d === 'Move' ? SUBMITTABLE : CUSTOMER)),
        get: vi.fn(async (d: string, n: string) => ({ ...rec(d, n, { customer_name: 'Alpha' }), docstatus: method === 'amend' ? 2 : 0 })),
        [method]: call,
      })
      await router.push(path)
      await flushPromises()
      await gesture(w)
      await flushPromises()
      expect(call).toHaveBeenCalledTimes(1)
      if (method === 'create') await leaveUnanswered(router, '/app/Autre') // une liste : la fiche est démontée
      else await router.push('/app/Autre')
      await flushPromises()
      reply.resolve(rec('Move', 'a-1', { customer_name: 'Alpha' }))
      await flushPromises()
      expect(router.currentRoute.value.fullPath).toBe('/app/Autre')
      w.unmount()
    }
  })

  it('créer puis enregistrer encore, sans rien rouvrir : le nouveau nom ne coupe pas la visite', async () => {
    const { w, api, router } = setup({
      create: vi.fn(async () => rec('Customer', 'c1', { customer_name: 'Alpha' })),
      update: vi.fn(async (_d: string, _n: string, version: number, data: Record<string, unknown>) => rec('Customer', 'c1', data, version + 1)),
    })
    await router.push('/app/Customer/new?copy=c0')
    api.get.mockResolvedValue(rec('Customer', 'c0', { customer_name: 'Modèle' }))
    await flushPromises()
    await nameInput(w).setValue('Alpha')
    await w.find('[data-testid="save"]').trigger('click')
    await flushPromises()
    expect(router.currentRoute.value.fullPath).toBe('/app/Customer/c1')
    expect(busy(w)).toBe(false)
    api.get.mockClear()
    await nameInput(w).setValue('Alpha 2')
    await w.find('[data-testid="save"]').trigger('click')
    await flushPromises()
    expect(api.update).toHaveBeenCalledWith('Customer', 'c1', 1, expect.objectContaining({ customer_name: 'Alpha 2' }))
    expect(title(w)).toBe('Alpha 2')
    expect(busy(w)).toBe(false)
    expect(api.get).not.toHaveBeenCalled()
  })

  it('une autre `?…` sur le document ouvert n’efface pas la saisie', async () => {
    const { w, router } = setup({ get: vi.fn(async (_d: string, n: string) => rec('Customer', n, { customer_name: 'Alpha' })) })
    await router.push('/app/Customer/a')
    await flushPromises()
    await nameInput(w).setValue('En cours')
    await router.push('/app/Customer/a?onglet=2')
    await flushPromises()
    expect((nameInput(w).element as HTMLInputElement).value).toBe('En cours')
  })
})

describe('FormView : une confirmation vise le document sur lequel elle a été demandée', () => {
  beforeEach(() => { asked.length = 0 })

  // Dans l'application, changer de page referme la question (`questions.spec.ts`) ; ici on répond quand même, trop tard : jamais sur l'autre document.
  it.each([
    ['supprimer', 'remove', 0, async (w: Ctx['w']) => { await openMore(w); menuItem('delete')!.click() }, ['Move', 'a']],
    ['soumettre', 'submit', 0, (w: Ctx['w']) => w.find('[data-testid="submit"]').trigger('click'), ['Move', 'a', 1]],
    ['annuler', 'cancel', 1, (w: Ctx['w']) => w.find('[data-testid="cancel-doc"]').trigger('click'), ['Move', 'a', 1]],
    ['une transition', 'transition', 0, (w: Ctx['w']) => w.find('[data-testid="flow-Soumettre"]').trigger('click'), ['Leave Request', 'a', 'Soumettre', 1]],
  ] as [string, string, number, (w: Ctx['w']) => Promise<void>, unknown[]][])('%s', async (_what, method, docstatus, ask, args) => {
    const doctype = args[0] as string
    const call = vi.fn(async () => ({ ...rec(doctype, 'a', { customer_name: 'Alpha' }, 2), workflow_state: 'À approuver' }))
    const { w, router } = setup({
      meta: vi.fn(async (d: string) => (d === 'Move' ? SUBMITTABLE : FLOW)),
      get: vi.fn(async (_d: string, n: string) => ({ ...rec(doctype, n, { customer_name: n === 'a' ? 'Alpha' : 'Bravo' }, n === 'a' ? 1 : 7), docstatus, workflow_state: 'Brouillon' })),
      transitions: vi.fn(async () => ({ state: 'Brouillon', docstatus: 0, version: 1, transitions: [{ action: 'Soumettre', to: 'À approuver', docstatus: 0 }] })),
      [method]: call,
    })
    await router.push(`/app/${doctype}/a`)
    await flushPromises()
    await ask(w)
    await flushPromises()
    expect(asked).toHaveLength(1)
    await router.push(`/app/${doctype}/b`)
    await flushPromises()
    await asked[0]!.accept!()
    await flushPromises()
    expect(call.mock.calls).toEqual([args])
    expect(router.currentRoute.value.params.name).toBe('b')
    expect(title(w)).toBe('Bravo')
  })

  it('recharger après un conflit ne recharge pas un autre document', async () => {
    const { w, api, router } = setup({
      get: vi.fn(async (_d: string, n: string) => rec('Customer', n, { customer_name: n })),
      update: vi.fn(async () => { throw new ApiError(409, 'version_conflict', 'conflit') }),
    })
    await router.push('/app/Customer/a')
    await flushPromises()
    await nameInput(w).setValue('A2')
    await w.find('[data-testid="save"]').trigger('click')
    await flushPromises()
    expect(asked).toHaveLength(1)
    void router.push('/app/Customer/b')
    await flushPromises()
    await asked[1]!.accept!() // « quitter quand même »
    await flushPromises()
    await nameInput(w).setValue('en cours')
    api.get.mockClear()
    await asked[0]!.accept!()
    await flushPromises()
    expect(api.get).not.toHaveBeenCalled()
    expect((nameInput(w).element as HTMLInputElement).value).toBe('en cours')
  })
})

describe('FormView : « Créer depuis » (?from=)', () => {
  const draftFrom = () => vi.fn(async (_d: string, _source: string, name: string) => ({ doctype: 'Customer', values: { customer_name: `Tiré de ${name}` } }))

  it('le bandeau « prérempli depuis » s’en va une fois le document enregistré, et ne suit pas sur les suivants', async () => {
    const { w, router } = setup({
      mapped: draftFrom(),
      create: vi.fn(async () => rec('Customer', 'c9', { customer_name: 'Tiré de FA-1' })),
      get: vi.fn(async (_d: string, name: string) => rec('Customer', name, { customer_name: 'Bravo' })),
    })
    await router.push('/app/Customer/new?from=Invoice/FA-1')
    await flushPromises()
    expect(w.find('[data-testid="form-mapped"]').text()).toContain('FA-1')
    await w.find('[data-testid="save"]').trigger('click')
    await flushPromises()
    expect(router.currentRoute.value.params.name).toBe('c9')
    expect(w.find('[data-testid="form-mapped"]').exists()).toBe(false)
    await router.push('/app/Customer/b')
    await flushPromises()
    expect(title(w)).toBe('Bravo')
    expect(w.find('[data-testid="form-mapped"]').exists()).toBe(false)
  })

  it('une autre source dans l’adresse recharge le formulaire neuf ; sans source, il est vierge', async () => {
    const { w, router } = setup({ mapped: draftFrom() })
    const value = () => (nameInput(w).element as HTMLInputElement).value
    await router.push('/app/Customer/new?from=Invoice/FA-1')
    await flushPromises()
    expect(value()).toBe('Tiré de FA-1')
    const leave = async (path: string) => { asked.length = 0; void router.push(path); await flushPromises(); await asked[0]!.accept!(); await flushPromises() }
    await leave('/app/Customer/new?from=Invoice/FA-2') // un brouillon prérempli n'est enregistré nulle part : on demande
    expect(value()).toBe('Tiré de FA-2')
    expect(w.find('[data-testid="form-mapped"]').text()).toContain('FA-2')
    await leave('/app/Customer/new')
    expect(value()).toBe('')
    expect(w.find('[data-testid="form-mapped"]').exists()).toBe(false)
  })
})

describe('imprimer depuis la fiche', () => {
  const templates = { doctype: 'Invoice', default: 'standard', pdf: true, templates: [{ name: 'standard', label: 'Facture', source: 'plugin' as const }] }
  const printed = { doctype: 'Invoice', name: 'FA-1', template: 'standard', html: '<html><body>FA-1</body></html>', background: false }

  it('propose « Imprimer » dans le menu « ⋯ » et ouvre l’aperçu', async () => {
    const printTemplates = vi.fn(async () => templates)
    const print = vi.fn(async () => printed)
    const meta = { ...INVOICE, rights: { ...INVOICE.rights, print: 'all' as const } }
    const { w, router } = setup({ meta: vi.fn(async (d: string) => (d === 'Invoice' ? meta : CUSTOMER)), get: vi.fn(async (d: string, name: string) => rec(d, name, { customer: 'c' })), printTemplates, print })
    await router.push('/app/Invoice/FA-1')
    await flushPromises()
    await openMore(w)
    expect(menuItem('print')).not.toBeNull()
    menuItem('print')!.click()
    await flushPromises()
    await flushPromises()
    expect(printTemplates).toHaveBeenCalledWith('Invoice')
    expect(print).toHaveBeenCalledWith('Invoice', 'FA-1', { template: 'standard', letterhead: undefined })
  })

  it('ne propose rien sur un document NEUF : il n’y a rien à imprimer', async () => {
    const { w, router } = setup()
    await router.push('/app/Invoice/new')
    await flushPromises()
    if (w.find('[data-testid="more-actions"]').exists()) {
      await openMore(w)
      expect(menuItem('print')).toBeNull()
    }
  })
})

describe('FormView : sections repliables', () => {
  const section = (w: ReturnType<typeof setup>['w'], name: string) => w.find(`section[data-section="${name}"]`)

  it('un clic sur l’en-tête replie puis déplie la section, sans la démonter', async () => {
    const { w, router } = setup({ get: vi.fn(async (d: string, name: string) => rec(d, name, { customer_name: 'Alpha' })) })
    await router.push('/app/Customer/c1')
    await flushPromises()
    const header = section(w, 'Crédit').find('header')
    const body = section(w, 'Crédit').find('.form-columns')
    expect(header.attributes('aria-expanded')).toBe('true')
    const shown = () => (body.element as HTMLElement).style.display !== 'none'
    expect(shown()).toBe(true)
    await header.trigger('click')
    await flushPromises()
    expect(header.attributes('aria-expanded')).toBe('false')
    expect(shown()).toBe(false)
    expect(body.find('[data-field="credit_limit"]').exists()).toBe(true) // v-show : montée, juste masquée
    await header.trigger('click')
    await flushPromises()
    expect(shown()).toBe(true)
  })

  it('une section livrée `collapsed` arrive repliée, et Entrée la déplie', async () => {
    const meta: DocTypeMeta = {
      ...CUSTOMER,
      layout: CUSTOMER.layout.map((s) => ({ ...s, collapsed: s.collapsible ? true : s.collapsed })),
    }
    const { w, router } = setup({
      meta: vi.fn(async (d: string) => (d === 'Customer' ? meta : CUSTOMER)),
      get: vi.fn(async (d: string, name: string) => rec(d, name, { customer_name: 'Alpha' })),
    })
    await router.push('/app/Customer/c1')
    await flushPromises()
    const header = section(w, 'Crédit').find('header')
    const body = section(w, 'Crédit').find('.form-columns')
    const shown = () => (body.element as HTMLElement).style.display !== 'none'
    expect(header.attributes('aria-expanded')).toBe('false')
    expect(shown()).toBe(false)
    await header.trigger('keydown', { key: 'Enter' })
    await flushPromises()
    expect(shown()).toBe(true)
  })
})

describe('FormView : l’habillage appliqué par /meta se rend', () => {
  it('un champ ajouté et la section de l’habillage apparaissent à leur place', async () => {
    const meta: DocTypeMeta = {
      ...CUSTOMER,
      fields: [
        ...CUSTOMER.fields,
        { fieldname: 'custom_note', label: 'Note habillée', fieldtype: 'Text', required: false, hidden: false, in_list_view: false },
      ],
      layout: [{ section: 'Habillé', collapsible: false, collapsed: false, columns: [['custom_note', 'customer_name']] }],
    }
    const { w, router } = setup({
      meta: vi.fn(async (d: string) => (d === 'Customer' ? meta : CUSTOMER)),
      get: vi.fn(async (d: string, name: string) => rec(d, name, { customer_name: 'Alpha', custom_note: 'bonjour' })),
    })
    await router.push('/app/Customer/c1')
    await flushPromises()
    const sec = w.find('section[data-section="Habillé"]')
    expect(sec.exists()).toBe(true)
    expect(sec.find('[data-field="custom_note"]').exists()).toBe(true)
    expect(sec.find('[data-field="customer_name"]').exists()).toBe(true)
    // le reste du formulaire (les sections du YAML) n’est pas là : l’habillage REMPLACE la disposition
    expect(w.find('section[data-section="Crédit"]').exists()).toBe(false)
  })
})
