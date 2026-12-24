import { describe, expect, it, vi } from 'vitest'
import { RealtimeClient, SseParser, type RealtimeContext } from '@/lib/realtime'
import type { HttpRequest, HttpResponse, Transport } from '@/lib/transport'

describe('SseParser', () => {
  it('reassembles events cut anywhere, CRLF included, and skips comments', () => {
    const p = new SseParser()
    const raw = 'event: tenant-acme\r\ndata: {"a":1}\r\n\r\n: ping\n\nevent: notification\ndata: x\ndata: y\n\n'
    const out = []
    for (const ch of raw) out.push(...p.feed(ch)) // un caractère à la fois : le pire découpage
    expect(out).toEqual([
      { event: 'tenant-acme', data: '{"a":1}' },
      { event: 'notification', data: 'x\ny' },
    ])
  })
})

type Step = { status: number; chunks?: string[]; hang?: boolean; lasts?: number; drops?: boolean } | 'network'

/**
 * Un transport qui rejoue des connexions écrites d'avance ; `hang` garde la dernière ouverte jusqu'à l'abandon, `lasts` fait durer le flux
 * (l'horloge `clock.now` avance d'autant), `drops` le coupe par une erreur de réseau au lieu d'une fermeture. `announces: false` imite un
 * transport qui ne dit pas « ouvert » (le troisième argument de `stream` est facultatif dans le contrat).
 */
function fake(steps: Step[], { announces = true } = {}) {
  const requests: HttpRequest[] = []
  const clock = { now: 0 }
  const transport: Transport = {
    request: async (): Promise<HttpResponse> => ({ status: 200, json: null }),
    async stream(req, onText, onOpen) {
      requests.push(req)
      const step = steps.shift() ?? { status: 200, hang: true }
      if (step === 'network') throw new Error('offline')
      if (announces && step.status >= 200 && step.status < 300) onOpen?.()
      step.chunks?.forEach(onText)
      if (step.hang) {
        await new Promise<void>((resolve) => req.signal?.addEventListener('abort', () => resolve()))
        throw new DOMException('aborted', 'AbortError')
      }
      clock.now += step.lasts ?? 0
      if (step.drops) throw new Error('connection reset')
      return { status: step.status }
    },
  }
  return { transport, requests, clock }
}

/** Trois abonnés d'une page : deux types et la cloche. */
function page(rt: RealtimeClient) {
  const invoice = vi.fn(), customer = vi.fn(), bell = vi.fn()
  rt.onDocChanged('Invoice', invoice)
  rt.onDocChanged('Customer', customer)
  rt.onBell(bell)
  return { invoice, customer, bell, calls: () => [invoice.mock.calls, customer.mock.calls, bell.mock.calls] }
}

/** Une attente que le test relâche : pour regarder l'état ENTRE deux connexions. */
function gate() {
  let release = () => {}
  const waits: number[] = []
  const sleep = (ms: number) => new Promise<void>((resolve) => (waits.push(ms), (release = resolve)))
  return { sleep, waits, open: () => release() }
}

const ctx = (over: Partial<RealtimeContext> = {}): (() => RealtimeContext) => () => ({ baseUrl: '/app/xpulse', token: 'tok', tenant: 'acme', ...over })
const flush = () => new Promise((r) => setTimeout(r, 0))

describe('RealtimeClient', () => {
  it('listens to my bell and my organisation, with the token in a HEADER, never in the URL', async () => {
    const { transport, requests } = fake([{ status: 200, hang: true }])
    const rt = new RealtimeClient({ transport, context: ctx() })
    rt.restart()
    await flush()
    expect(requests[0]!.url).toBe('/app/xpulse/stream?channels=notification&channels=tenant-acme')
    expect(requests[0]!.headers.Authorization).toBe('Bearer tok')
    expect(requests[0]!.url).not.toContain('tok')
    rt.stop()
  })

  it('calls the listeners of the changed TYPE only, and rings the bell on a notification', async () => {
    const frames = [
      'event: tenant-acme\ndata: {"event_type":"doc.changed","tenant_id":"acme","doctype":"Invoice"}\n\n',
      'event: tenant-acme\ndata: pas du json\n\n',
      'event: notification\ndata: {"event_type":"bell.changed"}\n\n',
    ]
    const { transport } = fake([{ status: 200, chunks: frames, hang: true }])
    const rt = new RealtimeClient({ transport, context: ctx() })
    const invoice = vi.fn(), customer = vi.fn(), bell = vi.fn()
    rt.onDocChanged('Invoice', invoice)
    const off = rt.onDocChanged('Customer', customer)
    rt.onBell(bell)
    off()
    rt.restart()
    await flush()
    expect(invoice).toHaveBeenCalledWith('Invoice')
    expect(customer).not.toHaveBeenCalled()
    expect(bell).toHaveBeenCalledTimes(1)
    expect(rt.state).toBe('open')
    rt.stop()
  })

  it('hands a plugin’s own messages to onMessage, decoded and typed, never the engine’s signals', async () => {
    const frames = [
      'event: notification\ndata: {"user_id":"u1","event_type":"whatsapp.received","text":"De &lt;Kon\u00e9&gt; &amp; fils","from":"+225"}\n\n',
      'event: tenant-acme\ndata: {"tenant_id":"acme","text":"Inventaire ce soir"}\n\n',
      'event: tenant-acme\ndata: {"event_type":"doc.changed","tenant_id":"acme","doctype":"Invoice"}\n\n',
      'event: notification\ndata: {"event_type":"bell.changed","user_id":"u1"}\n\n',
      'event: notification\ndata: [1, 2]\n\n',
    ]
    const { transport } = fake([{ status: 200, chunks: frames, hang: true }])
    const rt = new RealtimeClient({ transport, context: ctx() })
    const seen: unknown[] = []
    rt.onMessage(() => {
      throw new Error('un abonné cassé ne prive pas les autres')
    })
    rt.onMessage((m) => seen.push(m))
    vi.spyOn(console, 'warn').mockImplementation(() => {})
    rt.restart()
    await flush()
    expect(seen).toEqual([
      { scope: 'personal', type: 'whatsapp.received', text: 'De <Koné> & fils', data: { from: '+225' } },
      { scope: 'organisation', type: 'message', text: 'Inventaire ce soir', data: {} },
    ])
    rt.stop()
  })

  it('gives up on 404 (xpulse absent) without retrying', async () => {
    const sleep = vi.fn(async () => {})
    const { transport, requests } = fake([{ status: 404 }])
    const rt = new RealtimeClient({ transport, context: ctx(), sleep })
    rt.restart()
    await flush()
    expect(requests).toHaveLength(1)
    expect(sleep).not.toHaveBeenCalled()
    expect(rt.state).toBe('off')
  })

  it('renews the session ONCE on a 401, then stops', async () => {
    const renew = vi.fn(async () => true)
    const { transport, requests } = fake([{ status: 401 }, { status: 401 }])
    const rt = new RealtimeClient({ transport, context: ctx(), onUnauthorized: renew })
    rt.restart()
    await flush()
    await flush()
    expect(renew).toHaveBeenCalledTimes(1)
    expect(requests).toHaveLength(2)
    expect(rt.state).toBe('off')
  })

  it('reconnects after a network failure or a closed stream, waiting longer each time (capped)', async () => {
    const delays: number[] = []
    const { transport, requests } = fake(['network', 'network', { status: 200 }, { status: 200, hang: true }])
    const rt = new RealtimeClient({ transport, context: ctx(), sleep: async (ms) => void delays.push(ms) })
    rt.restart()
    for (let i = 0; i < 6; i++) await flush()
    expect(requests).toHaveLength(4)
    expect(delays).toEqual([1000, 2000, 4000])
    rt.stop()
  })

  it('after a cut, every subscriber is recalled ONCE at the reopening — the first opening recalls nobody', async () => {
    // Le bus ne rejoue rien : ce qui a changé pendant la coupure n'a été signalé à personne, la page resterait périmée sans le dire.
    const { transport } = fake([{ status: 200 }, { status: 200, hang: true }, { status: 200, chunks: ['event: tenant-acme\ndata: {"tenant_id":"acme","text":"x"}\n\n'], hang: true }])
    const pause = gate()
    const rt = new RealtimeClient({ transport, context: ctx(), sleep: pause.sleep })
    const p = page(rt)
    rt.restart()
    await flush()
    expect(rt.state).toBe('retrying') // le premier flux s'est ouvert puis fermé : les pages venaient de lire, personne n'est rappelé
    expect(p.calls()).toEqual([[], [], []])
    pause.open()
    await flush()
    expect(rt.state).toBe('open') // ouvert sans qu'aucun message soit passé
    expect(p.calls()).toEqual([[['Invoice']], [['Customer']], [[]]])
    // Une réouverture qui parle aussitôt (ici le message d'un plugin) ne rappelle pas deux fois : l'ouverture, puis le texte.
    rt.restart()
    await flush()
    expect(p.calls()).toEqual([[['Invoice'], ['Invoice']], [['Customer'], ['Customer']], [[], []]])
    rt.stop()
  })

  it('recalls after a network drop too, and when the stream was unreachable at load', async () => {
    const dropped = fake([{ status: 200, drops: true }, { status: 200, hang: true }])
    const a = new RealtimeClient({ transport: dropped.transport, context: ctx(), sleep: async () => {} })
    const first = page(a)
    a.restart()
    for (let i = 0; i < 4; i++) await flush()
    expect(first.calls()).toEqual([[['Invoice']], [['Customer']], [[]]])
    a.stop()
    // Injoignable au chargement : les pages ont lu, puis des minutes passent avant la première ouverture. C'est un trou aussi.
    const late = fake(['network', 'network', { status: 200, hang: true }])
    const b = new RealtimeClient({ transport: late.transport, context: ctx(), sleep: async () => {} })
    const second = page(b)
    b.restart()
    for (let i = 0; i < 6; i++) await flush()
    expect(second.calls()).toEqual([[['Invoice']], [['Customer']], [[]]])
    b.stop()
  })

  it('recalls when the session is renewed (restart), and never for a refused reopening', async () => {
    const { transport } = fake([{ status: 200, hang: true }, { status: 200, hang: true }, { status: 404 }])
    const rt = new RealtimeClient({ transport, context: ctx() })
    const p = page(rt)
    rt.restart()
    await flush()
    expect(p.calls()).toEqual([[], [], []])
    rt.restart() // le jeton a tourné : l'ancien flux est abandonné, le nouveau s'ouvre un instant plus tard
    await flush()
    expect(p.calls()).toEqual([[['Invoice']], [['Customer']], [[]]])
    rt.restart() // xpulse a disparu entre-temps : rien ne s'ouvre, personne n'est rappelé
    await flush()
    expect(rt.state).toBe('off')
    expect(p.invoice).toHaveBeenCalledTimes(1)
    expect(p.bell).toHaveBeenCalledTimes(1)
  })

  it('a transport that never says “open” still recalls at its first text', async () => {
    const bellFrame = 'event: notification\ndata: {"event_type":"bell.changed"}\n\n'
    const { transport } = fake([{ status: 200 }, { status: 200, chunks: [bellFrame], hang: true }], { announces: false })
    const rt = new RealtimeClient({ transport, context: ctx(), sleep: async () => {} })
    const p = page(rt)
    rt.restart()
    for (let i = 0; i < 4; i++) await flush()
    expect(p.invoice).toHaveBeenCalledWith('Invoice') // le texte reçu parlait de la cloche : c'est la reprise qui rappelle les types
    expect(p.customer).toHaveBeenCalledTimes(1)
    expect(p.bell).toHaveBeenCalledTimes(2) // la reprise, puis le message lui-même
    rt.stop()
  })

  it('a broken subscriber at the reopening does not deprive the others', async () => {
    const { transport } = fake([{ status: 200 }, { status: 200, hang: true }])
    const rt = new RealtimeClient({ transport, context: ctx(), sleep: async () => {} })
    rt.onDocChanged('Invoice', () => {
      throw new Error('cassé')
    })
    const p = page(rt)
    vi.spyOn(console, 'warn').mockImplementation(() => {})
    rt.restart()
    for (let i = 0; i < 4; i++) await flush()
    expect(p.calls()).toEqual([[['Invoice']], [['Customer']], [[]]])
    rt.stop()
  })

  it('comes back fast after a stream it HELD, keeps backing off when the server accepts then closes at once', async () => {
    // Un proxy ferme un flux resté muet (60 s chez nginx) : avant, le délai ne retombait qu'au premier MESSAGE, donc sur une organisation
    // calme il montait à 30 s, et le Desk passait un tiers du temps sans flux.
    const delays: number[] = []
    const spoke = 'event: notification\ndata: {"event_type":"bell.changed"}\n\n'
    const steps: Step[] = ['network', 'network', { status: 200, lasts: 10_000 }, { status: 200 }, { status: 200, lasts: 9_999 }, { status: 200, chunks: [spoke] }, { status: 200, hang: true }]
    const { transport, clock } = fake(steps)
    const rt = new RealtimeClient({ transport, context: ctx(), sleep: async (ms) => void delays.push(ms), now: () => clock.now })
    rt.restart()
    for (let i = 0; i < 12; i++) await flush()
    // deux pannes ; un flux tenu 10 s : on repart de 1 s ; fermé aussitôt, puis tenu trop peu : le délai double ; un flux qui a parlé : 1 s
    expect(delays).toEqual([1000, 2000, 1000, 2000, 4000, 1000])
    rt.stop()
  })

  it('renews the session again after a stream that opened', async () => {
    // « Une fois » vaut par panne : un flux rouvert puis refusé des heures plus tard a droit à son renouvellement.
    const renew = vi.fn(async () => true)
    const { transport, requests } = fake([{ status: 401 }, { status: 200 }, { status: 401 }, { status: 200, hang: true }])
    const rt = new RealtimeClient({ transport, context: ctx(), onUnauthorized: renew, sleep: async () => {} })
    rt.restart()
    for (let i = 0; i < 8; i++) await flush()
    expect(renew).toHaveBeenCalledTimes(2)
    expect(requests).toHaveLength(4)
    expect(rt.state).toBe('open')
    rt.stop()
  })

  it('does nothing without a session or a transport able to stream', async () => {
    const { transport, requests } = fake([])
    const rt = new RealtimeClient({ transport, context: ctx({ token: null }) })
    rt.restart()
    await flush()
    expect(requests).toHaveLength(0)
    const plain = new RealtimeClient({ transport: { request: transport.request }, context: ctx() })
    plain.restart()
    expect(plain.state).toBe('off')
  })
})
