import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import type { InstanceBackup } from '@/lib/api'
import { ApiError } from '@/lib/api'
import BackupsView from '@/views/BackupsView.vue'
import { flushPromises, mountWith, unmountAll } from './views-fixtures'

/** La sauvegarde de nuit du serveur (process/mise-a-jour.md §1 bis) : elle ne se montre qu’à l’administrateur de la plateforme, échec compris. */
const b64 = (value: unknown) => btoa(JSON.stringify(value)).replace(/=+$/, '').replace(/\+/g, '-').replace(/\//g, '_')
const token = (permissions: string[]) => `${b64({ alg: 'none' })}.${b64({ sub: 'u1', tenant_id: 'acme', exp: 4102444800, permissions })}.x`

const state = (over: Partial<InstanceBackup> = {}): InstanceBackup => ({
  at: '02:30', keep: 7, folder: '/srv/erp/sauvegardes', next: '2026-12-24T02:30:00+00:00',
  last: { date: '2026-12-23T02:30:04+00:00', folder: '2026-12-23-023000', size: 87_000_000 }, copy: null, failure: null, ...over,
})

async function open(permissions: string[], instanceBackup: () => Promise<InstanceBackup | null>) {
  sessionStorage.setItem('xdt.desk.token', token(permissions))
  const call = vi.fn(instanceBackup)
  const { w } = mountWith(BackupsView, {}, { list: async () => ({ items: [], total: 0 }), instanceBackup: call })
  await flushPromises()
  return { w, call, has: (id: string) => w.find(`[data-testid="${id}"]`).exists(), text: () => w.text() }
}

describe('la sauvegarde du serveur', () => {
  beforeEach(() => sessionStorage.clear())
  afterEach(() => { unmountAll(); sessionStorage.clear() })

  it('dit la dernière, la prochaine, et qu’elle est sur le même disque', async () => {
    const { has, text } = await open(['admin:*'], async () => state())
    expect(has('instance-backup')).toBe(true)
    expect(text()).toContain('83')
    expect(text()).toContain('/srv/erp/sauvegardes')
    expect(has('instance-backup-same-disk')).toBe(true)
    expect(has('instance-backup-failure')).toBe(false)
  })

  it('montre un échec et sa raison, sans cacher la dernière réussie', async () => {
    const { w, has } = await open(['admin:*'], async () => state({ failure: { date: '2026-12-24T02:30:00+00:00', error: 'disque presque plein', tries: 2 } }))
    expect(w.find('[data-testid="instance-backup-failure"]').text()).toContain('disque presque plein')
    expect(has('instance-backup-last')).toBe(true)
  })

  it('montre une recopie ratée, et se tait sur le disque quand elle réussit', async () => {
    const failed = await open(['admin:*'], async () => state({ copy: { to: '/mnt/usb', ok: false, error: 'disque débranché' } }))
    expect(failed.w.find('[data-testid="instance-backup-copy-failure"]').text()).toContain('disque débranché')
    unmountAll()
    const done = await open(['admin:*'], async () => state({ copy: { to: '/mnt/usb', ok: true } }))
    expect(done.has('instance-backup-same-disk')).toBe(false)
    expect(done.text()).toContain('/mnt/usb')
  })

  it('dit à qui un échec s’écrit, que personne n’est prévenu, ou que l’e-mail ne partirait pas', async () => {
    const nobody = await open(['admin:*'], async () => state())
    expect(nobody.has('instance-backup-no-alert')).toBe(true)
    expect(nobody.text()).toContain('alert_email')
    unmountAll()
    const told = await open(['admin:*'], async () => state({ alert: { to: ['ops@exemple.fr', 'dsi@exemple.fr'], unavailable: null } }))
    expect(told.w.find('[data-testid="instance-backup-alert"]').text()).toContain('ops@exemple.fr, dsi@exemple.fr')
    // L’écran annonce aussi la suite : sans cela, qui a reçu l’alerte attendrait la bonne nouvelle sans savoir qu’elle vient.
    expect(told.w.find('[data-testid="instance-backup-alert"]').text()).toContain('quand elle remarche')
    expect(told.has('instance-backup-no-alert') || told.has('instance-backup-alert-unavailable')).toBe(false)
    unmountAll()
    // Le réglage est là, mais ce serveur n’envoie pas d’e-mail : à lire un mardi, pas la nuit de la panne.
    const mute = await open(['admin:*'], async () => state({ alert: { to: ['ops@exemple.fr'], unavailable: 'Aucun serveur d’e-mail (SMTP) n’est configuré' } }))
    const warning = mute.w.find('[data-testid="instance-backup-alert-unavailable"]').text()
    expect(warning).toContain('ops@exemple.fr')
    expect(warning).toContain('Aucun serveur d’e-mail (SMTP) n’est configuré')
    expect(mute.has('instance-backup-alert')).toBe(false)
  })

  it('dit qu’elle est éteinte', async () => {
    const { has } = await open(['admin:*'], async () => null)
    expect(has('instance-backup-off')).toBe(true)
  })

  it('ne demande rien pour un membre, et ne montre rien si le serveur refuse', async () => {
    const member = await open(['system:backup:read'], async () => state())
    expect(member.call).not.toHaveBeenCalled()
    expect(member.has('instance-backup')).toBe(false)
    unmountAll()
    const refused = await open(['admin:*'], async () => { throw new ApiError(403, 'permission_denied', 'non') })
    expect(refused.has('instance-backup')).toBe(false)
  })
})
