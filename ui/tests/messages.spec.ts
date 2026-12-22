/**
 * Ce qui ARRIVE s'affiche à l'écran (`LiveAlerts`), et écrire à quelqu'un (`MessageDialog`, depuis la cloche et depuis une fiche).
 */
import Toast from 'primevue/toast'
import AutoComplete from 'primevue/autocomplete'
import { defineComponent, h } from 'vue'
import { afterEach, describe, expect, it, vi } from 'vitest'
import LiveAlerts from '@/components/LiveAlerts.vue'
import MessageDialog from '@/components/MessageDialog.vue'
import NotificationsMenu from '@/components/NotificationsMenu.vue'
import { useNotify } from '@/composables/useNotify'
import { ApiClient, ApiError } from '@/lib/api'
import type { RealtimeMessage } from '@/lib/realtime'
import { useNotifications } from '@/stores/notifications'
import FormView from '@/views/FormView.vue'
import { menuItem, openMore } from './menu'
import { captureToasts, doc, flushPromises, mountWith, page, unmountAll } from './views-fixtures'

const toasts = captureToasts()
afterEach(() => {
  unmountAll()
  document.body.innerHTML = ''
  vi.restoreAllMocks()
  visibility('visible')
})

let state: DocumentVisibilityState = 'visible'
Object.defineProperty(document, 'visibilityState', { configurable: true, get: () => state })
function visibility(next: DocumentVisibilityState): void {
  state = next
  document.dispatchEvent(new Event('visibilitychange'))
}

let clock = 0
const N = (id: string, over: Record<string, unknown> = {}) => ({
  id, user_id: 'me', tenant_id: 't', title: `Titre ${id}`, message: null as string | null, type: 'MESSAGE', link: null as string | null, is_read: false,
  created_at: new Date(Date.UTC(2026, 11, 1, 0, 0, ++clock)).toISOString(), ...over,
})

class FakeRealtime {
  bells = new Set<() => void>()
  messages = new Set<(m: RealtimeMessage) => void>()
  onBell(cb: () => void) { this.bells.add(cb); return () => this.bells.delete(cb) }
  onMessage(cb: (m: RealtimeMessage) => void) { this.messages.add(cb); return () => this.messages.delete(cb) }
  docs = new Set<(doctype: string) => void>()
  onDocChanged(_doctypes: unknown, cb: (doctype: string) => void) { this.docs.add(cb); return () => this.docs.delete(cb) }
}

const q = (id: string) => document.querySelector<HTMLElement>(`[data-testid="${id}"]`)
const all = (id: string) => [...document.querySelectorAll<HTMLElement>(`[data-testid="${id}"]`)]

/** La cloche et ses alertes, comme `AppShell` et `App` les montent ; `server` est la liste que rend xauth. */
async function desk(first: ReturnType<typeof N>[], api: Record<string, unknown> = {}) {
  const server = { list: first }
  const realtime = new FakeRealtime()
  const auth = {
    notifications: vi.fn(async () => server.list.map((n) => ({ ...n }))),
    markNotificationRead: vi.fn(async (id: string) => { server.list = server.list.map((n) => (n.id === id ? { ...n, is_read: true } : n)) }),
    markAllNotificationsRead: vi.fn(async () => undefined),
    deleteNotification: vi.fn(async (id: string) => { server.list = server.list.filter((n) => n.id !== id) }),
  }
  let notify!: ReturnType<typeof useNotify>
  let store!: ReturnType<typeof useNotifications>
  const Root = defineComponent({
    setup() {
      notify = useNotify()
      store = useNotifications()
      return () => h('div', [h(Toast), h(NotificationsMenu), h(LiveAlerts)])
    },
  })
  const { w, router } = mountWith(Root, {}, api, undefined, { auth, realtime })
  await flushPromises()
  const bell = async () => {
    realtime.bells.forEach((cb) => cb())
    await flushPromises()
  }
  const arrive = async (...more: ReturnType<typeof N>[]) => {
    server.list = [...more, ...server.list]
    await bell()
  }
  const say = async (m: Partial<RealtimeMessage>) => {
    realtime.messages.forEach((cb) => cb({ scope: 'personal', type: 'message', text: 'Bonjour', data: {}, ...m }))
    await flushPromises()
  }
  return { w, router, auth, server, bell, arrive, say, notify, store }
}

describe('une notification qui arrive s’affiche à l’écran', () => {
  it('jamais celles déjà là à l’ouverture, une seule fois celle qui arrive, comme texte', async () => {
    const d = await desk([N('vieille')])
    expect(q('alert-bell')).toBeNull()
    await d.arrive(N('a', { title: 'Tom &amp; Jerry', message: '&lt;img src=x onerror=alert(1)&gt; relisez' }))
    const alert = q('alert-bell')!
    expect(alert.textContent).toContain('Tom & Jerry')
    expect(alert.textContent).toContain('<img src=x onerror=alert(1)> relisez')
    expect(alert.querySelector('img')).toBeNull()
    expect(document.querySelector('.live-alerts [autofocus]')).toBeNull() // une alerte ne prend pas le focus de ce qu'on fait
    expect(q('alert-open')).toBeNull() // elle ne mène nulle part : pas de bouton
    await d.bell()
    await d.bell()
    expect(toasts.summaries()).toEqual(['Tom & Jerry'])
  })

  it('« Ouvrir » mène au document et la marque lue ; un lien douteux n’a pas de bouton', async () => {
    const d = await desk([])
    await d.arrive(N('a', { link: 'javascript:alert(1)' }))
    expect(q('alert-open')).toBeNull()
    await d.arrive(N('b', { is_read: true, link: '#/app/Task/T-9' })) // déjà lue ailleurs : rien
    expect(toasts.summaries()).toEqual(['Titre a'])
    unmountAll()
    document.body.innerHTML = ''

    const e = await desk([])
    await e.arrive(N('c', { link: '#/app/Task/T-1' }))
    q('alert-open')!.click()
    await flushPromises()
    expect(e.auth.markNotificationRead).toHaveBeenCalledWith('c')
    expect(e.router.currentRoute.value.fullPath).toBe('/app/Task/T-1')
    expect(e.store.unread).toBe(0)
    await vi.waitFor(() => expect(q('alert-bell')).toBeNull())
  })

  it('plusieurs d’un coup, ou coup sur coup : une seule alerte, qui compte', async () => {
    const d = await desk([])
    await d.arrive(N('a'), N('b'), N('c'))
    expect(toasts.summaries()).toEqual(['3 nouvelles notifications'])
    await d.arrive(N('d'))
    expect(toasts.summaries().at(-1)).toBe('4 nouvelles notifications')
    await vi.waitFor(() => expect(all('alert-bell')).toHaveLength(1))
    q('alert-open')!.click() // « Voir » ouvre la cloche
    await vi.waitFor(() => expect(all('notification')).toHaveLength(4))
  })

  it('la relecture de chaque minute suit la même règle, sans xpulse', async () => {
    vi.useFakeTimers()
    try {
      const server = [N('vieille')]
      mountWith(defineComponent({ render: () => [h(NotificationsMenu), h(LiveAlerts)] }), {}, {}, undefined, { auth: { notifications: async () => [...server] } })
      await vi.advanceTimersByTimeAsync(10)
      server.unshift(N('neuve'))
      await vi.advanceTimersByTimeAsync(60_000)
      expect(toasts.summaries()).toEqual(['Titre neuve'])
      await vi.advanceTimersByTimeAsync(60_000)
      expect(toasts.summaries()).toEqual(['Titre neuve'])
    } finally {
      unmountAll()
      vi.useRealTimers()
    }
  })

  it('une vieille notification qui remonte dans la page quand on en supprime une n’est pas une nouvelle', async () => {
    const old = N('remonte')
    const full = Array.from({ length: 30 }, (_, i) => N(`n${i}`)).reverse()
    const d = await desk(full)
    d.server.list = [...full.slice(1), old]
    await d.bell()
    expect(toasts.summaries()).toEqual([])
    await d.arrive(N('neuve'))
    expect(toasts.summaries()).toEqual(['Titre neuve'])
  })

  it('un signal reçu pendant une lecture la fait relire : ce qu’elle a manqué arrive quand même', async () => {
    const d = await desk([])
    let release!: () => void
    d.auth.notifications.mockImplementationOnce(() => new Promise((r) => (release = () => r([]))))
    void d.store.refresh()
    d.server.list = [N('a')]
    await d.bell()
    release()
    await flushPromises()
    expect(toasts.summaries()).toEqual(['Titre a'])
  })

  it('la session suivante ne reçoit pas comme nouvelles les notifications qu’elle avait déjà, ni la réponse de la précédente', async () => {
    const d = await desk([])
    let release!: () => void
    d.auth.notifications.mockImplementationOnce(() => new Promise((r) => (release = () => r([N('de l’autre')]))))
    void d.store.refresh()
    d.store.reset()
    release()
    await flushPromises()
    expect(d.store.items).toEqual([])
    d.server.list = [N('à elle')]
    await d.store.refresh()
    expect(d.store.items).toHaveLength(1)
    expect(toasts.summaries()).toEqual([])
  })

  it('la cloche ouverte montre déjà la liste : pas d’alerte par-dessus', async () => {
    const d = await desk([])
    await d.w.find('[data-testid="notifications-open"]').trigger('click')
    await flushPromises()
    await d.arrive(N('a'))
    expect(all('notification')).toHaveLength(1)
    expect(toasts.summaries()).toEqual([])
  })

  it('un onglet caché garde l’alerte pour le retour', async () => {
    const d = await desk([])
    visibility('hidden')
    await d.arrive(N('a'))
    await d.arrive(N('b'))
    expect(toasts.summaries()).toEqual([])
    visibility('visible')
    expect(toasts.summaries()).toEqual(['2 nouvelles notifications'])
  })

  it('ce qui arrive onglet caché attend, même si une alerte déjà à l’écran expire entre-temps', async () => {
    vi.useFakeTimers()
    try {
      const realtime = new FakeRealtime()
      let list = [N('a')]
      let started = false
      const auth = { notifications: async () => (started ? [...list] : []) }
      mountWith(defineComponent({ render: () => h('div', [h(NotificationsMenu), h(LiveAlerts)]) }), {}, {}, undefined, { auth, realtime })
      await vi.advanceTimersByTimeAsync(10)
      started = true
      const say = (text: string) => realtime.messages.forEach((cb) => cb({ scope: 'personal', type: 'message', text, data: {} }))
      const bell = async () => {
        realtime.bells.forEach((cb) => cb())
        await vi.advanceTimersByTimeAsync(5)
      }
      say('premier')
      await bell()
      visibility('hidden')
      say('deuxième')
      list = [N('b'), ...list]
      await bell()
      await vi.advanceTimersByTimeAsync(30_000)
      expect(q('alert-message')).toBeNull()
      visibility('visible')
      await vi.advanceTimersByTimeAsync(5)
      expect(q('alert-message')!.textContent).toContain('deuxième')
      expect(q('alert-message')!.textContent).not.toContain('premier') // celui-là a été montré
      expect(q('alert-bell')!.textContent).toContain('Titre b')
    } finally {
      unmountAll()
      vi.useRealTimers()
    }
  })

  it('l’heure de la cloche : xauth l’écrit en UTC sans fuseau', async () => {
    const d = await desk([N('a', { created_at: new Date().toISOString().slice(0, 23) })])
    await d.w.find('[data-testid="notifications-open"]').trigger('click')
    await vi.waitFor(() => expect(all('notification')).toHaveLength(1))
    expect(q('notification')!.querySelector('time')!.textContent).toBe('à l’instant')
  })

  it('une erreur en cours de lecture reste à l’écran, et enregistrer n’efface pas ce qui vient d’arriver', async () => {
    const d = await desk([])
    d.notify.fail('Solde insuffisant')
    await flushPromises()
    await d.arrive(N('a'))
    expect(document.body.textContent).toContain('Solde insuffisant')
    expect(q('alert-bell')).not.toBeNull()
    d.notify.success('Document enregistré')
    await vi.waitFor(() => expect(document.body.textContent).not.toContain('Solde insuffisant'))
    expect(document.body.textContent).toContain('Document enregistré')
    expect(q('alert-bell')).not.toBeNull()
  })
})

describe('un message d’xpulse sans type s’affiche à l’écran', () => {
  it('personnel ou de l’organisation ; un message typé ou sans texte reste aux extensions', async () => {
    const d = await desk([])
    await d.say({ type: 'whatsapp.received', text: 'pour une extension' })
    await d.say({ text: null })
    await d.say({ text: '   ' })
    expect(q('alert-message')).toBeNull()
    await d.say({ text: 'La caisse ferme <b>à 18 h</b>', scope: 'organisation' })
    expect(q('alert-message')!.textContent).toContain('Message à toute l’organisation')
    expect(q('alert-message')!.textContent).toContain('La caisse ferme <b>à 18 h</b>')
    expect(q('alert-message')!.querySelector('b')).toBeNull()
  })

  it('plusieurs se lisent ensemble : le texte n’est écrit nulle part ailleurs', async () => {
    const d = await desk([])
    for (const text of ['un', 'deux', 'trois', 'quatre']) await d.say({ text })
    expect(toasts.summaries().at(-1)).toBe('4 nouveaux messages')
    await vi.waitFor(() => expect(all('alert-message')).toHaveLength(1))
    expect(q('alert-message')!.textContent).toContain('deux\ntrois\nquatre')
  })
})

const CARO = { id: 'u-caro', email: 'caro@acme.test', name: 'caro@acme.test' }
const BOB = { id: 'u-bob', email: 'bob@acme.test', name: 'bob@acme.test' }
type W = ReturnType<typeof mountWith>['w']
const pick = async (w: W, ...people: unknown[]) => {
  w.findComponent(AutoComplete).vm.$emit('update:modelValue', people)
  await flushPromises()
}
const fill = async (id: string, value: string) => {
  const el = q(id) as HTMLInputElement
  el.value = value
  el.dispatchEvent(new Event('input'))
  await flushPromises()
}
const press = async (id: string) => {
  q(id)!.click()
  await flushPromises()
}

describe('écrire à quelqu’un', () => {
  it('le client d’API parle aux routes du contrat', async () => {
    const request = vi.fn(async (_req: { method: string; url: string; body?: unknown }) => ({ status: 200, json: { sent: 1 } }))
    const api = new ApiClient({ request } as never, () => ({ baseUrl: '/app/xcore-doctype', token: 'k', tenant: 't' }))
    expect(await api.notify({ users: ['u-bob'], message: 'Salut' })).toEqual({ sent: 1 })
    await api.notificationChoices()
    expect(request.mock.calls[0]![0].body).toEqual({ users: ['u-bob'], message: 'Salut' })
    expect(request.mock.calls.map(([r]) => `${r.method} ${r.url}`)).toEqual(['POST /app/xcore-doctype/notify', 'GET /app/xcore-doctype/notification-choices'])
  })

  it('depuis la cloche, seulement à qui peut écrire sans citer de document', async () => {
    const no = await desk([], { notificationChoices: async () => ({ channels: [], email: { available: false, reason: null }, desk_url: false, can_message: false }) })
    await no.w.find('[data-testid="notifications-open"]').trigger('click')
    await flushPromises()
    expect(q('notifications-write')).toBeNull()
    unmountAll()
    document.body.innerHTML = ''

    const notificationChoices = vi.fn(async () => ({ channels: [], email: { available: false, reason: null }, desk_url: false, can_message: true }))
    const d = await desk([], { notificationChoices })
    expect(notificationChoices).not.toHaveBeenCalled() // pas à chaque page : à l'ouverture de la cloche
    await d.w.find('[data-testid="notifications-open"]').trigger('click')
    await flushPromises()
    await press('notifications-write')
    await vi.waitFor(() => expect(q('message-dialog')).not.toBeNull())
    expect(q('message-about')).toBeNull()
    expect(notificationChoices).toHaveBeenCalledTimes(1)
  })

  it('sans document : cherche les membres, envoie, et dit combien ont été prévenus', async () => {
    const api = { people: vi.fn(async () => [BOB, CARO]), notify: vi.fn(async () => ({ sent: 2 })) }
    const { w } = mountWith(MessageDialog, { visible: true }, api)
    await flushPromises()
    const field = w.findComponent(AutoComplete)
    expect(document.getElementById('message-people')!.hasAttribute('autofocus')).toBe(true) // la fenêtre s'ouvre sur le premier champ, pas sur sa croix
    field.vm.$emit('complete', { query: 'a' })
    await flushPromises()
    expect(api.people).toHaveBeenCalledWith('Notification Rule', 'a')
    expect((field.props('suggestions') as typeof BOB[]).map((p) => p.id)).toEqual(['u-bob', 'u-caro'])
    await pick(w, BOB, CARO)
    await fill('message-text', '  Réunion à 15 h  ')
    await press('message-send')
    expect(api.notify).toHaveBeenCalledWith({ users: ['u-bob', 'u-caro'], message: 'Réunion à 15 h' })
    expect(toasts.summaries()).toEqual(['2 personnes prévenues'])
    expect(w.emitted('update:visible')).toEqual([[false]])
  })

  it('moins de monde que demandé se dit', async () => {
    const { w } = mountWith(MessageDialog, { visible: true }, { notify: async () => ({ sent: 1 }) })
    await flushPromises()
    await pick(w, BOB, CARO)
    await fill('message-text', 'x')
    await press('message-send')
    expect(toasts.summaries()).toEqual(['1 personne prévenue sur 2'])
  })

  it('un échec garde la saisie et dit la raison du serveur', async () => {
    const notify = vi.fn(async () => { throw new ApiError(502, 'notification_not_sent', 'La cloche n’a pas sonné') })
    const { w } = mountWith(MessageDialog, { visible: true }, { notify })
    await flushPromises()
    await pick(w, BOB)
    await fill('message-title', 'Urgent')
    await fill('message-text', 'Rappelle-moi')
    await press('message-send')
    expect(q('message-problem')!.textContent).toContain('La cloche n’a pas sonné')
    expect(w.emitted('update:visible')).toBeUndefined()
    expect((q('message-text') as HTMLTextAreaElement).value).toBe('Rappelle-moi')
    await press('message-send')
    expect(notify).toHaveBeenLastCalledWith({ users: ['u-bob'], message: 'Rappelle-moi', title: 'Urgent' })
    expect(toasts.summaries()).toEqual([])
  })

  it('sans personne, sans texte, ou avec un nom tapé et pas choisi : rien ne part ; une adresse entière compte', async () => {
    const notify = vi.fn(async () => ({ sent: 1 }))
    const { w } = mountWith(MessageDialog, { visible: true }, { notify, people: async () => { throw new Error('réseau') } })
    await flushPromises()
    await press('message-send')
    expect(q('message-problem')!.textContent).toContain('au moins une personne')
    const typed = document.getElementById('message-people') as HTMLInputElement
    await pick(w, BOB)
    typed.value = 'caro'
    await fill('message-text', 'Salut')
    await press('message-send')
    expect(q('message-problem')!.textContent).toContain('« caro » n’est pas choisi')
    expect(notify).not.toHaveBeenCalled()
    // L'annuaire ne répond pas : l'adresse tapée en entier est proposée, et prise même sans passer par la liste.
    w.findComponent(AutoComplete).vm.$emit('complete', { query: 'caro@acme.test' })
    await flushPromises()
    expect((w.findComponent(AutoComplete).props('suggestions') as typeof BOB[]).map((p) => p.id)).toEqual(['caro@acme.test'])
    typed.value = 'caro@acme.test'
    await press('message-send')
    expect(notify).toHaveBeenCalledWith({ users: ['u-bob', 'caro@acme.test'], message: 'Salut' })
  })

  it('depuis une fiche enregistrée : le document est cité et lié, les membres sont ceux qu’on peut citer', async () => {
    const api = {
      get: async () => doc('T-1', { title: 'Peindre' }), doctypes: async () => [], list: async () => page([]), search: async () => [],
      history: async () => ({ items: [], total: 0, limit: 20, offset: 0 }), users: async () => ({}),
      mentionable: vi.fn(async () => ({ items: [CARO], directory: true })), notify: vi.fn(async () => ({ sent: 1 })),
    }
    const { w } = mountWith(FormView, { doctype: 'Task', name: 'T-1' }, api)
    await flushPromises()
    await openMore(w)
    menuItem('notify-someone')!.click()
    await flushPromises()
    expect(q('message-about')!.textContent).toContain('Tâche T-1')
    const dialog = w.findComponent(MessageDialog)
    dialog.findComponent(AutoComplete).vm.$emit('complete', { query: 'ca' })
    await flushPromises()
    expect(api.mentionable).toHaveBeenCalledWith('Task', 'T-1', 'ca')
    dialog.findComponent(AutoComplete).vm.$emit('update:modelValue', [CARO])
    await fill('message-text', 'À relire')
    await press('message-send')
    expect(api.notify).toHaveBeenCalledWith({ users: ['u-caro'], message: 'À relire', doctype: 'Task', name: 'T-1' })
  })

  it('la fenêtre reste ouverte quand le document est enregistré par quelqu’un d’autre, et se ferme quand la fiche en montre un autre', async () => {
    const realtime = new FakeRealtime()
    let version = 1
    const api = {
      get: vi.fn(async (_d: string, name: string) => doc(name, { title: 'Peindre' }, { version })), doctypes: async () => [], list: async () => page([]), search: async () => [],
      history: async () => ({ items: [], total: 0, limit: 20, offset: 0 }), users: async () => ({}), mentionable: async () => ({ items: [], directory: true }),
    }
    const { w } = mountWith(FormView, { doctype: 'Task', name: 'T-1' }, api, undefined, { realtime })
    await flushPromises()
    await openMore(w)
    menuItem('notify-someone')!.click()
    await flushPromises()
    await fill('message-text', 'Un long message')
    version = 2
    realtime.docs.forEach((cb) => cb('Task'))
    await vi.waitFor(() => expect(w.find('[data-testid="form-footer"]').text()).toContain('version 2'))
    expect(w.findComponent(MessageDialog).props('visible')).toBe(true)
    expect((q('message-text') as HTMLTextAreaElement).value).toBe('Un long message')
    await w.setProps({ name: 'T-2' })
    await flushPromises()
    expect(w.findComponent(MessageDialog).props()).toMatchObject({ visible: false, name: 'T-2' })
  })

  it('un document pas encore créé n’a personne à prévenir', async () => {
    const { w } = mountWith(FormView, { doctype: 'Task', name: null }, { doctypes: async () => [], list: async () => page([]), search: async () => [] })
    await flushPromises()
    if (w.find('[data-testid="more-actions"]').exists()) await openMore(w)
    expect(menuItem('notify-someone')).toBeNull()
  })
})
