/**
 * Une question de confirmation porte sur la page qui l'a posée. Ici l'application ENTIÈRE (`createDesk` : la vraie boîte de PrimeVue, le vrai
 * routeur, les vraies gardes) sur un faux serveur : la boîte vit dans `App.vue`, hors de la page, et survivait donc à un « Précédent ».
 */
import { flushPromises } from '@vue/test-utils'
import { afterEach, beforeAll, beforeEach, describe, expect, it, vi } from 'vitest'
import type { ConfirmationOptions } from 'primevue/confirmationoptions'
import { createMemoryHistory, createRouter, type Router } from 'vue-router'
import { createDesk, type Desk } from '@/desk'
import { askToLeave, closeQuestionOnNavigation } from '@/lib/questions'
import type { HttpRequest, HttpResponse, Transport } from '@/lib/transport'
import type { DocTypeMeta } from '@/lib/types'
import { CUSTOMER } from './fixtures'
import { menuItem } from './menu'
import { TASK, doc } from './views-fixtures'

// Les pages se chargent à la demande : déjà lues, leur affichage ne dépend plus de la charge de la machine.
beforeAll(async () => {
  await Promise.all([import('@/views/FormView.vue'), import('@/views/ListView.vue'), import('@/views/SettingsView.vue')])
}, 60_000)

const ORDER: DocTypeMeta = { ...TASK, name: 'Order', label: 'Commande', submittable: true, rights: { ...TASK.rights, submit: 'all', cancel: 'all' } }
const METAS: Record<string, DocTypeMeta> = { Task: TASK, Order: ORDER, Customer: { ...CUSTOMER, single: false } }

const alive: { desk: Desk; root: HTMLElement }[] = []
beforeEach(() => {
  localStorage.clear()
  sessionStorage.clear()
  location.hash = ''
})
afterEach(() => {
  for (const { desk, root } of alive.splice(0)) {
    desk.app.unmount()
    root.remove()
  }
  document.body.innerHTML = ''
})

async function start(path: string) {
  const b64 = (o: unknown) => btoa(JSON.stringify(o)).replace(/=+$/, '')
  sessionStorage.setItem('xdt.desk.token', `${b64({ sub: 'alice', tenant_id: 'acme', exp: Math.floor(Date.now() / 1000) + 3600 })}.sig`)
  const sent: HttpRequest[] = []
  const answer = (req: HttpRequest): unknown => {
    const parts = req.url.replace(/^\/api\//, '').split('?')[0]!.split('/').map(decodeURIComponent)
    const [route, doctype = '', name = ''] = parts
    if (route === 'meta') return doctype ? METAS[doctype] : []
    if (route === 'views') return { items: doctype === 'Customer' ? [{ name: 'v', label: 'Ma vue', kind: 'list', config: {}, is_default: true, owner: 'alice', creation: '', modified: '' }] : [] }
    if (route === 'doc') return doc(name, { title: `Titre de ${name}` }, { doctype })
    if (route === 'list') return { items: [doc('l1', {}, { doctype })], total: 1, limit: 20, offset: 0 }
    return undefined
  }
  const transport: Transport = {
    async request(req): Promise<HttpResponse> {
      sent.push(req)
      const json = answer(req)
      return json === undefined ? { status: 404, json: { detail: 'absent' } } : { status: 200, json }
    },
  }
  const desk = createDesk(transport, { baseUrl: '/api', loginUrl: null })
  const root = document.body.appendChild(document.createElement('div'))
  alive.push({ desk, root })
  await desk.router.push(path)
  await desk.router.isReady()
  desk.app.mount(root)
  await settle()
  /** Ce que le Desk a envoyé pour ÉCRIRE. */
  const writes = () => sent.filter((r) => r.method !== 'GET').map((r) => `${r.method} ${r.url}`)
  return { ...desk, writes }
}

const settle = async () => {
  for (let i = 0; i < 5; i++) await flushPromises()
}
const el = (id: string) => document.body.querySelector<HTMLElement>(`[data-testid="${id}"]`)
const click = async (id: string) => {
  el(id)!.click()
  await settle()
}
/** La question ouverte (la boîte de PrimeVue), ou null. */
const question = () => document.body.querySelector<HTMLElement>('.p-confirmdialog')
const button = (which: 'Accept' | 'Reject') => question()!.querySelector<HTMLButtonElement>(`.p-confirmdialog-${which.toLowerCase()}-button`)!
const go = async (desk: { router: Desk['router'] }, path: string) => {
  void desk.router.push(path)
  await settle()
}

describe('changer de page referme la question', () => {
  it('« Supprimer » demandé sur un document : la question disparaît avec lui', async () => {
    const desk = await start('/app/Task/a')
    await click('more-actions')
    menuItem('delete')!.click()
    await settle()
    expect(question()!.textContent).toContain('Supprimer')
    await go(desk, '/app/Task/b')
    expect(el('form-title')!.textContent).toBe('Titre de b')
    expect(question()).toBeNull()
    expect(desk.writes()).toEqual([])
  })

  it('« Supprimer cette vue » : la question disparaît avec la liste du type', async () => {
    const desk = await start('/app/Customer')
    await click('views-menu')
    ;[...document.body.querySelectorAll<HTMLElement>('[role="menuitem"] a')].find((a) => a.textContent?.includes('Supprimer cette vue'))!.click()
    await settle()
    expect(question()).not.toBeNull()
    await go(desk, '/app/Task')
    expect(question()).toBeNull()
    expect(desk.writes()).toEqual([])
  })

  it('une navigation refusée ou sans effet la laisse ouverte : on est toujours devant ce dont elle parle', async () => {
    const desk = await start('/app/Order/a')
    await click('submit')
    await go(desk, '/app/Order/a')
    desk.router.beforeEach((to) => to.path !== '/tasks')
    await go(desk, '/tasks')
    expect(question()).not.toBeNull()
    button('Accept').click()
    await settle()
    expect(desk.writes()).toEqual(['POST /api/doc/Order/a/submit'])
  })

  it('… et la suivante s’ouvre et se répond normalement', async () => {
    const desk = await start('/app/Order/a')
    await click('submit')
    await go(desk, '/app/Order/b')
    expect(question()).toBeNull()
    await click('submit')
    button('Accept').click()
    await settle()
    expect(desk.writes()).toEqual(['POST /api/doc/Order/b/submit'])
  })
})

describe('« modifications non enregistrées », la question posée PENDANT une navigation', () => {
  const dirty = async () => {
    const desk = await start('/app/Task/a')
    const input = document.body.querySelector<HTMLInputElement>('[data-field="title"] input')!
    input.value = 'Retouché'
    input.dispatchEvent(new Event('input'))
    await settle()
    return desk
  }

  it('elle reste ouverte tant qu’on n’a pas répondu ; « Quitter » fait partir', async () => {
    const desk = await dirty()
    await go(desk, '/app/Task')
    expect(question()!.textContent).toContain('non enregistrées')
    expect(desk.router.currentRoute.value.fullPath).toBe('/app/Task/a')
    button('Accept').click()
    await settle()
    expect(desk.router.currentRoute.value.fullPath).toBe('/app/Task')
    expect(question()).toBeNull()
  })

  it('« Rester » garde la page et la saisie, et on peut redemander à partir', async () => {
    const desk = await dirty()
    await go(desk, '/app/Task')
    button('Reject').click()
    await settle()
    expect(desk.router.currentRoute.value.fullPath).toBe('/app/Task/a')
    expect(document.body.querySelector<HTMLInputElement>('[data-field="title"] input')!.value).toBe('Retouché')
    await go(desk, '/app/Task')
    button('Accept').click()
    await settle()
    expect(desk.router.currentRoute.value.fullPath).toBe('/app/Task')
  })

  it('partir autrement pendant qu’elle est posée la referme, et règle la navigation qu’elle retenait', async () => {
    const desk = await dirty()
    const held = desk.router.push('/app/Task')
    await settle()
    expect(question()).not.toBeNull()
    await go(desk, '/app/Task/b') // d'un document à l'autre : la saisie se perdrait aussi, la question se repose pour CE départ
    expect(question()!.textContent).toContain('non enregistrées')
    expect(await Promise.race([held.then(() => 'réglée'), settle().then(() => 'en attente')])).toBe('réglée')
    expect(desk.router.currentRoute.value.fullPath).toBe('/app/Task/a') // la première n'est pas partie toute seule
    button('Accept').click()
    await settle()
    expect(question()).toBeNull()
    expect(desk.router.currentRoute.value.fullPath).toBe('/app/Task/b')
  })

  it('elle remplace la question d’avant : partir n’en laisse aucune', async () => {
    const desk = await dirty()
    await click('more-actions')
    menuItem('delete')!.click()
    await settle()
    await go(desk, '/app/Task')
    expect(question()!.textContent).toContain('non enregistrées')
    button('Accept').click()
    await settle()
    expect(question()).toBeNull()
    expect(desk.writes()).toEqual([])
  })
})

describe('refermer répond « non » à celui qui a posé la question', () => {
  async function setup() {
    const asked: ConfirmationOptions[] = []
    const service = { require: (o: ConfirmationOptions) => void asked.push(o), close: vi.fn() }
    const history = createMemoryHistory()
    const router = createRouter({ history, routes: [{ path: '/:p*', component: { render: () => null } }] })
    closeQuestionOnNavigation(service, router)
    await router.push('/a')
    return { asked, service, router, history }
  }

  it('`reject` s’il y en a un, sinon `onHide`, et une seule fois', async () => {
    const { service, router } = await setup()
    const both = { accept: vi.fn(), reject: vi.fn(), onHide: vi.fn() }
    service.require(both)
    await router.push('/b')
    await router.push('/c')
    expect([both.accept, both.reject, both.onHide].map((f) => f.mock.calls.length)).toEqual([0, 1, 0])
    expect(service.close).toHaveBeenCalledTimes(1)
    const hideOnly = { onHide: vi.fn() }
    service.require(hideOnly)
    await router.push('/d')
    expect(hideOnly.onHide).toHaveBeenCalledTimes(1)
    service.require({ message: 'sans réponse attendue' })
    await router.push('/e')
    expect(service.close).toHaveBeenCalledTimes(3)
  })

  it.each(['accept', 'reject', 'onHide'] as const)('déjà répondue (%s) : la navigation suivante ne lui répond pas une deuxième fois', async (how) => {
    const { asked, service, router } = await setup()
    const question = { accept: vi.fn(), reject: vi.fn(), onHide: vi.fn() }
    service.require(question)
    asked[0]![how]!()
    await router.push('/b')
    expect(question[how]).toHaveBeenCalledTimes(1)
    expect(question.accept.mock.calls.length + question.reject.mock.calls.length + question.onHide.mock.calls.length).toBe(1)
    expect(service.close).not.toHaveBeenCalled()
  })

  // « Précédent » a déjà déplacé l'adresse quand la garde pose sa question : y répondre « rester » après coup la ferait revenir en avant.
  it.each([
    ['enregistrer un document neuf (son adresse remplace celle du formulaire)', ['/liste', '/nouveau'], (r: Router) => r.replace('/N1'), '/N1'],
    ['un second « Précédent »', ['/b', '/liste', '/a'], (_: Router, back: () => void) => back(), '/b'],
  ] as const)('un « Précédent » retenu puis dépassé laisse l’adresse sur la page affichée : %s', async (_what, visited, then, shown) => {
    const { service, router, history } = await setup()
    for (const path of visited) await router.push(path)
    router.beforeEach((to) => (to.path === '/liste' ? askToLeave(service, 'Partir ?') : true))
    const back = () => history.go(-1)
    back()
    await settle()
    expect(router.currentRoute.value.path).toBe(visited.at(-1)) // la question retient la page
    const moved = vi.spyOn(history, 'go')
    void then(router, () => router.go(-1))
    const asked = moved.mock.calls.length // le second « Précédent » lui-même
    await settle()
    expect(moved).toHaveBeenCalledTimes(asked) // le routeur n'a rien « défait » sous la nouvelle page
    expect(router.currentRoute.value.path).toBe(shown)
    expect(history.location).toBe(shown)
  })
})
