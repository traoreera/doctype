/**
 * Les étapes qui restent APRÈS un fournisseur externe ou un code de double authentification, avec les vrais écrans et la vraie garde du
 * routeur : c'est entre les deux que ces parcours s'arrêtaient (un écran sans suite, ou la garde qui renvoie à la connexion).
 */
import { flushPromises, mount, type VueWrapper } from '@vue/test-utils'
import { createPinia } from 'pinia'
import PrimeVue from 'primevue/config'
import ToastService from 'primevue/toastservice'
import { afterEach, beforeEach, describe, expect, it } from 'vitest'
import { t } from '@/i18n'
import { SERVICES } from '@/lib/services'
import type { HttpRequest, Transport } from '@/lib/transport'
import { createDeskRouter } from '@/router'
import LoginView from '@/views/LoginView.vue'
import OAuthCallbackView from '@/views/OAuthCallbackView.vue'

const jwt = (claims: Record<string, unknown>) => `${btoa(JSON.stringify({ exp: Math.floor(Date.now() / 1000) + 3600, ...claims })).replace(/=+$/, '')}.sig`
const INVITE = '31ba29fc-3224-487b-bc8b-9833598ae311'
const TENANTS = btoa(JSON.stringify([{ id: 'a', name: 'Acme' }, { id: 'b', name: 'Beta' }]))

let w: VueWrapper | null = null
beforeEach(() => {
  sessionStorage.clear()
  localStorage.clear()
})
afterEach(() => {
  w?.unmount()
  w = null
  document.body.innerHTML = ''
})

/** Un écran monté à son adresse, face à un xauth qui répond par la fin de l'URL. */
async function open(view: unknown, at: { path: string; query: Record<string, string> }, replies: Record<string, unknown> = {}) {
  const sent: HttpRequest[] = []
  const transport: Transport = {
    async request(req) {
      sent.push(req)
      const key = Object.keys(replies).find((k) => req.url.endsWith(k))
      return key ? { status: 200, json: replies[key] } : { status: 404, json: {} }
    },
  }
  const pinia = createPinia()
  const provide = { [SERVICES as symbol]: { transport, config: { baseUrl: '/app/xcore-doctype', loginUrl: '/app/auth/login' }, api: {}, auth: null } }
  const router = createDeskRouter(pinia)
  // La garde du routeur lit la session avant qu'un écran existe : une première application fournit ses services au magasin.
  mount({ render: () => null }, { global: { plugins: [pinia], provide } })
  await router.push(at)
  w = mount(view as never, { attachTo: document.body, global: { plugins: [PrimeVue, ToastService, pinia, router], provide } }) as unknown as VueWrapper
  await settle()
  return { w, router, sent, route: () => router.currentRoute.value }
}

/** Les pages du routeur se chargent à la demande : la navigation prend plus d'un tour. */
async function settle(): Promise<void> {
  for (let i = 0; i < 5; i++) {
    await flushPromises()
    await new Promise((r) => setTimeout(r, 10))
  }
}

/** La page d'arrivée est importée au premier passage : sur une machine chargée, cela dépasse la seconde que `poll` accorde d'office. */
const lands = (route: () => { name?: unknown }, name: string) => expect.poll(() => route().name, { timeout: 15_000 }).toBe(name)

/** Un retour du fournisseur pour une connexion partie de cet onglet. */
const back = (query: Record<string, string>) => {
  sessionStorage.setItem('xdt.desk.oauth', 'n0nce')
  return { path: '/oauth', query: { app_state: 'n0nce', ...query } }
}

describe('le retour d’un fournisseur externe', () => {
  it('un compte neuf, sans organisation, arrive sur « créer ou rejoindre » (la garde le laisse passer)', async () => {
    const { route } = await open(OAuthCallbackView, back({ access_token: jwt({ sub: 'awa' }), refresh_token: 'R0', onboarding: 'true' }))
    await lands(route, 'onboarding')
  })

  it('plusieurs organisations ET double authentification : après le choix, le code est demandé', async () => {
    const page = await open(OAuthCallbackView, back({ tenants: TENANTS, refresh_token: 'R0', access_token: '' }), {
      '/select-tenant': { access_token: '', refresh_token: '', mfa_required: true, mfa_token: 'défi', tenant_id: 'a' },
    })
    page.w.findComponent({ name: 'Select' }).vm.$emit('update:modelValue', 'a')
    await flushPromises()
    await page.w.find('button').trigger('click')
    await lands(page.route, 'login')
    expect(page.w.text()).not.toContain(t.login.refused)
  })

  it('renoncer chez le fournisseur se dit calmement, avec un chemin pour recommencer', async () => {
    const page = await open(OAuthCallbackView, back({ error: 'oauth_cancelled' }))
    expect(page.w.find('[data-testid="oauth-error"]').text()).toBe(t.login.oauthCancelled)
    expect(page.w.find('a').attributes('href')).toContain('/login')
  })
})

describe('double authentification d’un compte sans organisation', () => {
  async function pass(query: Record<string, string> = {}, join: Record<string, unknown> = {}) {
    const page = await open(LoginView, { path: '/login', query }, {
      '/oauth/providers': { providers: [] },
      '/login': { access_token: '', refresh_token: '', mfa_required: true, mfa_token: 'défi' },
      '/auth/verify-mfa': { access_token: jwt({ sub: 'awa' }), refresh_token: 'R1', tenant_id: null, onboarding_required: true },
      '/setup/join': join,
    })
    await page.w.find('#login-email').setValue('awa@acme.test')
    await page.w.find('#login-password').setValue('Secret-Passw0rd1')
    await page.w.find('form').trigger('submit')
    await flushPromises()
    await page.w.find('#login-mfa').setValue('123456')
    await page.w.find('form').trigger('submit')
    await settle()
    return page
  }

  it('le code passé, il reste à créer ou à rejoindre une organisation', async () => {
    const { route } = await pass()
    await lands(route, 'onboarding')
  })

  it('arrivé par un lien d’invitation, il rejoint l’organisation qui l’invite', async () => {
    const { route, sent } = await pass({ next: `/invite?token=${INVITE}` }, { access_token: jwt({ sub: 'awa', tenant_id: 'a' }), refresh_token: 'R2' })
    await lands(route, 'home')
    expect(sent.find((r) => r.url.endsWith('/setup/join'))?.body).toEqual({ refresh_token: 'R1', invite_token: INVITE })
  })

  it('invitation refusée : le refus s’affiche, et l’écran ne redemande pas un code déjà servi', async () => {
    const { w: page } = await pass({ next: `/invite?token=${INVITE}` })
    expect(page.find('[data-testid="login-error"]').text()).toBe(t.login.refused)
    expect(page.find('#login-mfa').exists()).toBe(false)
  })
})
