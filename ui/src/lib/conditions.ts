/**
 * Une condition en LIGNES ([champ][comparaison][valeur], « toutes » ou « au moins une ») : ce que montre le constructeur de conditions.
 *
 * La valeur stockée reste le texte de la langue du serveur (`src/xcore_doctype/core/expr.py`, qui en est le SEUL juge). Ce module ne fait
 * que l'écrire et le relire. Il ne relit QUE la forme qu'il sait rendre à l'identique : chaque comparaison correspond à une seule
 * écriture, donc relire puis récrire donne le même arbre côté serveur. Tout le reste (« et » mêlé à « ou », deux champs comparés, une
 * liste de nombres, une faute…) rend `null` : l'écran montre alors le texte tel quel, sans jamais le reformuler.
 * Vecteurs partagés avec pytest : `tests/vectors/condition_rows.json`.
 */
import { MAX_DURATION } from './duration'
import { COLOR, isValidDatetime, isValidPercent, isValidTime } from './fieldrules'
import { dateFromIso, isoFromDate } from './format'
import type { FieldMeta, FieldType } from './types'

/** `set` : `champ` seul (vrai si rempli, coché, différent de zéro) ; `unset` : `not champ` ; `null` / `notnull` : comparaison à `null`. */
export type ConditionOp = '==' | '!=' | '>' | '>=' | '<' | '<=' | 'in' | 'not in' | 'set' | 'unset' | 'null' | 'notnull'
export type ConditionValue = string | number | boolean | string[] | null
export type ConditionMode = 'all' | 'any'

export interface ConditionRow {
  field: string
  op: ConditionOp
  /** `null` : pas encore de valeur (ou une comparaison qui n'en prend pas). */
  value: ConditionValue
}
export interface Condition {
  mode: ConditionMode
  rows: ConditionRow[]
}

/** Limites du serveur : longueur du texte (en points de code), éléments d'une liste, plus grand entier. */
export const MAX_CONDITION = 500
const MAX_LIST = 100
const MAX_INT = 2 ** 53
const KEYWORDS = new Set(['and', 'or', 'not', 'in', 'true', 'false', 'null', 'none'])
export const conditionLength = (text: string): number => [...text].length

export const takesNoValue = (op: ConditionOp): boolean => op === 'set' || op === 'unset' || op === 'null' || op === 'notnull'
export const takesList = (op: ConditionOp): boolean => op === 'in' || op === 'not in'

// ── Écrire ──────────────────────────────────────────────────────────────────

const quote = (s: string): string => `'${s.replace(/\\/g, '\\\\').replace(/'/g, "\\'").replace(/\n/g, '\\n').replace(/\t/g, '\\t')}'`

/** La langue n'a pas d'exposant : un nombre s'écrit en chiffres ordinaires, ou ne s'écrit pas (`null`). */
function number(n: number): string | null {
  if (!Number.isFinite(n) || (Number.isInteger(n) && Math.abs(n) > MAX_INT)) return null
  const text = String(n)
  if (!text.includes('e')) return text
  const plain = n.toFixed(20).replace(/0+$/, '')
  return Number(plain) === n ? plain : null
}

function literal(v: string | number | boolean): string | null {
  return typeof v === 'string' ? quote(v) : typeof v === 'number' ? number(v) : String(v)
}

/** Une ligne en texte, ou `null` tant qu'elle n'est pas complète (aucun champ, aucune valeur). */
export function writeRow({ field, op, value }: ConditionRow): string | null {
  if (!field) return null
  if (op === 'set') return field
  if (op === 'unset') return `not ${field}`
  if (op === 'null') return `${field} == null`
  if (op === 'notnull') return `${field} != null`
  if (takesList(op)) {
    if (!Array.isArray(value) || !value.length || value.length > MAX_LIST) return null
    return `${field} ${op} [${value.map(quote).join(', ')}]`
  }
  if (value === null || value === '' || Array.isArray(value)) return null
  const text = literal(value)
  return text === null ? null : `${field} ${op} ${text}`
}

/** Le texte des lignes COMPLÈTES ; `null` s'il n'y en a aucune (pas de condition). */
export function writeCondition({ mode, rows }: Condition): string | null {
  const parts = rows.map(writeRow).filter((p): p is string => p !== null)
  return parts.length ? parts.join(mode === 'any' ? ' or ' : ' and ') : null
}

// ── Relire ──────────────────────────────────────────────────────────────────

type Token = { k: 'num'; v: number } | { k: 'str'; v: string } | { k: 'op' | 'punct' | 'kw' | 'name'; v: string }

// Plus étroit que le serveur là où les deux langages divergent (chiffres d'autres écritures, blancs rares) : ce qu'on ne reconnaît pas reste écrit à la main.
const TOKEN = /[ \t\r\n]+|(\d+(?:\.\d+)?)|('(?:[^'\\]|\\.)*'|"(?:[^"\\]|\\.)*")|(==|!=|<=|>=|<|>)|([()[\],-])|([A-Za-z_][A-Za-z0-9_]*)/y
const ESCAPES: Record<string, string> = { '\\': '\\', "'": "'", '"': '"', n: '\n', t: '\t' }

function unescape(raw: string): string | null {
  let out = ''
  for (let i = 1; i < raw.length - 1; i++) {
    const c = raw[i]!
    if (c !== '\\') out += c
    else {
      const to = ESCAPES[raw[++i]!]
      if (to === undefined) return null
      out += to
    }
  }
  return out
}

function tokenize(src: string): Token[] | null {
  const out: Token[] = []
  TOKEN.lastIndex = 0
  while (TOKEN.lastIndex < src.length) {
    const m = TOKEN.exec(src)
    if (!m) return null
    if (m[1] !== undefined) {
      const v = Number(m[1])
      if (!m[1].includes('.') && BigInt(m[1]) > MAX_INT) return null // `Number` arrondirait un entier trop grand au plus proche permis
      out.push({ k: 'num', v })
    } else if (m[2] !== undefined) {
      const v = unescape(m[2])
      if (v === null) return null
      out.push({ k: 'str', v })
    } else if (m[3] !== undefined) out.push({ k: 'op', v: m[3] })
    else if (m[4] !== undefined) out.push({ k: 'punct', v: m[4] })
    else if (m[5] !== undefined) {
      const low = m[5].toLowerCase()
      out.push(KEYWORDS.has(low) ? { k: 'kw', v: low } : { k: 'name', v: m[5] })
    }
  }
  return out
}

class Reader {
  private i = 0
  constructor(private readonly t: Token[]) {}

  get done(): boolean {
    return this.i >= this.t.length
  }

  /** Avance si le prochain jeton est celui-là. */
  take(k: 'op' | 'punct' | 'kw', v: string): boolean {
    const tok = this.t[this.i]
    if (tok?.k !== k || tok.v !== v) return false
    this.i++
    return true
  }

  private name(): string | null {
    const tok = this.t[this.i]
    if (tok?.k !== 'name') return null
    this.i++
    return tok.v
  }

  /** Un littéral ; `undefined` : autre chose (un champ, une parenthèse). */
  private literal(): string | number | boolean | null | undefined {
    const negative = this.take('punct', '-')
    const tok = this.t[this.i++]
    if (tok?.k === 'num') return negative ? -tok.v : tok.v
    if (negative || !tok) return undefined
    if (tok.k === 'str') return tok.v
    if (tok.k === 'kw') return tok.v === 'true' ? true : tok.v === 'false' ? false : tok.v === 'null' || tok.v === 'none' ? null : undefined
    return undefined
  }

  private list(): string[] | null {
    if (!this.take('punct', '[')) return null
    const out: string[] = []
    do {
      const v = this.literal()
      if (typeof v !== 'string') return null
      out.push(v)
    } while (this.take('punct', ','))
    return this.take('punct', ']') && out.length <= MAX_LIST ? out : null
  }

  /** Une ligne, parenthèses comprises : `(statut == 'Ouvert')` est la même ligne que sans elles. */
  row(): ConditionRow | null {
    if (this.take('punct', '(')) {
      const inner = this.row()
      return inner && this.take('punct', ')') ? inner : null
    }
    if (this.take('kw', 'not')) {
      const field = this.name()
      // `not a == 1` nie la COMPARAISON : ce n'est pas « a est vide ».
      return field && this.ends() ? { field, op: 'unset', value: null } : null
    }
    const field = this.name()
    if (!field) return null
    if (this.ends()) return { field, op: 'set', value: null }
    if (this.take('kw', 'in')) return this.listRow(field, 'in')
    if (this.take('kw', 'not')) return this.take('kw', 'in') ? this.listRow(field, 'not in') : null
    const tok = this.t[this.i++]
    if (tok?.k !== 'op') return null
    const value = this.literal()
    if (value === undefined) return null
    if (value === null) return tok.v === '==' ? { field, op: 'null', value: null } : tok.v === '!=' ? { field, op: 'notnull', value: null } : null
    if (value === '') return null // « vaut le texte vide » n'est ni « est vide » ni une valeur qu'on saisit
    return { field, op: tok.v as ConditionOp, value }
  }

  private listRow(field: string, op: 'in' | 'not in'): ConditionRow | null {
    const value = this.list()
    return value && { field, op, value }
  }

  /** La ligne s'arrête ici : fin du texte, « et », « ou », parenthèse fermante. */
  private ends(): boolean {
    const tok = this.t[this.i]
    return !tok || (tok.k === 'kw' && (tok.v === 'and' || tok.v === 'or')) || (tok.k === 'punct' && tok.v === ')')
  }
}

/** Les lignes d'un texte, ou `null` si ce texte n'a pas cette forme. Un texte vide n'a pas de ligne. */
export function readCondition(text: string): Condition | null {
  if (!text.trim()) return { mode: 'all', rows: [] }
  const tokens = tokenize(text)
  if (!tokens) return null
  const r = new Reader(tokens)
  const first = r.row()
  if (!first) return null
  const rows = [first]
  const mode: ConditionMode = r.take('kw', 'or') ? 'any' : 'all'
  if (mode === 'any' || r.take('kw', 'and')) {
    do {
      const next = r.row()
      if (!next) return null
      rows.push(next)
    } while (r.take('kw', mode === 'any' ? 'or' : 'and'))
  }
  return r.done ? { mode, rows } : null
}

// ── Ce qu'on propose pour un type de champ ──────────────────────────────────

/** Refusés par le serveur dans une condition (les nombres exacts sont des textes : les comparer mentirait). */
const REFUSED: readonly FieldType[] = ['Table', 'Password', 'JSON', 'Decimal', 'Currency']
const NUMBERS: readonly FieldType[] = ['Number', 'Int', 'Percent', 'Rating', 'Duration']
const DATES: readonly FieldType[] = ['Date', 'Datetime', 'Time']
/** Rien à comparer d'utile : on ne demande que « rempli ou non ». */
const FILLED_ONLY: readonly FieldType[] = ['Image', 'Attach', 'TextEditor', 'Code']

export const isDateField = (f: FieldMeta | undefined): boolean => !!f && DATES.includes(f.fieldtype)
/** Un champ réservé (`access`) en est aussi : le serveur refuse qu'une règle le lise. Un nom réservé de la langue ne s'écrirait pas. */
export const usableInCondition = (f: FieldMeta): boolean => !REFUSED.includes(f.fieldtype) && !f.access && !KEYWORDS.has(f.fieldname)

/** Les comparaisons proposées pour ce champ, la plus courante d'abord. */
export function operatorsFor(f: FieldMeta): ConditionOp[] {
  if (f.fieldtype === 'Boolean') return ['set', 'unset']
  if (NUMBERS.includes(f.fieldtype)) return ['==', '!=', '>', '>=', '<', '<=', 'notnull', 'null']
  if (DATES.includes(f.fieldtype)) return ['==', '<', '<=', '>', '>=', 'set', 'unset']
  if (f.fieldtype === 'Select') return ['==', '!=', 'in', 'not in', 'set', 'unset']
  if (FILLED_ONLY.includes(f.fieldtype)) return ['set', 'unset']
  return ['==', '!=', 'set', 'unset']
}

const isWhole = (v: number, low: number, high: number): boolean => Number.isInteger(v) && v >= low && v <= high
/** Les décimales que garde le champ de nombre (`FieldInput`) : au-delà, il arrondirait en silence. */
const isShown = (v: number): boolean => Number(v.toFixed(10)) === v

function numberFits(v: number, f: FieldMeta): boolean {
  if (f.fieldtype === 'Int') return Number.isInteger(v)
  if (f.fieldtype === 'Duration') return isWhole(v, 0, MAX_DURATION)
  if (f.fieldtype === 'Rating') return isWhole(v, 1, f.stars ?? 5)
  return isShown(v) && (f.fieldtype !== 'Percent' || isValidPercent(v))
}
function textFits(v: string, f: FieldMeta): boolean {
  if (f.fieldtype === 'Date') {
    const day = dateFromIso(v)
    return !!day && isoFromDate(day) === v
  }
  if (f.fieldtype === 'Datetime') return isValidDatetime(v)
  if (f.fieldtype === 'Time') return isValidTime(v)
  if (f.fieldtype === 'Color') return COLOR.test(v)
  return f.fieldtype === 'Select' || !/[\r\n]/.test(v) // la valeur se saisit sur une ligne : un retour n'y tiendrait pas
}

/**
 * Cette ligne peut-elle se montrer pour ce champ ? Il faut que son contrôle rende EXACTEMENT la valeur écrite : `pct < 150` s'y lirait 100,
 * une date d'une autre forme s'y lirait vide. Une valeur d'une autre nature (`statut == 5`), ou une liste ailleurs que sur un Select, non plus.
 */
export function rowFits(row: ConditionRow, f: FieldMeta | undefined): boolean {
  if (takesNoValue(row.op)) return true
  if (takesList(row.op)) return f?.fieldtype === 'Select'
  if (!f || !usableInCondition(f)) return true // un champ inconnu se montre comme tel, sa valeur avec lui
  if (f.fieldtype === 'Boolean') return typeof row.value === 'boolean'
  if (NUMBERS.includes(f.fieldtype)) return typeof row.value === 'number' && numberFits(row.value, f)
  return typeof row.value === 'string' && textFits(row.value, f)
}
