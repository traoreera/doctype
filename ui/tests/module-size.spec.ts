/// <reference types="node" />
import { readdirSync, readFileSync, statSync } from 'node:fs'
import { join, relative } from 'node:path'
import { describe, expect, it } from 'vitest'

// Garde-fou de taille (process/architecture.md §3) : un module frontend naît sous la limite,
// au-delà le découpage est obligatoire — comme test_module_size.py côté Python.
const SRC = join(process.cwd(), 'src')
const LIMIT_TS = 600
const LIMIT_VUE = 1200

// `src/i18n/` : dictionnaires de traduction, de la volumétrie de données — comme platform/ et ext/ côté Python.
const EXEMPT_DIRS = new Set(['i18n'])

// Fichiers pré-existants à la règle (9 déc. 2026) : la liste ne fait que rétrécir, jamais s'allonger.
const WHITELIST = new Set([
  'lib/api.ts', // l'inventaire des routes : une classe plate, une méthode par route (le noyau et les plugins sont dans lib/api/)
  'lib/flowgraph.ts',
  'stores/session.ts',
])

const files = (dir: string): string[] =>
  readdirSync(dir).flatMap((name) => {
    const path = join(dir, name)
    if (statSync(path).isDirectory()) return EXEMPT_DIRS.has(name) ? [] : files(path)
    return /\.(ts|vue)$/.test(name) ? [path] : []
  })

const limitOf = (path: string) => (path.endsWith('.vue') ? LIMIT_VUE : LIMIT_TS)
const lines = (path: string) => readFileSync(path, 'utf-8').split('\n').length

describe('taille des modules frontend', () => {
  it('aucun .ts > 600 ni .vue > 1200 lignes hors liste blanche', () => {
    const offenders = files(SRC)
      .map((path) => ({ path: relative(SRC, path), n: lines(path) }))
      .filter(({ path, n }) => n > limitOf(path) && !WHITELIST.has(path))
      .map(({ path, n }) => `${path} (${n} lignes)`)
    expect(offenders).toEqual([])
  })

  it('la liste blanche ne fait que rétrécir', () => {
    const stale = [...WHITELIST].filter((path) => {
      try {
        return lines(join(SRC, path)) <= limitOf(path)
      } catch {
        return true
      }
    })
    expect(stale).toEqual([])
  })
})
