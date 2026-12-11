import { describe, expect, it } from 'vitest'
import { parseTranslationCsv, translationCsv } from '@/lib/translationscsv'

describe('CSV de catalogue de traduction', () => {
  it('fait l’aller-retour des textes partagés et contextualisés, y compris les séparateurs et retours de ligne', () => {
    const catalog = {
      messages: { 'Invoice; number': 'Numéro de facture\nclient', '=Source': '=Valeur' },
      context: { 'Stock Entry|Purpose': 'Motif; de mouvement' },
    }
    expect(parseTranslationCsv(new TextEncoder().encode(translationCsv(catalog)))).toEqual(catalog)
  })

  it('refuse une colonne manquante, un type inconnu et des clés répétées', () => {
    expect(() => parseTranslationCsv(new TextEncoder().encode('source;translation\na;b\n'))).toThrow('colonnes attendues')
    expect(() => parseTranslationCsv(new TextEncoder().encode('type;key;translation\nother;a;b\n'))).toThrow('type attendu')
    expect(() => parseTranslationCsv(new TextEncoder().encode('type;key;translation\nmessage;a;b\nmessage;a;c\n'))).toThrow('clé dupliquée')
  })
})