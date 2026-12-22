import { createPinia } from 'pinia'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { createApp } from 'vue'
import { t } from '@/i18n'
import { browserHost, type ManagedLogin, type ManagedSession, type ManagedState } from '@/lib/host'
import { SERVICES } from '@/lib/services'
import type { HttpRequest, Transport } from '@/lib/transport'
import { createDeskRouter } from '@/router'
import { useSession } from '@/stores/session'

/**
 * Le parcours de connexion quand l'HÔTE tient la session (bureau : trousseau de l'OS, traoreera/doctype#73).
 *
 * Ce que ces tests défendent : la page ne détient AUCUN jeton — ni à la connexion, ni entre deux étapes, ni après un
 * renouvellement —, et pourtant chaque parcours d'xauth aboutit : organisation à choisir, double authentification,
 * compte sans organisation, renouvellement, déconnexion. Le corps que l'hôte rend porte l'étape suivante sans porter
 * de jeton ; c'est lui qui dit si la session s'est ouverte.
 *
 * Et rien ne part par le réseau de la PAGE sur ces chemins : si une requête d'authentification passait encore par le
 * transport, le jeton y serait — c'est exactement ce qu'on a voulu supprimer.
 */
const b64 = (o: unknown) => btoa(JSON.stringify(o)).replace(/\+/g, '-').replace(/\//g, '_').replace(/=+$/, '')
const future = () => Math.floor(Date.now() / 1000) + 3600
const claimsOf = (extra: Record<string, unknown> = {}) => ({ sub: 'alice', tenant_id: 'acme', exp: future(), ...extra })

/** Un hôte de bureau : il répond ce qu'on lui dit, et retient ce qu'on lui a demandé. */
function fakeHost(script: { login?: ManagedLogin; steps?: Record<string, ManagedLogin>; refreshed?: ManagedState; callback?: ManagedLogin; state?: () => Promise<ManagedState> } = {}) {
  const closed: ManagedState = { authenticated: false, claims: null, persistent: true, renewable: false }
  const asked: string[] = []
  let current: ManagedState = closed
  const managed: ManagedSession = {
    state: vi.fn(async () => script.state ? script.state() : current),
    login: vi.fn(async (url: string) => {
      asked.push(`login ${url}`)
      const reply = script.login ?? { status: 200, body: {}, state: closed }
      current = reply.state
      return reply
    }),
    step: vi.fn(async (action: string) => {
      asked.push(`step ${action}`)
      const reply = script.steps?.[action] ?? { status: 200, body: {}, state: closed }
      current = reply.state
      return reply
    }),
    adoptCallback: vi.fn(async () => {
      asked.push('adoptCallback')
      // Le retour ne se reprend qu'une fois, comme dans le processus.
      const reply = script.callback
      if (!reply) throw new Error('aucun retour en attente')
      script.callback = undefined
      current = reply.state
      return reply
    }),
    refresh: vi.fn(async () => {
      asked.push('refresh')
      current = script.refreshed ?? closed
      return current
    }),
    forget: vi.fn(async () => {
      asked.push('forget')
      current = closed
      return current
    }),
  }
  return { ...browserHost(), kind: 'desktop' as const, oauth: { redirect: 'erp://oauth-callback' }, managed, asked }
}

const opened = (extra: Record<string, unknown> = {}): ManagedState => ({ authenticated: true, claims: claimsOf(extra), persistent: true, renewable: true })

function setup(host: ReturnType<typeof fakeHost>) {
  const sent: HttpRequest[] = []
  const transport: Transport = { async request(req) { sent.push(req); return { status: 200, json: {} } } }
  const app = createApp({})
  const pinia = createPinia()
  app.use(pinia)
  app.provide(SERVICES, { transport, config: { baseUrl: '/api', loginUrl: '/app/auth/login' }, api: {} as never, host })
  return { session: app.runWithContext(() => useSession(pinia)), sent, host, pinia }
}

beforeEach(() => sessionStorage.clear())

describe('la page ne détient aucun jeton', () => {
  it('attend la restauration du coffre avant de rediriger une route privée vers la connexion', async () => {
    let restore!: (state: ManagedState) => void
    const host = fakeHost({ state: () => new Promise((resolve) => { restore = resolve }) })
    const { session, pinia } = setup(host)
    session.start()
    const router = createDeskRouter(pinia)
    const navigation = router.push('/app/Invoice')
    await new Promise((resolve) => setTimeout(resolve, 0))
    expect(router.currentRoute.value.name).not.toBe('login')
    restore(opened())
    await navigation
    expect(router.currentRoute.value.name).toBe('list')
  })

  it('une connexion aboutie donne les claims, et AUCUN jeton n’entre dans le magasin', async () => {
    const host = fakeHost({ login: { status: 200, body: {}, state: opened({ email: 'alice@example.fr' }) } })
    const { session, sent } = setup(host)
    expect(await session.login('alice@example.fr', 'secret')).toEqual({ status: 'ok' })
    expect(session.authenticated).toBe(true)
    expect(session.user).toBe('alice@example.fr')
    expect(session.tenant).toBe('acme')
    expect(session.token).toBeNull()
    expect(session.refreshToken).toBeNull()
    // Rien n'est passé par le réseau de la page : le jeton y aurait voyagé.
    expect(sent).toEqual([])
    expect(sessionStorage.length).toBe(0)
  })

  it('plusieurs organisations : la page choisit, le processus met le jeton', async () => {
    const host = fakeHost({
      login: { status: 200, body: { tenants: [{ id: 'acme', name: 'Acme' }, { id: 'globex' }] }, state: { authenticated: false, claims: null, persistent: true, renewable: false } },
      steps: { 'select-tenant': { status: 200, body: {}, state: opened() } },
    })
    const { session } = setup(host)
    const out = await session.login('alice@example.fr', 'secret')
    expect(out).toEqual({ status: 'tenant', tenants: [{ id: 'acme', name: 'Acme' }, { id: 'globex', name: null }] })
    expect(session.authenticated).toBe(false)
    expect(await session.selectTenant('acme')).toEqual({ status: 'ok' })
    expect(session.authenticated).toBe(true)
    expect(host.asked).toEqual(['login /app/auth/login', 'step select-tenant'])
  })

  it('double authentification : le défi reste dans le processus', async () => {
    const host = fakeHost({
      login: { status: 200, body: { mfa_required: true }, state: { authenticated: false, claims: null, persistent: true, renewable: false } },
      steps: { 'verify-mfa': { status: 200, body: {}, state: opened() } },
    })
    const { session } = setup(host)
    expect(await session.login('alice@example.fr', 'secret')).toEqual({ status: 'mfa' })
    expect(session.mfaToken).toBe('host') // un marqueur d'écran, pas un secret
    expect(await session.verifyMfa('123456')).toEqual({ status: 'ok' })
    expect(session.authenticated).toBe(true)
  })

  it('double authentification sans organisation : le code passé, il reste à en créer ou en rejoindre une', async () => {
    const host = fakeHost({
      login: { status: 200, body: { mfa_required: true }, state: { authenticated: false, claims: null, persistent: true, renewable: false } },
      steps: { 'verify-mfa': { status: 200, body: { onboarding_required: true }, state: opened({ tenant_id: undefined }) } },
    })
    const { session } = setup(host)
    expect(await session.login('alice@example.fr', 'secret')).toEqual({ status: 'mfa' })
    expect(await session.verifyMfa('123456')).toEqual({ status: 'onboarding' })
  })

  it('compte sans organisation : le parcours continue jusqu’à en rejoindre une', async () => {
    const host = fakeHost({
      login: { status: 200, body: { onboarding_required: true }, state: opened({ tenant_id: undefined }) },
      steps: { 'setup-join': { status: 200, body: {}, state: opened() } },
    })
    const { session } = setup(host)
    expect(await session.login('alice@example.fr', 'secret')).toEqual({ status: 'onboarding' })
    expect(await session.setupJoin('inv-1')).toEqual({ status: 'ok' })
    expect(host.asked).toContain('step setup-join')
  })

  it('un refus garde le message et n’ouvre rien', async () => {
    const host = fakeHost({ login: { status: 401, body: {}, state: { authenticated: false, claims: null, persistent: true, renewable: false } } })
    const { session } = setup(host)
    const out = await session.login('alice@example.fr', 'faux')
    expect(out.status).toBe('error')
    expect(session.authenticated).toBe(false)
  })
})

describe('renouveler et quitter passent aussi par l’hôte', () => {
  it('le renouvellement demande l’hôte, pas le réseau de la page', async () => {
    const host = fakeHost({ login: { status: 200, body: {}, state: opened() }, refreshed: opened({ sub: 'alice2' }) })
    const { session, sent } = setup(host)
    await session.login('alice@example.fr', 'secret')
    expect(await session.refresh()).toBe('ok')
    expect(session.claims?.sub).toBe('alice2')
    expect(sent).toEqual([])
  })

  it('une session que le serveur ne renouvelle pas ne demande rien', async () => {
    const host = fakeHost({ login: { status: 200, body: {}, state: { authenticated: true, claims: claimsOf(), persistent: true, renewable: false } } })
    const { session } = setup(host)
    await session.login('alice@example.fr', 'secret')
    expect(await session.refresh()).toBe('none')
    expect(host.asked).not.toContain('refresh')
  })

  it('la déconnexion fait oublier l’hôte : c’est lui qui révoque, seul à avoir le jeton', async () => {
    const host = fakeHost({ login: { status: 200, body: {}, state: opened() } })
    const { session, sent } = setup(host)
    await session.login('alice@example.fr', 'secret')
    session.logout()
    await Promise.resolve()
    await Promise.resolve()
    expect(host.asked).toContain('forget')
    expect(sent).toEqual([]) // aucune révocation depuis la page : elle n'a pas le jeton à envoyer
    expect(session.authenticated).toBe(false)
  })

  it('sans trousseau, la session est annoncée comme non gardée', async () => {
    const host = fakeHost({ login: { status: 200, body: {}, state: { ...opened(), persistent: false } } })
    const { session } = setup(host)
    await session.login('alice@example.fr', 'secret')
    expect(session.persistent).toBe(false)
  })
})

describe('le retour OAuth ne traverse plus la page', () => {
  const nonce = 'nonce-1'

  it('le nonce reconnu, l’hôte adopte ce qu’il gardait — la page n’a vu aucun jeton', async () => {
    const host = fakeHost({ callback: { status: 200, body: {}, state: opened() } })
    const { session, sent } = setup(host)
    host.flow.set('xdt.desk.oauth', nonce)
    // Le retour que la page reçoit ne porte QUE le nonce : le processus a gardé les jetons.
    const out = await session.completeOAuth({ app_state: nonce })
    expect(out).toEqual({ status: 'ok' })
    expect(session.authenticated).toBe(true)
    expect(session.token).toBeNull()
    expect(sent).toEqual([])
    expect(host.asked).toEqual(['adoptCallback'])
  })

  it('un retour FORGÉ n’adopte rien : le nonce est vérifié AVANT de demander l’adoption', async () => {
    const host = fakeHost({ callback: { status: 200, body: {}, state: opened() } })
    const { session } = setup(host)
    host.flow.set('xdt.desk.oauth', nonce)
    const out = await session.completeOAuth({ app_state: 'autre-chose' })
    expect(out.status).toBe('error')
    expect(session.authenticated).toBe(false)
    // L'hôte n'a MÊME PAS été sollicité : l'ordre fait la sécurité.
    expect(host.asked).toEqual([])
  })

  it('sans tentative en cours dans cette fenêtre, rien n’est adopté', async () => {
    const host = fakeHost({ callback: { status: 200, body: {}, state: opened() } })
    const { session } = setup(host)
    const out = await session.completeOAuth({ app_state: nonce })
    expect(out.status).toBe('error')
    expect(host.asked).toEqual([])
  })

  it('renoncer chez le fournisseur se dit, sans rien demander à l’hôte', async () => {
    const host = fakeHost({})
    const { session } = setup(host)
    host.flow.set('xdt.desk.oauth', nonce)
    expect(await session.completeOAuth({ error: 'oauth_cancelled', app_state: nonce })).toEqual({ status: 'error', message: t.login.oauthCancelled })
    expect(host.asked).toEqual([])
  })

  it('rejoué, le retour ne rouvre rien : l’hôte ne le rend qu’une fois', async () => {
    const host = fakeHost({ callback: { status: 200, body: {}, state: opened() } })
    const { session } = setup(host)
    host.flow.set('xdt.desk.oauth', nonce)
    expect((await session.completeOAuth({ app_state: nonce })).status).toBe('ok')
    host.flow.set('xdt.desk.oauth', nonce)
    expect((await session.completeOAuth({ app_state: nonce })).status).toBe('error')
  })

  it('plusieurs organisations : le retour mène au choix, sans ouvrir de session', async () => {
    const closed: ManagedState = { authenticated: false, claims: null, persistent: true, renewable: false }
    const host = fakeHost({ callback: { status: 200, body: { tenants: btoa(JSON.stringify([{ id: 'acme', name: 'Acme' }])) }, state: closed } })
    const { session } = setup(host)
    host.flow.set('xdt.desk.oauth', nonce)
    const out = await session.completeOAuth({ app_state: nonce })
    expect(out).toEqual({ status: 'tenant', tenants: [{ id: 'acme', name: 'Acme' }] })
    expect(session.authenticated).toBe(false)
  })
})
