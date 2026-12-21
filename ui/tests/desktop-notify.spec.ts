import { flushPromises, mount } from '@vue/test-utils'
import { createPinia } from 'pinia'
import PrimeVue from 'primevue/config'
import ToastService from 'primevue/toastservice'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { createMemoryHistory, createRouter } from 'vue-router'
import NotificationsMenu from '@/components/NotificationsMenu.vue'
import type { DeskHost } from '@/lib/host'
import { SERVICES } from '@/lib/services'
import type { AuthNotification } from '@/lib/xauth'

/**
 * La notification NATIVE du bureau (`host.notify`, `docs/desktop.md`) : une nouvelle non lue, apprise pendant que le
 * Desk tourne, part au système — jamais celles déjà là au démarrage, jamais quand la fenêtre a le focus, jamais une
 * déjà lue. Le navigateur n'a pas `notify` : rien ne part, la cloche suffit.
 */

const N = (id: string, over: Partial<AuthNotification> = {}): AuthNotification => ({
  id,
  user_id: 'u-1',
  tenant_id: 't-1',
  title: `Titre ${id}`,
  message: `Corps ${id}`,
  type: 'info',
  link: null,
  is_read: false,
  created_at: new Date().toISOString(),
  ...over,
})

afterEach(() => {
  document.body.innerHTML = ''
  vi.restoreAllMocks()
})
beforeEach(() => {
  vi.spyOn(document, 'hasFocus').mockReturnValue(false)
})

function setup(list: AuthNotification[], host?: Partial<DeskHost>) {
  let bell: (() => void) | null = null
  const notify = vi.fn(async () => {})
  const auth = { notifications: vi.fn(async () => list) }
  const realtime = { onBell: (cb: () => void) => ((bell = cb), () => {}) }
  const deskHost = {
    kind: 'desktop',
    notify,
    openExternal: async () => {},
    leave: async () => {},
    openWindow: async () => {},
    session: { get: () => null, set: () => {} },
    flow: { get: () => null, set: () => {} },
    unavailable: {},
    oauth: { redirect: null, strict: false },
    saveBytes: async () => 'saved' as const,
    saveText: async () => 'saved' as const,
    saveUrl: async () => 'saved' as const,
    ...host,
  } as unknown as DeskHost
  const router = createRouter({
    history: createMemoryHistory(),
    routes: [{ path: '/', name: 'home', component: { render: () => null } }],
  })
  const w = mount(NotificationsMenu, {
    attachTo: document.body,
    global: {
      plugins: [PrimeVue, ToastService, createPinia(), router],
      provide: {
        [SERVICES as symbol]: {
          transport: {},
          config: { baseUrl: '/app/xcore-doctype', loginUrl: '/app/auth/login' },
          api: {},
          auth,
          realtime,
          host: deskHost,
        },
      },
    },
  })
  return { w, notify, auth, bell: () => bell?.() }
}

describe('notification native du bureau', () => {
  it('une nouvelle non lue apprise en cours de route part au système, une fois', async () => {
    const list = [N('a')]
    const { notify, auth, bell } = setup(list)
    await flushPromises()
    expect(notify).not.toHaveBeenCalled() // « a » était déjà là au démarrage : semée, pas notifiée

    list.push(N('b'))
    bell()
    await flushPromises()
    expect(auth.notifications).toHaveBeenCalledTimes(2)
    expect(notify).toHaveBeenCalledTimes(1)
    expect(notify).toHaveBeenCalledWith({ title: 'Titre b', body: 'Corps b', key: 'b' })

    bell() // le même événement relu : « b » est déjà connue, rien ne repart
    await flushPromises()
    expect(notify).toHaveBeenCalledTimes(1)
  })

  it('les textes du serveur sont dééchappés avant de partir', async () => {
    const list = [N('a')]
    const { notify, bell } = setup(list)
    await flushPromises()
    list.push(N('b', { title: 'Tom &amp; Jerry', message: 'Chat &amp; souris' }))
    bell()
    await flushPromises()
    expect(notify).toHaveBeenCalledWith({ title: 'Tom & Jerry', body: 'Chat & souris', key: 'b' })
  })

  it('fenêtre avec le focus : la cloche suffit, rien ne part au système', async () => {
    vi.spyOn(document, 'hasFocus').mockReturnValue(true)
    const list = [N('a')]
    const { notify, bell } = setup(list)
    await flushPromises()
    list.push(N('b'))
    bell()
    await flushPromises()
    expect(notify).not.toHaveBeenCalled()
  })

  it('une notification déjà lue ne part pas', async () => {
    const list = [N('a')]
    const { notify, bell } = setup(list)
    await flushPromises()
    list.push(N('b', { is_read: true }))
    bell()
    await flushPromises()
    expect(notify).not.toHaveBeenCalled()
  })

  it('le lien de la notification est transmis pour être suivi au clic', async () => {
    const list = [N('a')]
    const { notify, bell } = setup(list)
    await flushPromises()
    list.push(N('b', { link: '#/Sales%20Invoice/FA-0001' }))
    bell()
    await flushPromises()
    expect(notify).toHaveBeenCalledWith({ title: 'Titre b', body: 'Corps b', key: 'b', link: '#/Sales%20Invoice/FA-0001' })
  })

  it('un hôte sans `notify` (navigateur) : rien ne part, rien ne casse', async () => {
    const list = [N('a')]
    const { auth, bell } = setup(list, { notify: undefined })
    await flushPromises()
    list.push(N('b'))
    bell()
    await flushPromises()
    expect(auth.notifications).toHaveBeenCalledTimes(2)
  })
})
