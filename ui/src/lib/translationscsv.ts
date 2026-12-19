import { buildCsv } from './csv'
import { decodeCsv } from './csvimport'
import type { TranslationCatalog } from './types'

const HEADERS = ['type', 'key', 'translation']
const SAFE_PREFIX = /^'[=+\-@\t\r]/

function parseRows(text: string): string[][] {
  const rows: string[][] = []
  let row: string[] = []
  let cell = ''
  let quoted = false
  for (let i = 0; i < text.length; i++) {
    const char = text[i]
    if (quoted) {
      if (char === '"' && text[i + 1] === '"') {
        cell += '"'
        i++
      } else if (char === '"') quoted = false
      else cell += char
      continue
    }
    if (char === '"' && cell === '') quoted = true
    else if (char === ';') {
      row.push(cell)
      cell = ''
    } else if (char === '\n' || char === '\r') {
      row.push(cell)
      if (row.some((value) => value !== '')) rows.push(row)
      row = []
      cell = ''
      if (char === '\r' && text[i + 1] === '\n') i++
    } else cell += char
  }
  if (quoted) throw new Error('CSV invalide : guillemet non fermé')
  if (cell || row.length) {
    row.push(cell)
    if (row.some((value) => value !== '')) rows.push(row)
  }
  return rows
}

function unescapeCell(value: string): string {
  return SAFE_PREFIX.test(value) ? value.slice(1) : value
}

export function parseTranslationCsv(bytes: ArrayBuffer | Uint8Array): TranslationCatalog {
  const rows = parseRows(decodeCsv(bytes).replace(/^\uFEFF/, ''))
  const [header, ...values] = rows
  if (!header || header.length !== HEADERS.length || header.some((value, i) => value.toLocaleLowerCase() !== HEADERS[i])) {
    throw new Error('CSV invalide : les colonnes attendues sont type, key, translation')
  }
  const catalog: TranslationCatalog = { messages: {}, context: {} }
  for (const [index, raw] of values.entries()) {
    if (raw.length !== 3) throw new Error(`CSV invalide à la ligne ${index + 2} : 3 colonnes attendues`)
    const [type, source, translation] = raw.map(unescapeCell)
    if (type !== 'message' && type !== 'context') throw new Error(`CSV invalide à la ligne ${index + 2} : type attendu : message ou context`)
    if (!source || !translation) throw new Error(`CSV invalide à la ligne ${index + 2} : clé et traduction obligatoires`)
    const target = type === 'message' ? catalog.messages : catalog.context
    if (source in target) throw new Error(`CSV invalide à la ligne ${index + 2} : clé dupliquée`)
    target[source] = translation
  }
  return catalog
}

export function translationCsv(catalog: TranslationCatalog): string {
  const rows = [
    ...Object.entries(catalog.messages).sort(([a], [b]) => a.localeCompare(b)).map(([key, value]) => ['message', key, value]),
    ...Object.entries(catalog.context).sort(([a], [b]) => a.localeCompare(b)).map(([key, value]) => ['context', key, value]),
  ]
  return buildCsv(HEADERS, rows, [true, true, true])
}