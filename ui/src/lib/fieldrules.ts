/** Les règles des types de champ simples, MIROIR de `fieldtypes.py` : le Desk refuse avant l'envoi ce que le serveur refuserait. */
import { dateFromUtc } from './datetime'

export const COLOR = /^#[0-9a-f]{6}$/
const EMAIL = /^[^@\s,;<>()[\]\\"]{1,64}@[^@\s,;<>()[\]\\"]{1,190}\.[^@\s,;<>()[\]\\"]{2,63}$/
const PHONE = /^\+?[0-9 ().-]{4,25}$/
const URL_RE = /^https?:\/\/[^\s<>"']{1,2040}$/i
export const MAX_LONG_TEXT = 100_000

export type TextFormat = 'email' | 'phone' | 'url' | 'ean13' | 'upc' | 'code39' | 'code128'

const CODE39 = /^[0-9A-Z\-\. $/+%]{1,48}$/
const CODE128 = /^[\x20-\x7e]{1,48}$/

/** Le chiffre de contrôle mod 10 (EAN-13 : poids 1,3… ; UPC-A : poids 3,1…) sur tous les chiffres sauf le dernier. */
function checkDigit(value: string, first: number): boolean {
  const data = value.slice(0, -1)
  const sum = data.split('').reduce((acc, d, i) => acc + Number(d) * (i % 2 === 0 ? first : 4 - first), 0)
  return (10 - (sum % 10)) % 10 === Number(value[value.length - 1])
}

export function isValidFormat(format: TextFormat, v: string): boolean {
  if (format === 'email') return v.length <= 254 && EMAIL.test(v)
  if (format === 'phone') return PHONE.test(v) && (v.match(/\d/g)?.length ?? 0) >= 4
  if (format === 'ean13') return /^\d{13}$/.test(v) && checkDigit(v, 1)
  if (format === 'upc') return /^\d{12}$/.test(v) && checkDigit(v, 3)
  if (format === 'code39') return CODE39.test(v)
  if (format === 'code128') return CODE128.test(v)
  return URL_RE.test(v)
}

export const isValidRating = (v: unknown, stars: number): boolean => typeof v === 'number' && Number.isInteger(v) && v >= 0 && v <= stars

/** Un Datetime canonique (`AAAA-MM-JJThh:mm:ssZ`) qui EXISTE (le 30 février est refusé). */
export const isValidDatetime = (v: unknown): boolean => {
  const d = dateFromUtc(typeof v === 'string' ? v : null)
  return !!d && typeof v === 'string' && d.toISOString().slice(0, 19) + 'Z' === v
}

/** Le lien qu'un texte formaté ouvre : `mailto:`, `tel:` ou l'adresse web ; jamais un autre schéma. `null` si la valeur n'est pas valide. */
export function hrefFor(format: TextFormat | undefined, v: string): string | null {
  if (!format || !isValidFormat(format, v)) return null
  if (format === 'email') return `mailto:${v}`
  if (format === 'phone') return `tel:${v.replace(/[^\d+]/g, '')}`
  if (format === 'url') return v
  return null // un code-barres est une valeur, pas un lien
}

export const MAX_INT = Number.MAX_SAFE_INTEGER
export const MAX_PASSWORD = 1000
export const MAX_JSON_BYTES = 100_000
const TIME = /^([01]\d|2[0-3]):[0-5]\d:[0-5]\d$/

export const isValidInt = (v: unknown): boolean => typeof v === 'number' && Number.isInteger(v) && Math.abs(v) <= MAX_INT
export const isValidPercent = (v: unknown): boolean => typeof v === 'number' && Number.isFinite(v) && v >= 0 && v <= 100
export const isValidTime = (v: unknown): boolean => typeof v === 'string' && TIME.test(v)
/** `hh:mm` (ce que rend un champ d'heure sans secondes) -> `hh:mm:ss`. Le reste est rendu tel quel. */
export const normalizeTime = (v: string): string => (/^([01]\d|2[0-3]):[0-5]\d$/.test(v) ? `${v}:00` : v)

/** Un texte JSON qui est un objet ou un tableau, de taille raisonnable (le serveur refuse le reste). */
export function isValidJsonText(v: unknown): boolean {
  if (typeof v !== 'string' || v.length > MAX_JSON_BYTES) return false
  try {
    const parsed: unknown = JSON.parse(v)
    return typeof parsed === 'object' && parsed !== null
  } catch {
    return false
  }
}
