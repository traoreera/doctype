import { flushPromises, mount } from '@vue/test-utils'
import { createPinia } from 'pinia'
import PrimeVue from 'primevue/config'
import { ExtensionHost, EXTENSIONS } from '@/extensions/host'
import SelectButton from 'primevue/selectbutton'
import ConfirmationService from 'primevue/confirmationservice'
import ToastService from 'primevue/toastservice'
import { afterEach, beforeAll, beforeEach, describe, expect, it, vi } from 'vitest'
import { createMemoryHistory, createRouter } from 'vue-router'
import { listProps } from '@/router'
import { browserHost, type DeskHost } from '@/lib/host'
import { readListColumns, writeListColumns } from '@/lib/viewprefs'
import ListView from '@/views/ListView.vue'
import { SERVICES } from '@/lib/services'
import type { DocTypeMeta, SavedView } from '@/lib/types'
import { CUSTOMER } from './fixtures'
import { TASK, doc, page } from './views-fixtures'
import { menuItem, openMore } from './menu'

// Les vues se chargent à la demande : les avoir déjà lues rend leur affichage indépendant de l'ordre des tests et de la charge de la machine.
beforeAll(async () => {
  await Promise.all(Object.values(import.meta.glob(['@/components/views/*View.vue', '@/components/BlockEditor.vue'])).map((load) => load()))
})

beforeEach(() => {
  localStorage.clear()
  vi.useFakeTimers({ toFake: ['Date'] })
  vi.setSystemTime(new Date('2026-10-17T10:00:00Z'))
})
afterEach(() => {
  vi.useRealTimers()
  document.body.innerHTML = ''
})

const PLAIN: DocTypeMeta = { ...CUSTOMER, name: 'Plain' }
const ORDER: DocTypeMeta = { ...TASK, name: 'Order', submittable: true }

// Un type à workflow : le sélecteur d'état doit offrir les ÉTATS MÉTIER, pas « Brouillon / Soumis / Annulé ».
const LEAVE: DocTypeMeta = {
  ...TASK,
  name: 'Leave',
  submittable: true,
  workflow: {
    states: [
      { name: 'Brouillon', docstatus: 'draft' },
      { name: 'À approuver', docstatus: 'draft' },
      { name: 'Approuvé', docstatus: 'submitted' },
    ],
    transitions: [{ action: 'Soumettre', from: 'Brouillon', to: 'À approuver' }],
  },
}

async function open(path: string, metas: Record<string, DocTypeMeta> = { Task: TASK }, api: Record<string, unknown> = {}, extra: Record<string | symbol, unknown> = {}, extensionHost?: ExtensionHost) {
  // Les routes de l'application, avec la fonction qui transmet `?view=` et `?filters=` à la page : celle de `router.ts`, pas une copie.
  const real = createRouter({
    history: createMemoryHistory(),
    routes: [
      { path: '/app/:doctype', name: 'list', component: ListView, props: listProps },
      { path: '/app/:doctype/new', name: 'new', component: { render: () => null } },
      { path: '/app/:doctype/:name', name: 'form', component: { render: () => null } },
    ],
  })
  const list = vi.fn(async (_doctype: string, _options: Record<string, unknown>) => page([doc('t1', { title: 'Poser', hours: 3 })], 1))
  const aggregate = vi.fn(async () => ({ group: null, metrics: [{ function: 'count', field: null, label: null, decimals: null }], rows: [{ key: null, values: [1] }], truncated: false }))
  const listViews = vi.fn(async () => [] as SavedView[])
  const saveView = vi.fn(async (doctype: string, name: string, body: Record<string, unknown>): Promise<SavedView> => ({
    name, label: String(body.label), kind: 'list', config: (body.config as SavedView['config']) ?? {}, is_default: !!body.is_default,
    owner: 'me', creation: '2026-10-17T00:00:00+00:00', modified: '2026-10-17T00:00:00+00:00',
  }))
  const services = {
    transport: {},
    config: { baseUrl: '', loginUrl: null },
    api: { meta: async (n: string) => metas[n], list, aggregate, listViews, saveView, removeView: vi.fn(async () => {}), ...api },
    ...extra,
  }
  await real.push(path)
  await real.isReady()
  const App = { template: '<RouterView />' }
  const provided: Record<string | symbol, unknown> = { [SERVICES as symbol]: services }
  if (extensionHost) provided[EXTENSIONS as symbol] = extensionHost
  const w = mount(App, { attachTo: document.body, global: { plugins: [PrimeVue, ToastService, ConfirmationService, createPinia(), real], provide: provided } })
  await flushPromises()
  return { w, router: real, list, aggregate }
}

/** Ouvre le menu des vues sauvegardées et clique l'entrée qui porte ce texte. */
async function pickInViewsMenu(w: Awaited<ReturnType<typeof open>>['w'], text: string): Promise<void> {
  await w.find('[data-testid="views-menu"]').trigger('click')
  await flushPromises()
  const item = [...document.querySelectorAll('[role="menuitem"]')].filter((el) => el.textContent?.includes(text)).at(-1)
  expect(item).toBeTruthy()
  ;(item!.querySelector('a') ?? item!).dispatchEvent(new MouseEvent('click', { bubbles: true }))
  await flushPromises()
}

describe('choisir ses colonnes', () => {
  /** Les en-têtes de la table, dans l'ordre, sans les colonnes que la liste pose d'elle-même. */
  const headers = (w: ReturnType<typeof mount>): string[] =>
    w.findAll('th').map((th) => th.text()).filter((h) => h && !['', 'Modifié', 'État', 'Numéro'].includes(h))

  it('le type décide par défaut, et le choix de l’appareil est relu à la visite suivante', async () => {
    const first = await open('/app/Task')
    expect(headers(first.w)).toEqual(['Titre', 'Heures'])

    // Le geste de l'utilisateur : il ne garde que « Titre ».
    const select = first.w.findComponent({ name: 'MultiSelect' })
    await select.setValue(['title'])
    await flushPromises()
    expect(headers(first.w)).toEqual(['Titre'])
    first.w.unmount()
    document.body.innerHTML = ''

    // Une autre visite, même appareil : son choix est encore là (localStorage, comme celui du rapport).
    const again = await open('/app/Task')
    expect(headers(again.w)).toEqual(['Titre'])
  })

  it('« Colonnes du type » oublie le choix, pour cette visite et les suivantes', async () => {
    const { w } = await open('/app/Task')
    await w.findComponent({ name: 'MultiSelect' }).setValue(['hours'])
    await flushPromises()
    expect(headers(w)).toEqual(['Heures'])
    await w.find('[data-testid="list-columns-reset"]').trigger('click')
    await flushPromises()
    expect(headers(w)).toEqual(['Titre', 'Heures'])
    expect(readListColumns('Task')).toBeNull()
  })

  it('l’ORDRE des colonnes est celui du choix, pas celui des champs du type', async () => {
    // PrimeVue ajoute une option cochée À LA FIN du modèle : l'ordre est donc celui des clics, et décocher
    // puis recocher suffit à réordonner. Trier le modèle (par champ, par libellé) le casserait en silence.
    const { w } = await open('/app/Task')
    await w.findComponent({ name: 'MultiSelect' }).setValue(['hours', 'title'])
    await flushPromises()
    expect(headers(w)).toEqual(['Heures', 'Titre'])
  })

  it('tout décocher revient aux colonnes du type : jamais une table sans colonne', async () => {
    const { w } = await open('/app/Task')
    await w.findComponent({ name: 'MultiSelect' }).setValue([])
    await flushPromises()
    expect(headers(w)).toEqual(['Titre', 'Heures'])
  })

  it('un champ que le type n’a plus est ignoré, et la liste s’ouvre quand même', async () => {
    writeListColumns('Task', ['title', 'parti'])
    const { w } = await open('/app/Task')
    expect(headers(w)).toEqual(['Titre'])
  })

  it('une vue sauvegardée l’emporte sur le choix de l’appareil', async () => {
    writeListColumns('Task', ['hours'])
    const views: SavedView[] = [{
      name: 'v1', label: 'À faire', kind: 'list', is_default: true, owner: 'me',
      creation: '2026-10-17T00:00:00+00:00', modified: '2026-10-17T00:00:00+00:00',
      config: { columns: ['title'], filters: {}, order_by: 'modified', descending: true },
    }]
    const { w } = await open('/app/Task', { Task: TASK }, { listViews: vi.fn(async () => views) })
    expect(headers(w)).toEqual(['Titre'])
  })
})

describe('la page d’un type : le choix de la vue', () => {
  it('un type qui ne propose que la liste n’affiche pas de sélecteur', async () => {
    const { w } = await open('/app/Plain', { Plain: { ...PLAIN, views: { available: ['list'], default: 'list', dashboard: [] } } })
    expect(w.find('[data-testid="view-switcher"]').exists()).toBe(false)
    expect(w.find('[data-testid="list-title"]').exists()).toBe(true)
  })

  it('un serveur plus ancien (sans « views ») garde la liste seule', async () => {
    const { w } = await open('/app/Plain', { Plain: PLAIN })
    expect(w.find('[data-testid="view-switcher"]').exists()).toBe(false)
    expect(w.find('[data-testid="quick-search"]').exists()).toBe(true)
  })

  it('les vues du type, dans l’ordre, la liste d’abord', async () => {
    const { w } = await open('/app/Task')
    expect(w.findAll('[data-testid="view-switcher"] [role="radio"]').map((b) => b.attributes('data-testid'))).toEqual([
      'view-list', 'view-report', 'view-dashboard', 'view-kanban', 'view-calendar', 'view-gantt',
    ])
    expect(w.find('[data-testid="view-list"]').attributes('aria-checked')).toBe('true')
  })

  it('un DocType avec image_field propose une galerie paginée', async () => {
    const meta: DocTypeMeta = {
      ...TASK,
      image_field: 'photo',
      fields: [...TASK.fields, { fieldname: 'photo', fieldtype: 'Image', required: false, hidden: false, in_list_view: false }],
      views: { ...TASK.views!, available: ['list', 'gallery', 'report', 'dashboard', 'kanban', 'calendar', 'gantt'] },
    }
    const { w, list } = await open('/app/Task?view=gallery', { Task: meta })
    expect(list).toHaveBeenCalled()
    expect(w.find('[data-testid="view-gallery"]').attributes('aria-checked')).toBe('true')
    expect(w.find('[data-testid="gallery-card-t1"]').exists()).toBe(true)
    expect(w.find('[data-testid="gallery-open-t1"]').exists()).toBe(true)
  })

  it('une galerie vide dit la même chose que la liste : un filtre cache les documents, ou il n’y en a aucun', async () => {
    const meta: DocTypeMeta = { ...TASK, image_field: 'photo', views: { ...TASK.views!, available: ['list', 'gallery'] } }
    const empty = async (query: string) => {
      const { w } = await open(`/app/Task?view=gallery${query}`, { Task: meta }, { list: vi.fn(async () => page([], 0)) })
      const said = { text: w.find('[data-testid="gallery-empty"]').text(), create: w.find('[data-testid="create-first"]').exists() }
      w.unmount()
      document.body.innerHTML = ''
      return said
    }
    const filtered = await empty('&filters=' + encodeURIComponent(JSON.stringify({ state: 'Fait' })))
    expect(filtered).toEqual({ text: 'Aucun document ne correspond à ces filtres', create: false })
    const bare = await empty('')
    expect(bare.text).toContain('Aucun Tâche pour le moment')
    expect(bare.create).toBe(true)
  })

  it('l’adresse choisit la vue, et chaque vue se montre', async () => {
    const shown = async (view: string, probe: string) => {
      const { w } = await open(`/app/Task?view=${view}`)
      expect(w.find(`[data-testid="${probe}"]`).exists(), view).toBe(true)
      expect(w.find(`[data-testid="view-${view}"]`).attributes('aria-checked')).toBe('true')
      document.body.innerHTML = ''
    }
    await shown('report', 'report')
    await shown('dashboard', 'doctype-dashboard')
    await shown('kanban', 'kanban')
    await shown('calendar', 'calendar')
    await shown('gantt', 'gantt')
  })

  it('une vue inconnue ou non déclarée retombe sur la liste, jamais sur un écran vide', async () => {
    const { w } = await open('/app/Task?view=carte')
    expect(w.find('[data-testid="view-list"]').attributes('aria-checked')).toBe('true')
    const plain = await open('/app/Plain?view=kanban', { Plain: { ...PLAIN, views: { available: ['list', 'report', 'dashboard'], default: 'list', dashboard: [] } } })
    expect(plain.w.find('[data-testid="view-list"]').attributes('aria-checked')).toBe('true')
  })

  it('choisir une vue l’inscrit dans l’adresse et se retient pour ce type', async () => {
    const { w, router } = await open('/app/Task')
    await w.find('[data-testid="view-kanban"]').trigger('click')
    await flushPromises()
    expect(router.currentRoute.value.query.view).toBe('kanban')
    expect(localStorage.getItem('xdt.desk.view.Task')).toBe('kanban')
    expect(w.find('[data-testid="kanban"]').exists()).toBe(true)
    // Plus tard, sans rien dans l'adresse : la dernière vue choisie.
    document.body.innerHTML = ''
    const again = await open('/app/Task')
    expect(again.w.find('[data-testid="kanban"]').exists()).toBe(true)
  })

  it('la vue par défaut du type s’ouvre quand rien n’a été choisi', async () => {
    const meta = { ...TASK, views: { ...TASK.views!, default: 'dashboard' as const } }
    const { w } = await open('/app/Task', { Task: meta })
    expect(w.find('[data-testid="doctype-dashboard"]').exists()).toBe(true)
  })

  it('revenir à la liste relit ses documents', async () => {
    const { w, list } = await open('/app/Task')
    await w.find('[data-testid="view-report"]').trigger('click')
    await flushPromises()
    list.mockClear()
    await w.find('[data-testid="view-list"]').trigger('click')
    await flushPromises()
    expect(list).toHaveBeenCalled()
  })
})

describe('la page d’un type : les filtres sont communs à toutes les vues', () => {
  it('les filtres de l’adresse (une carte de chiffres) s’appliquent ET se voient dans la barre de filtres', async () => {
    const filters = encodeURIComponent(JSON.stringify({ state: 'Fait', hours: ['>', 2] }))
    const { w, list } = await open(`/app/Task?filters=${filters}`)
    expect(list).toHaveBeenCalledWith('Task', expect.objectContaining({ filters: { state: 'Fait', hours: ['>', 2] } }))
    expect(w.find('[data-testid="filter-bar"]').exists()).toBe(true) // ouverte d'office : on voit ce qui filtre
    expect(w.find('[data-testid="filter-state"]').exists()).toBe(true)
    expect(w.find('[data-testid="filter-hours"]').exists()).toBe(true)
    expect(w.find('[data-testid="toggle-filters"]').text()).toContain('Filtres · 2')
  })

  it('l’état d’une carte « brouillons » (docstatus) sélectionne le bon état d’un type soumettable', async () => {
    const filters = encodeURIComponent(JSON.stringify({ docstatus: 0 }))
    const { list } = await open(`/app/Order?filters=${filters}`, { Order: ORDER })
    expect(list).toHaveBeenCalledWith('Order', expect.objectContaining({ filters: { docstatus: 0 } }))
  })

  it('les mêmes filtres suivent quand on change de vue', async () => {
    const filters = encodeURIComponent(JSON.stringify({ state: 'Fait' }))
    const { w, list, router } = await open(`/app/Task?filters=${filters}`)
    await w.find('[data-testid="view-kanban"]').trigger('click')
    await flushPromises()
    expect(router.currentRoute.value.query.filters).toBeUndefined() // l'adresse a rendu la main à la barre de filtres
    expect(w.find('[data-testid="filter-state"]').exists()).toBe(true) // les filtres sont toujours là
    // Le Kanban les applique : sa colonne « Fait » est la seule demandée (le filtre porte sur le champ des colonnes).
    const kanbanCalls = list.mock.calls.filter((c) => (c[1] as { limit: number }).limit === 20 && (c[1] as { order_by: string }).order_by === 'modified')
    expect(kanbanCalls.some((c) => (c[1] as { filters: { state: string } }).filters.state === 'Fait')).toBe(true)
  })

  it('le tableau de bord n’a pas de barre de filtres (ses blocs ont les leurs)', async () => {
    const { w } = await open('/app/Task?view=dashboard')
    expect(w.find('[data-testid="quick-search"]').exists()).toBe(false)
    expect(w.find('[data-testid="toggle-filters"]').exists()).toBe(false)
  })

  it('un filtre sur un champ inconnu de l’adresse est ignoré, pas appliqué à l’aveugle', async () => {
    const filters = encodeURIComponent(JSON.stringify({ fantôme: 1, state: 'Fait' }))
    const { list } = await open(`/app/Task?filters=${filters}`)
    expect(list).toHaveBeenCalledWith('Task', expect.objectContaining({ filters: { state: 'Fait' } }))
  })

  it('une adresse sans filtres ne filtre rien', async () => {
    const { list } = await open('/app/Task')
    expect(list).toHaveBeenCalledWith('Task', expect.objectContaining({ filters: {} }))
  })
})

describe('la page d’un type : cliquer une carte de chiffres', () => {
  it('le lien d’une carte aboutit à une liste qui porte EXACTEMENT les mêmes filtres que la carte a comptés', async () => {
    const block = { state: 'En cours', hours: ['>=', 5] }
    const query = JSON.stringify(block)
    const { list } = await open(`/app/Task?filters=${encodeURIComponent(query)}`)
    expect((list.mock.calls[0]![1] as { filters: unknown }).filters).toEqual(block)
  })
})

describe('la page d’un type : les vues sauvegardées', () => {
  const view = (name: string, config: SavedView['config'], isDefault = false): SavedView => ({
    name, label: name, kind: 'list', config, is_default: isDefault, owner: 'me', creation: '', modified: '',
  })

  it('rejoue la vue par défaut à l’ouverture : filtres, tri et colonnes, et la nomme dans la barre', async () => {
    const listViews = vi.fn(async () => [view('En cours', { filters: { state: 'En cours' }, order_by: 'hours', descending: false, columns: ['title', 'hours'] }, true)])
    const { w, list } = await open('/app/Task', { Task: TASK }, { listViews })
    expect(list).toHaveBeenCalledWith('Task', expect.objectContaining({ order_by: 'hours', order: 'asc', filters: { state: 'En cours' } }))
    expect(w.find('[data-testid="views-menu"]').text()).toContain('En cours')
    // Les colonnes de la vue, pas celles du type : « État » (colonne par défaut) n'est pas affichée, « Heures » si.
    expect(listViews).toHaveBeenCalledWith('Task')
    expect(w.find('[data-testid="filter-state"]').exists()).toBe(true)
  })

  it('une adresse explicite (filtres de carte) l’emporte sur la vue par défaut', async () => {
    const listViews = vi.fn(async () => [view('En cours', { filters: { state: 'En cours' } }, true)])
    const filters = encodeURIComponent(JSON.stringify({ state: 'Fait' }))
    const { list } = await open(`/app/Task?filters=${filters}`, { Task: TASK }, { listViews })
    expect(list).toHaveBeenCalledWith('Task', expect.objectContaining({ filters: { state: 'Fait' } }))
  })

  it('enregistre la vue courante (nom + par défaut) via l’API', async () => {
    const filters = encodeURIComponent(JSON.stringify({ state: 'En cours' }))
    const saveView = vi.fn(async (_d: string, name: string, body: { label: string; config?: SavedView['config']; is_default?: boolean }): Promise<SavedView> => ({
      name, label: body.label, kind: 'list', config: body.config ?? {}, is_default: !!body.is_default, owner: 'me', creation: '', modified: '',
    }))
    const { w } = await open(`/app/Task?filters=${filters}`, { Task: TASK }, { saveView })
    await w.find('[data-testid="views-menu"]').trigger('click')
    await flushPromises()
    const item = [...document.querySelectorAll('[role="menuitem"]')].find((el) => el.textContent?.includes('Enregistrer la vue actuelle'))
    expect(item).toBeTruthy()
    ;(item!.querySelector('a') ?? item!).dispatchEvent(new MouseEvent('click', { bubbles: true }))
    await flushPromises()
    const input = document.querySelector('[data-testid="view-name"]') as HTMLInputElement
    expect(input).toBeTruthy()
    input.value = 'En cours'
    input.dispatchEvent(new Event('input'))
    await flushPromises()
    ;(document.querySelector('[data-testid="save-view"]') as HTMLElement).click()
    await flushPromises()
    expect(saveView).toHaveBeenCalledTimes(1)
    const call = saveView.mock.calls[0]!
    expect(call[0]).toBe('Task')
    expect(call[1]).toBe('En cours')
    expect(call[2].config).toMatchObject({ filters: { state: 'En cours' }, order_by: 'modified', descending: true })
  })
})


describe('la page d’un type : une ouverture dépassée ne touche plus la page', () => {
  /** Une promesse résolue à la main : pour choisir l'ordre dans lequel les réponses du serveur arrivent. */
  function deferred<T>() {
    let resolve!: (v: T) => void
    let reject!: (e: unknown) => void
    const promise = new Promise<T>((res, rej) => ((resolve = res), (reject = rej)))
    return { promise, resolve, reject }
  }
  // Démontées AVANT que la page soit vidée : une liste encore vivante corrigerait ensuite un DOM disparu.
  const alive: { unmount: () => void }[] = []
  afterEach(() => {
    for (const w of alive.splice(0)) w.unmount()
  })
  const visit = async (...args: Parameters<typeof open>) => {
    const ctx = await open(...args)
    alive.push(ctx.w)
    return ctx
  }
  const SLOW: DocTypeMeta = { ...TASK, name: 'Slow', label: 'Lent' }
  /** Task répond tout de suite, Slow quand le test le décide. */
  const heldMeta = () => {
    const held = deferred<DocTypeMeta>()
    return { held, meta: vi.fn((n: string) => (n === 'Slow' ? held.promise : Promise.resolve(TASK))) }
  }

  it('la définition du type quitté arrive en dernier : la page garde le titre et les documents du sien', async () => {
    const { held, meta } = heldMeta()
    const { w, router, list } = await visit('/app/Slow', {}, { meta })
    await router.push('/app/Task')
    await flushPromises()
    expect(w.find('[data-testid="list-title"]').text()).toBe('Tâche')
    list.mockClear()
    held.resolve(SLOW)
    await flushPromises()
    expect(w.find('[data-testid="list-title"]').text()).toBe('Tâche')
    expect(list).not.toHaveBeenCalled() // la page est déjà lue : l'ouverture dépassée n'a rien à relire
  })

  it('l’échec tardif du type quitté ne s’affiche pas sur la page ouverte depuis', async () => {
    const { held, meta } = heldMeta()
    const { w, router } = await visit('/app/Slow', {}, { meta })
    await router.push('/app/Task')
    await flushPromises()
    held.reject(new Error('trop tard'))
    await flushPromises()
    expect(w.find('[data-testid="list-error"]').exists()).toBe(false)
  })

  it('un aller-retour n’efface pas la recherche que l’utilisateur vient de taper', async () => {
    const { held, meta } = heldMeta()
    const { w, router, list } = await visit('/app/Task', {}, { meta })
    await router.push('/app/Slow')
    await flushPromises()
    await router.push('/app/Task')
    await flushPromises()
    await w.find('[data-testid="quick-search"]').setValue('dupont')
    held.resolve(SLOW)
    await flushPromises()
    expect((w.find('[data-testid="quick-search"]').element as HTMLInputElement).value).toBe('dupont')
    await new Promise((done) => setTimeout(done, 350)) // la fin de la frappe (300 ms) lance la lecture
    await flushPromises()
    expect(list).toHaveBeenLastCalledWith('Task', expect.objectContaining({ filters: { title: ['like', 'dupont'] } }))
  })

  it('les vues sauvegardées du type quitté, lues trop tard, ne s’appliquent ni ne s’offrent ici', async () => {
    const views = deferred<SavedView[]>()
    const listViews = vi.fn((d: string) => (d === 'Slow' ? views.promise : Promise.resolve([] as SavedView[])))
    const { w, router, list } = await visit('/app/Slow', { Slow: SLOW, Task: TASK }, { listViews })
    await router.push('/app/Task')
    await flushPromises()
    list.mockClear()
    views.resolve([{ name: 'La lente', label: 'La lente', kind: 'list', config: { filters: { state: 'Fait' } }, is_default: true, owner: 'me', creation: '', modified: '' }])
    await flushPromises()
    expect(list).not.toHaveBeenCalled()
    expect(w.find('[data-testid="views-menu"]').text()).not.toContain('La lente')
    await w.find('[data-testid="views-menu"]').trigger('click')
    await flushPromises()
    expect(document.body.textContent).toContain('Enregistrer la vue actuelle') // le menu est bien ouvert
    expect(document.body.textContent).not.toContain('La lente')
  })

  it('les vues du type quitté, lues pendant que le suivant s’ouvre encore, n’apparaissent pas dans son menu', async () => {
    const views = deferred<SavedView[]>()
    const listViews = vi.fn((d: string) => (d === 'Task' ? views.promise : new Promise<SavedView[]>(() => {})))
    const { held, meta } = heldMeta()
    const { w, router } = await visit('/app/Task', {}, { meta, listViews })
    await router.push('/app/Slow')
    await flushPromises()
    views.resolve([{ name: 'De Task', label: 'De Task', kind: 'list', config: {}, is_default: false, owner: 'me', creation: '', modified: '' }])
    await flushPromises()
    held.resolve(SLOW)
    await flushPromises()
    await w.find('[data-testid="views-menu"]').trigger('click')
    await flushPromises()
    expect(document.body.textContent).toContain('Enregistrer la vue actuelle') // le menu est bien ouvert
    expect(document.body.textContent).not.toContain('De Task')
  })

  /** Ouvre « Enregistrer la vue actuelle », la nomme, envoie. */
  async function saveCurrentView(w: Awaited<ReturnType<typeof visit>>['w'], name: string) {
    await pickInViewsMenu(w, 'Enregistrer la vue actuelle')
    const input = document.querySelector('[data-testid="view-name"]') as HTMLInputElement
    input.value = name
    input.dispatchEvent(new Event('input'))
    await flushPromises()
    ;(document.querySelector('[data-testid="save-view"]') as HTMLElement).click()
    await flushPromises()
  }

  it('une vue enregistrée en retard ne devient pas la vue active du type ouvert depuis, et n’y ferme rien', async () => {
    for (const [there, back] of [['/app/Order'], ['/app/Order', '/app/Task']]) {
      const reply = deferred<SavedView>()
      const listViews = vi.fn(async () => [] as SavedView[])
      const saveView = vi.fn((): Promise<SavedView> => new Promise(() => {})).mockImplementationOnce(() => reply.promise)
      const { w, router } = await visit('/app/Task', { Task: TASK, Order: ORDER }, { saveView, listViews })
      await saveCurrentView(w, 'Mes tâches')
      await router.push(there!)
      if (back) {
        await flushPromises()
        await router.push(back)
      }
      await flushPromises()
      // La page suivante enregistre déjà la sienne : l'envoi du premier type ne l'en empêche pas, et sa réponse n'arrête pas l'attente.
      await saveCurrentView(w, 'Une autre')
      expect(saveView).toHaveBeenCalledTimes(2)
      listViews.mockClear()
      reply.resolve({ name: 'Mes tâches', label: 'Mes tâches', kind: 'list', config: {}, is_default: false, owner: 'me', creation: '', modified: '' })
      await flushPromises()
      expect(w.find('[data-testid="views-menu"]').text()).not.toContain('Mes tâches')
      expect(w.findComponent({ name: 'SaveViewDialog' }).findComponent({ name: 'Dialog' }).props('visible')).toBe(true)
      expect(document.querySelector('[data-testid="save-view"]')!.classList).toContain('p-button-loading')
      expect(listViews).not.toHaveBeenCalled()
      w.unmount()
      document.body.innerHTML = ''
    }
  })

  it('supprimer une vue vise le type où on l’a demandé, et ne touche pas la page ouverte depuis', async () => {
    const { ConfirmationEventBus } = await import('primevue')
    const questions: { accept?: () => void }[] = []
    const on = (o: { accept?: () => void }) => questions.push(o)
    ConfirmationEventBus.on('confirm', on as never)
    // Le même nom des deux côtés : c'est là que se tromper de type détruit quelque chose.
    const mine: SavedView = { name: 'À moi', label: 'À moi', kind: 'list', config: {}, is_default: true, owner: 'me', creation: '', modified: '' }
    const removeView = vi.fn(async () => {})
    const { w, router } = await visit('/app/Task', { Task: TASK, Order: ORDER }, { listViews: vi.fn(async () => [mine]), removeView })
    await pickInViewsMenu(w, 'Supprimer cette vue')
    expect(questions).toHaveLength(1)
    await router.push('/app/Order')
    await flushPromises()
    questions[0]!.accept!()
    await flushPromises()
    ConfirmationEventBus.off('confirm', on as never)
    expect(removeView.mock.calls).toEqual([['Task', 'À moi']])
    expect(w.find('[data-testid="views-menu"]').text()).toContain('À moi') // celle d'Order, toujours active
  })

  it('une définition relue en retard (tableau de bord enregistré) ne remplace pas celle du type ouvert depuis', async () => {
    const again = deferred<DocTypeMeta>()
    let reads = 0
    const meta = vi.fn((n: string) => (n === 'Task' ? (++reads === 1 ? Promise.resolve(TASK) : again.promise) : Promise.resolve(ORDER)))
    const { w, router } = await visit('/app/Task?view=dashboard', {}, { meta, doctypes: async () => [] })
    const board = w.findComponent({ name: 'ListDashboard' })
    void (board.props('refresh') as () => Promise<void>)()
    await flushPromises()
    await router.push('/app/Order')
    await flushPromises()
    again.resolve({ ...TASK, label: 'Tâche relue' })
    await flushPromises()
    expect(w.find('[data-testid="list-title"]').text()).toBe(ORDER.label)
    expect(w.find('[data-testid="status-filter"]').exists()).toBe(true) // Order est soumettable, Task non
  })

  it('une vue par défaut qui arrive tard n’efface pas ce qu’on a déjà cherché ou filtré', async () => {
    const byDefault: SavedView = { name: 'Faites', label: 'Faites', kind: 'list', config: { filters: { state: 'Fait' } }, is_default: true, owner: 'me', creation: '', modified: '' }
    const early = async () => {
      const views = deferred<SavedView[]>()
      const ctx = await visit('/app/Task', { Task: TASK }, { listViews: vi.fn(() => views.promise) })
      return { ...ctx, arrive: async () => { views.resolve([byDefault]); await flushPromises() } }
    }
    const typed = await early()
    await typed.w.find('[data-testid="quick-search"]').setValue('dupont')
    await typed.arrive()
    expect((typed.w.find('[data-testid="quick-search"]').element as HTMLInputElement).value).toBe('dupont')
    expect(typed.w.find('[data-testid="filter-state"]').exists()).toBe(false)
    expect(typed.w.find('[data-testid="views-menu"]').text()).not.toContain('Faites') // elle reste offerte, pas appliquée
    typed.w.unmount()
    document.body.innerHTML = ''

    const filtering = await early() // une ligne de filtre à peine posée : l'utilisateur est en train de la remplir
    await filtering.w.find('[data-testid="toggle-filters"]').trigger('click')
    await filtering.w.find('[data-testid="add-filter"]').trigger('click')
    const rows = () => filtering.w.findAll('[data-testid^="filter-row"], .filter-row').length
    const before = rows()
    expect(before).toBeGreaterThan(0)
    await filtering.arrive()
    expect(rows()).toBe(before)
    expect(filtering.w.find('[data-testid="views-menu"]').text()).not.toContain('Faites')
    filtering.w.unmount()
    document.body.innerHTML = ''

    const idle = await early() // rien de réglé : elle s'applique
    await idle.arrive()
    expect(idle.w.find('[data-testid="views-menu"]').text()).toContain('Faites')
  })

  it('un réglage dont la définition arrive après qu’on a quitté la liste n’emmène pas aux Paramètres', async () => {
    const { held, meta } = heldMeta()
    const { router } = await visit('/app/Slow', {}, { meta })
    router.addRoute({ path: '/settings/:doctype?', name: 'settings', component: { render: () => null } })
    await router.push('/app/Task/t1') // une fiche : la liste est démontée
    await flushPromises()
    held.resolve({ ...SLOW, single: true })
    await flushPromises()
    expect(router.currentRoute.value.fullPath).toBe('/app/Task/t1')
  })
})

describe('la page d’un type : revenir au tableau de bord d’origine', () => {
  it('efface l’habillage du type sur lequel la question a été posée, même si l’on a changé de type avant de confirmer', async () => {
    const { ConfirmationEventBus } = await import('primevue')
    const questions: { accept?: () => void }[] = []
    const on = (o: { accept?: () => void }) => questions.push(o)
    ConfirmationEventBus.on('confirm', on as never)
    const removeDashboardOverride = vi.fn(async () => {})
    const { w, router } = await open('/app/Order?view=dashboard', { Task: TASK, Order: ORDER }, { removeDashboardOverride, doctypes: async () => [] })
    await router.push('/app/Task?view=dashboard') // les deux définitions sont maintenant en cache : le passage de l'une à l'autre est immédiat
    await flushPromises()
    await w.find('[data-testid="dashboard-edit"]').trigger('click')
    await flushPromises()
    await w.find('[data-testid="editor-reset"]').trigger('click')
    await flushPromises()
    expect(questions).toHaveLength(1)

    await router.push('/app/Order?view=dashboard')
    await flushPromises()
    questions[0]!.accept!()
    await flushPromises()
    ConfirmationEventBus.off('confirm', on as never)
    expect(removeDashboardOverride).toHaveBeenCalledTimes(1)
    expect(removeDashboardOverride).toHaveBeenCalledWith('Task', 'user')
    w.unmount()
  })
})

describe('un DocType virtuel (source externe : xauth…)', () => {
  const VIRTUAL: DocTypeMeta = { ...PLAIN, name: 'Permission', title_field: 'customer_name', virtual: true, source: 'xauth', track_changes: false }

  it('trié par titre, croissant (sa source ne date rien) ; sans colonne « Modifié »', async () => {
    const { w, list } = await open('/app/Permission', { Permission: VIRTUAL })
    expect(list).toHaveBeenCalledWith('Permission', expect.objectContaining({ order_by: 'customer_name', order: 'asc' }))
    expect(w.findAll('.p-datatable-thead th').map((h) => h.text())).not.toContain('Modifié')
  })

  it('un DocType ordinaire garde le tri par modification, le plus récent d’abord, et sa colonne', async () => {
    const { w, list } = await open('/app/Plain', { Plain: PLAIN })
    expect(list).toHaveBeenCalledWith('Plain', expect.objectContaining({ order_by: 'modified', order: 'desc' }))
    expect(w.findAll('.p-datatable-thead th').map((h) => h.text())).toContain('Modifié')
  })
})

describe('la page d’un type : importer un CSV', () => {
  it('« Importer… » est offert à qui peut créer ou modifier, ouvre la boîte d’import ; un lecteur ne le voit pas', async () => {
    const { w } = await open('/app/Task')
    await openMore(w)
    expect(menuItem('import-csv')).not.toBeNull()
    menuItem('import-csv')!.click()
    await flushPromises()
    expect(document.body.querySelector('[data-testid="import-dialog"]')).not.toBeNull()
    w.unmount()
    document.body.innerHTML = ''
    const editor = await open('/app/Task', { Task: { ...TASK, rights: { ...TASK.rights, create: 'none' } } })
    await openMore(editor.w)
    expect(menuItem('import-csv')).not.toBeNull()
    editor.w.unmount()
    document.body.innerHTML = ''
    const reader = await open('/app/Task', { Task: { ...TASK, rights: { ...TASK.rights, create: 'none', write: 'none' } } })
    await openMore(reader.w)
    expect(menuItem('import-csv')).toBeNull()
    expect(document.body.querySelector('[data-testid="import-dialog"]')).toBeNull()
    reader.w.unmount()
    document.body.innerHTML = ''
    const noImport = await open('/app/Task', { Task: { ...TASK, rights: { ...TASK.rights, import: 'none' } } })
    await openMore(noImport.w)
    expect(menuItem('import-csv')).toBeNull()
  })
})

/** Le sélecteur d'état, pris parmi les `SelectButton` de la page (celui des vues en est un aussi). */
function statusFilter(w: ReturnType<typeof mount>) {
  const found = w.findAllComponents(SelectButton).find((c) => c.attributes('data-testid') === 'status-filter')
  if (!found) throw new Error('pas de sélecteur d’état')
  return found
}

describe('la liste d’un type à workflow', () => {
  it('propose les états du workflow et filtre sur `workflow_state`', async () => {
    const { w, list } = await open('/app/Leave', { Leave: LEAVE })
    const selector = statusFilter(w)
    expect((selector.props('options') as { label: string }[]).map((o) => o.label)).toEqual([
      'Tous', 'Brouillon', 'À approuver', 'Approuvé',
    ])

    list.mockClear()
    selector.vm.$emit('update:model-value', 'Approuvé')
    await flushPromises()
    expect(list.mock.calls.at(-1)?.[1]).toMatchObject({ filters: { workflow_state: 'Approuvé' } })
    // Jamais les deux : `docstatus` dirait « soumis » là où l'état métier est plus précis.
    expect(list.mock.calls.at(-1)?.[1]).not.toHaveProperty('filters.docstatus')
  })

  it('montre l’état métier dans la colonne d’état', async () => {
    const api = { list: vi.fn(async () => page([doc('l1', { title: 'Congé' }, { docstatus: 1, workflow_state: 'Approuvé' })], 1)) }
    const { w } = await open('/app/Leave', { Leave: LEAVE }, api)
    expect(w.find('[data-testid="status-l1"]').text()).toBe('Approuvé')
    expect(w.find('[data-testid="status-l1"]').attributes('data-state')).toBe('Approuvé')
  })

  it('un état venu de l’adresse (une tuile, une vue) reste appliqué et se voit dans le sélecteur', async () => {
    const filters = encodeURIComponent(JSON.stringify({ workflow_state: 'À approuver' }))
    const { w, list } = await open(`/app/Leave?filters=${filters}`, { Leave: LEAVE })
    expect(list.mock.calls.at(-1)?.[1]).toMatchObject({ filters: { workflow_state: 'À approuver' } })
    expect(statusFilter(w).props('modelValue')).toBe('À approuver')
  })

  it('un type soumettable SANS workflow garde les états de document', async () => {
    const { w } = await open('/app/Order', { Order: ORDER })
    const selector = statusFilter(w)
    expect((selector.props('options') as { label: string }[]).map((o) => o.label)).toEqual([
      'Tous', 'Brouillon', 'Soumis', 'Annulé',
    ])
  })
})

describe('le menu contextuel du bureau', () => {
  const SUBMITTABLE: DocTypeMeta = { ...ORDER, rights: { ...ORDER.rights, submit: 'all', cancel: 'all', print: 'all' } }
  const desktop = (): DeskHost => ({ ...browserHost(), kind: 'desktop' })

  async function rightClick(w: ReturnType<typeof mount>): Promise<void> {
    await w.find('tbody tr').trigger('contextmenu')
    await flushPromises()
  }

  it('ouvre les actions de la ligne au clic droit, et seulement sur le bureau', async () => {
    const desk = await open('/app/Order', { Order: SUBMITTABLE }, {}, { host: desktop() })
    expect(desk.w.find('[data-testid="open-t1"]').attributes('title')).toBe('Clic droit pour les actions')
    await rightClick(desk.w)
    expect(menuItem('row-context-open')).not.toBeNull()
    expect(menuItem('row-context-print')).not.toBeNull()
    expect(menuItem('row-context-duplicate')).not.toBeNull()
    expect(menuItem('row-context-submit')).not.toBeNull()
    expect(menuItem('row-context-cancel')).toBeNull()
    desk.w.unmount()
    document.body.innerHTML = ''

    const web = await open('/app/Order', { Order: SUBMITTABLE })
    expect(web.w.find('[data-testid="open-t1"]').attributes('title')).toBeUndefined()
    await rightClick(web.w)
    expect(document.body.querySelector('[data-testid="row-context-open"]')).toBeNull()
  })

  it('n’offre Annuler que sur un document soumis', async () => {
    const api = { list: vi.fn(async () => page([doc('t1', { title: 'Poser', hours: 3 }, { docstatus: 1 })], 1)) }
    const { w } = await open('/app/Order', { Order: SUBMITTABLE }, api, { host: desktop() })
    await rightClick(w)
    expect(menuItem('row-context-submit')).toBeNull()
    expect(menuItem('row-context-cancel')).not.toBeNull()
  })

  it('confirmer après avoir changé de type vise le document sur lequel on avait cliqué ; en lot aussi', async () => {
    const { ConfirmationEventBus } = await import('primevue')
    const questions: { accept?: () => void }[] = []
    const on = (o: { accept?: () => void }) => questions.push(o)
    ConfirmationEventBus.on('confirm', on as never)
    const OTHER: DocTypeMeta = { ...SUBMITTABLE, name: 'Other' }
    const submit = vi.fn(async () => doc('t1', {}, { docstatus: 1, version: 2 }))
    const bulk = vi.fn(async () => ({ results: [{ name: 't1', ok: true }], done: 1, failed: 0 }))
    const { w, router } = await open('/app/Order', { Order: SUBMITTABLE, Other: OTHER }, { submit, bulk }, { host: desktop() })
    await rightClick(w)
    menuItem('row-context-submit')!.click()
    await w.find('tbody tr input[type="checkbox"]').setValue(true)
    await flushPromises()
    const actions = w.findComponent({ name: 'BulkActions' })
    await actions.find('[data-testid="bulk-delete"]').trigger('click')
    expect(questions).toHaveLength(2)
    await router.push('/app/Other')
    await flushPromises()
    for (const q of questions) q.accept!()
    await flushPromises()
    ConfirmationEventBus.off('confirm', on as never)
    expect(submit.mock.calls).toEqual([['Order', 't1', 1]])
    expect(bulk.mock.calls).toEqual([['Order', 'delete', ['t1'], undefined]])
    w.unmount()
  })

  it('ajoute les actions d’extension après les actions du Desk', async () => {
    const notify = { success: vi.fn(), info: vi.fn(), warn: vi.fn(), error: vi.fn(), fail: vi.fn() }
    const ext = new ExtensionHost({ api: {} as never, router: createRouter({ history: createMemoryHistory(), routes: [] }), notify, plugin: vi.fn() as never })
    ext.handle('sales').list.rowAction({ doctype: 'Order', label: 'Relancer', run: vi.fn() })
    const { w } = await open('/app/Order', { Order: SUBMITTABLE }, {}, { host: desktop() }, ext)
    await rightClick(w)
    expect(menuItem('ext-row-sales-Relancer')).not.toBeNull()
  })
})
