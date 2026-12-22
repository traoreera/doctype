import { describe, expect, it } from 'vitest'
import vectors from '../../tests/vectors/condition_rows.json'
import { operatorsFor, readCondition, rowFits, usableInCondition, writeCondition, writeRow, type Condition, type ConditionRow } from '@/lib/conditions'
import type { FieldMeta, FieldType } from '@/lib/types'

// pytest (`tests/unit/test_condition_rows.py`) lit le même fichier avec l'analyseur du SERVEUR : ce que le Desk écrit veut dire là-bas ce que ses lignes montrent.
const f = (fieldtype: FieldType, o: Partial<FieldMeta> = {}): FieldMeta => ({ fieldname: 'x', fieldtype, required: false, hidden: false, in_list_view: false, ...o })

describe('le texte d’une condition : relu en lignes, récrit à l’identique', () => {
  it.each(vectors.cases)('$text', (c) => {
    const condition = { mode: c.mode, rows: c.rows } as Condition
    expect(readCondition(c.text)).toEqual(condition)
    const written = c.written ?? c.text
    expect(writeCondition(condition)).toBe(written)
    expect(readCondition(written)).toEqual(condition)
  })

  it.each(vectors.by_hand)('reste écrit à la main : $text', (c) => {
    expect(readCondition(c.text)).toBeNull()
  })

  it('un texte vide n’a pas de ligne, et aucune ligne n’écrit rien', () => {
    expect(readCondition('  ')).toEqual({ mode: 'all', rows: [] })
    expect(writeCondition({ mode: 'any', rows: [] })).toBeNull()
  })

  it('une ligne incomplète n’est pas écrite : ni champ, ni valeur, ni nombre que la langue ne sait pas dire', () => {
    const row = (o: Partial<ConditionRow>): ConditionRow => ({ field: 'x', op: '==', value: 'a', ...o })
    for (const r of [row({ field: '' }), row({ value: null }), row({ value: '' }), row({ op: 'in', value: [] }), row({ value: NaN }), row({ value: Infinity }), row({ value: 2 ** 53 + 2 })]) expect(writeRow(r)).toBeNull()
    expect(writeCondition({ mode: 'all', rows: [row({ value: null }), row({})] })).toBe("x == 'a'")
  })
})

describe('ce qu’on propose pour un champ', () => {
  it('pas de champ que le serveur refuse, ni réservé, ni nommé comme un mot de la langue', () => {
    for (const type of ['Table', 'Password', 'JSON', 'Decimal', 'Currency'] as const) expect(usableInCondition(f(type))).toBe(false)
    expect(usableInCondition(f('Text', { access: 'read' }))).toBe(false)
    expect(usableInCondition(f('Text', { fieldname: 'in' }))).toBe(false)
    expect(usableInCondition(f('Text'))).toBe(true)
  })

  it('les comparaisons suivent le type', () => {
    expect(operatorsFor(f('Boolean'))).toEqual(['set', 'unset'])
    expect(operatorsFor(f('Select'))).toContain('in')
    expect(operatorsFor(f('Text'))).not.toContain('>')
    expect(operatorsFor(f('Date'))).toContain('<=')
  })

  it('une valeur d’une autre nature que le champ ne se montre pas en ligne ; un champ inconnu, si', () => {
    expect(rowFits({ field: 'x', op: '==', value: 5 }, f('Select'))).toBe(false)
    expect(rowFits({ field: 'x', op: 'in', value: ['a'] }, f('Text'))).toBe(false)
    expect(rowFits({ field: 'x', op: '==', value: 5 }, f('Int'))).toBe(true)
    expect(rowFits({ field: 'x', op: '==', value: 5 }, undefined)).toBe(true)
  })

  it.each<[FieldType, (string | number)[], (string | number)[]]>([
    ['Int', [3, -2], [2.5]],
    ['Number', [2.5, 0.1234567891, 9007199254740992], [0.12345678912]],
    ['Percent', [0, 12.5, 100], [150, -1]],
    ['Duration', [0, 5400], [-60, 1.5, 4e9]],
    ['Rating', [1, 5], [0, 4.5, 9]],
    ['Date', ['2026-02-28'], ['01/02/2026', '2026-02-30', '2026-1-1', '2026-01-01T00:00:00Z']],
    ['Datetime', ['2026-01-01T08:30:00Z'], ['2026-01-01', '2026-01-01T08:30:00']],
    ['Time', ['09:00:00'], ['9:00', '09:00']],
    ['Color', ['#ff0000'], ['#FF0000', 'rouge']],
    ['Text', ["L'été"], ['deux\nlignes']],
    ['Select', ['retirée du type'], []],
  ])('%s : seules les valeurs que son contrôle montre telles quelles se lisent en ligne', (type, shown, byHand) => {
    const fits = (value: string | number) => rowFits({ field: 'x', op: '==', value }, f(type))
    expect(shown.filter((v) => !fits(v))).toEqual([])
    expect(byHand.filter(fits)).toEqual([])
  })

  it('une note se juge sur le nombre d’étoiles du champ', () => {
    expect(rowFits({ field: 'x', op: '==', value: 9 }, f('Rating', { stars: 10 }))).toBe(true)
  })
})
