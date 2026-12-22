/**
 * Le contraste des pastilles d'état (`--pill-*`, `theme/desk/tokens.css`) mesuré contre le seuil AA de 4,5:1, en clair et en sombre (C3.2).
 * On relit les définitions de la feuille et la palette réelle (gris du Desk, couleurs d'Aura) : une couleur changée qui passerait sous le seuil échoue ici.
 */
import Aura from '@primeuix/themes/aura'
import { describe, expect, it } from 'vitest'
// vitest vide les imports CSS, même `?raw` : on lit donc le fichier. Types de Node via `@types/node` (transitif).
import { readFileSync } from 'node:fs'
import { dirname, join } from 'node:path'
import { gray } from '@/theme/frappe'

type RGB = [number, number, number]
const primitive = (Aura as unknown as { primitive: Record<string, Record<string, string>> }).primitive
const hex = (h: string): RGB => [1, 3, 5].map((i) => parseInt(h.slice(i, i + 2), 16) / 255) as RGB
const lin = (c: number) => (c <= 0.03928 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4)
const lum = (c: RGB) => 0.2126 * lin(c[0]) + 0.7152 * lin(c[1]) + 0.0722 * lin(c[2])
const ratio = (a: RGB, b: RGB) => {
  const [x, y] = [lum(a), lum(b)].sort((m, n) => n - m) as [number, number]
  return (x + 0.05) / (y + 0.05)
}

/** `var(--p-orange-800)`, `var(--p-surface-100)` ou `color-mix(in srgb, var(--p-red-400) 22%, transparent)` posé sur `under`. */
function resolve(value: string, under: RGB): RGB {
  const token = (name: string, step: string): RGB => hex(name === 'surface' ? gray[Number(step) as keyof typeof gray] : primitive[name]![step]!)
  const mix = /color-mix\(in srgb, var\(--p-([a-z]+)-(\d+)\) (\d+)%, transparent\)/.exec(value)
  if (mix) {
    const c = token(mix[1]!, mix[2]!)
    const a = Number(mix[3]) / 100
    return c.map((x, i) => x * a + under[i]! * (1 - a)) as RGB
  }
  const v = /var\(--p-([a-z]+)-(\d+)\)/.exec(value)
  if (!v) throw new Error(`valeur non résolue : ${value}`)
  return token(v[1]!, v[2]!)
}

function pills(block: string): Record<string, string> {
  return Object.fromEntries([...block.matchAll(/--(pill[a-z-]*):\s*([^;]+);/g)].map((m) => [m[1]!, m[2]!.trim()]))
}

/**
 * La feuille telle que la page la charge : `desk.css` n'est qu'une liste d'`@import`, chacun remplacé ici par son contenu, à sa place. Une
 * forme d'import que cette lecture ne connaît pas échoue, plutôt que de laisser passer un morceau sans le mesurer.
 */
function loaded(path: string): string {
  const css = readFileSync(path, 'utf-8').replace(/\/\*[\s\S]*?\*\//g, '')
  const whole = css.replace(/@import '([^']+)';/g, (_, target: string) => loaded(join(dirname(path), target)))
  if (whole.includes('@import')) throw new Error(`@import non suivi dans ${path}`)
  return whole
}

const css = loaded('src/theme/desk.css') // vitest tourne dans ui/
const light = pills(/:root\s*\{([\s\S]*?)\n\}/.exec(css)![1]!)
const dark = pills(/\.app-dark\s*\{([\s\S]*?)\n\}/.exec(css)![1]!)

describe('contraste des pastilles (AA, 4,5:1)', () => {
  for (const [scheme, vars, page] of [['clair', light, hex(gray[0])], ['sombre', dark, hex(gray[900])]] as const) {
    for (const kind of ['', 'warn-', 'ok-', 'bad-']) {
      it(`${scheme} : ${kind || 'neutre '}`.trim(), () => {
        const bg = resolve(vars[`pill-${kind}bg`]!, page)
        const fg = resolve(vars[`pill-${kind}fg`]!, bg)
        expect(ratio(fg, bg)).toBeGreaterThanOrEqual(4.5)
      })
    }
  }
})

describe.each(['message', 'toast'] as const)('contraste du texte sur le fond que PrimeVue lui donne : %s', (component) => {
  type Scheme = Record<string, { background: string; color: string }>
  const themes = (Aura as unknown as { components: Record<string, { colorScheme: { light: Scheme; dark: Scheme } }> }).components[component]!.colorScheme
  /** La couleur que NOS feuilles donnent à cette gravité (`undefined` : celle de PrimeVue reste). */
  const ours = (severity: string, prefix = '') => {
    const base = component === 'toast' ? 'p-toast-message' : 'p-message'
    const selector = `${prefix}.${base}.${base}-${severity}`
    return [...css.matchAll(/([^{}]+)\{\s*color: ([^;]+);\s*\}/g)].find((m) => m[1]!.split(',').some((x) => x.trim() === selector))?.[2]
  }
  /** `{green.50}`, seul ou mêlé de transparent (« transparent 84% ») sur la page. */
  function token(value: string, page: RGB): RGB {
    const [, name, step, clear] = /\{([a-z]+)\.(\d+)\}(?:, transparent (\d+)%)?/.exec(value)!
    const c = hex(name === 'surface' ? gray[Number(step) as keyof typeof gray] : primitive[name!]![step!]!)
    const a = 1 - Number(clear ?? 0) / 100
    return c.map((x, i) => x * a + page[i]! * (1 - a)) as RGB
  }
  for (const [scheme, vars, tokens, page] of [['clair', light, themes.light, hex(gray[0])], ['sombre', dark, themes.dark, hex(gray[900])]] as const) {
    it.each(['info', 'success', 'warn', 'error', 'secondary'])(`${scheme} : %s`, (severity) => {
      const bg = token(tokens[severity]!.background, page)
      const own = (scheme === 'sombre' && ours(severity, '.app-dark ')) || ours(severity)
      const pill = own && /var\(--(pill[a-z-]*)\)/.exec(own)?.[1]
      const fg = own ? resolve(pill ? vars[pill]! : own, bg) : token(tokens[severity]!.color, page)
      expect(ratio(fg, bg)).toBeGreaterThanOrEqual(4.5)
    })
  }
})
