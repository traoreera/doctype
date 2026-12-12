import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import MatrixView from '@/components/views/MatrixView.vue'
import { downloadText } from '@/lib/download'
import type { AggregateResult, DocTypeMeta } from '@/lib/types'
import { TASK, captureToasts, flushPromises, mountWith } from './views-fixtures'

vi.mock('@/lib/download', () => ({ downloadText: vi.fn() }))

beforeEach(() => {
  localStorage.clear()
  vi.mocked(downloadText).mockClear()
  vi.useFakeTimers({ toFake: ['Date'] })
  vi.setSystemTime(new Date('2026-10-17T10:00:00Z'))
})
afterEach(() => {
  vi.useRealTimers()
  document.body.innerHTML = ''
})
const toasts = captureToasts()

const metric = (fn: 'count' | 'sum' | 'avg' | 'min' | 'max', field: string | null = null, decimals: number | null = null) => ({ function: fn, field, label: null, decimals })

/** Le type fixture, avec une matrice déclarée : heures par état et priorité. */
const MATRIX: DocTypeMeta = {
  ...TASK,
  views: {
    ...TASK.views!,
    available: [...TASK.views!.available, 'matrix'],
    matrix: { rows: 'state', columns: 'prio', function: 'sum', field: 'hours', filters: { prio: 'Haute' }, limit: 5000 },
  },
}

const result: AggregateResult = {
  group: { field: 'state', bucket: null, fieldtype: 'Select', options: ['À faire', 'En cours', 'Fait'], label: 'État' },
  group2: { field: 'prio', bucket: null, fieldtype: 'Select', options: ['Basse', 'Haute'], label: 'Priorité' },
  metrics: [metric('sum', 'hours')],
  rows: [
    { key: ['Fait', 'Basse'], values: [12.5] },
    { key: ['Fait', 'Haute'], values: [3] },
    { key: ['À faire', 'Basse'], values: [4] },
    // « En cours » n'a rien : le serveur ne la connaît pas, la vue n'invente pas de ligne.
  ],
  truncated: false,
}

function api(over: Record<string, unknown> = {}) {
  return { aggregate: vi.fn(async () => result), ...over }
}
const open = async (a: ReturnType<typeof api>, filters = {}, meta: DocTypeMeta = MATRIX) => {
  const out = mountWith(MatrixView, { doctype: 'Task', meta, filters }, a)
  await flushPromises()
  return out
}
const cellTexts = (w: Awaited<ReturnType<typeof open>>['w'], testid: string) =>
  w.findAll(`[data-testid^="${testid}"]`).map((tr) => tr.findAll('th, td').map((c) => c.text()))

describe('vue matrice : la requête', () => {
  it('demande les deux axes avec la mesure, les filtres de la vue ET ceux de la liste, et la limite déclarée', async () => {
    const a = api()
    await open(a, { state: 'Fait' })
    expect(a.aggregate).toHaveBeenCalledWith('Task', {
      group_by: 'state',
      group_by2: 'prio',
      bucket: undefined,
      periods: undefined,
      metrics: ['sum:hours'],
      filters: { prio: 'Haute', state: 'Fait' },
      limit: 5000,
    })
  })

  it('une matrice sans filtre déclarée envoie seulement ceux de la liste', async () => {
    const meta: DocTypeMeta = { ...MATRIX, views: { ...MATRIX.views!, matrix: { rows: 'state', columns: 'prio', function: 'count', limit: 5000 } } }
    const a = api({ aggregate: vi.fn(async () => ({ ...result, metrics: [metric('count')] })) })
    await open(a, { state: 'Fait' }, meta)
    expect(a.aggregate).toHaveBeenCalledWith('Task', expect.objectContaining({ metrics: ['count'], filters: { state: 'Fait' } }))
  })
})

describe('vue matrice : le tableau', () => {
  it('les en-têtes sont les valeurs de l’axe des colonnes, chaque case sa mesure, et les totaux ferment lignes et colonnes', async () => {
    const { w } = await open(api())
    expect(w.findAll('thead th').map((th) => th.text())).toEqual(['État', 'Basse', 'Haute', 'Total'])
    const rows = w.findAll('[data-testid^="matrix-row-"]').map((tr) => tr.findAll('th, td').map((c) => c.text()))
    expect(rows).toEqual([
      ['Fait', '12,5', '3', '15,5'],
      ['À faire', '4', '—', '4'],
    ])
    expect(w.findAll('[data-testid="matrix-total"] th, [data-testid="matrix-total"] td').map((c) => c.text())).toEqual(['Total', '16,5', '3', '19,5'])
  })

  it('une mesure qui n’est ni count ni sum n’a pas de totaux (une moyenne de moyennes ne veut rien dire)', async () => {
    const avg: AggregateResult = { ...result, metrics: [metric('avg', 'hours')] }
    const { w } = await open(api({ aggregate: vi.fn(async () => avg) }))
    expect(w.findAll('thead th').map((th) => th.text())).toEqual(['État', 'Basse', 'Haute'])
    expect(w.find('[data-testid="matrix-total"]').exists()).toBe(false)
  })

  it('un axe temporel se lit en période, une case vide en tiret', async () => {
    const byMonth: AggregateResult = {
      group: { field: 'state', bucket: null, fieldtype: 'Select', options: ['À faire', 'Fait'], label: 'État' },
      group2: { field: 'start', bucket: 'month', fieldtype: 'Date', label: 'Début' },
      metrics: [metric('count')],
      rows: [
        { key: ['Fait', '2026-09'], values: [1] },
        { key: ['Fait', '2026-10'], values: [2] },
      ],
      truncated: false,
    }
    const meta: DocTypeMeta = { ...MATRIX, views: { ...MATRIX.views!, matrix: { rows: 'state', columns: 'start', bucket: 'month', periods: 2, function: 'count', limit: 5000 } } }
    const { w } = await open(api({ aggregate: vi.fn(async () => byMonth) }), {}, meta)
    expect(w.findAll('thead th').map((th) => th.text())).toEqual(['État', expect.stringContaining('sept'), expect.stringContaining('oct'), 'Total'])
  })

  it('un résultat tronqué le dit', async () => {
    const { w } = await open(api({ aggregate: vi.fn(async () => ({ ...result, truncated: true })) }))
    expect(w.find('.block-foot').text()).toContain('cases')
  })

  it('une erreur est dite, pas de tableau', async () => {
    const { w } = await open(api({ aggregate: vi.fn(async () => Promise.reject(new Error('boom'))) }))
    expect(w.find('[data-testid="matrix-error"]').exists()).toBe(true)
    expect(w.find('table').exists()).toBe(false)
  })
})

describe('vue matrice : export CSV', () => {
  it('le fichier est la matrice avec ses totaux, au format d’un tableur francophone', async () => {
    const { w } = await open(api())
    await w.find('[data-testid="matrix-export"]').trigger('click')
    await flushPromises()
    const [filename, text] = vi.mocked(downloadText).mock.calls[0]!
    expect(filename).toBe('task-2026-10-17.csv')
    expect(text).toBe('﻿État;Basse;Haute;Total\r\nFait;12,5;3;15,5\r\nÀ faire;4;;4\r\nTotal;16,5;3;19,5\r\n')
    expect(toasts.summaries().join()).toContain('2 lignes exportées')
  })
})
