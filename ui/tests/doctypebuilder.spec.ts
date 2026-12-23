import { describe, expect, it } from 'vitest'
import {
  addField, assemble, boardOf, typedDefault, emptyDefinition, fieldnameOf, optionsKind, patchField, pickersFor, permEntries, permMode, permRows, PERM_ACTIONS, removeField, renameField, retypeField, uniqueName, withPermEntries, withPermRows, yamlFileName,
  type DevDefinition,
} from '@/lib/doctypebuilder'
import { moveField, placed, unplace } from '@/lib/formbuilder'

const DEF: DevDefinition = {
  schema_version: 1, name: 'Stock Entry', label: 'Mouvement', module: 'stock', title_field: 'ref', naming: { field: 'ref' },
  hooks: { validate: ['stock.check'] }, // ce que le constructeur n'édite pas voyage tel quel
  fields: [
    { fieldname: 'ref', fieldtype: 'Text', label: 'Référence', required: true },
    { fieldname: 'qty', fieldtype: 'Int' },
    { fieldname: 'kind', fieldtype: 'Text' },
    { fieldname: 'target', fieldtype: 'DynamicLink', options: 'kind' },
    { fieldname: 'copy', fieldtype: 'Text', fetch_from: 'ref.label' },
    { fieldname: 'secret', fieldtype: 'Text', hidden: true },
  ],
}

describe('le constructeur de DocTypes (mode développeur)', () => {
  it('un nom de champ se tire d’un libellé, sans collision', () => {
    expect(fieldnameOf('Date d’échéance')).toBe('date_d_echeance')
    expect(fieldnameOf('2e adresse')).toBe('f_2e_adresse')
    expect(fieldnameOf('  ')).toBe('')
    expect(uniqueName('qty', ['qty', 'qty_2'])).toBe('qty_3')
    expect(yamlFileName(DEF)).toBe('stock_entry.yaml')
  })

  it('un type neuf a un champ obligatoire (un type sans champ est refusé) ; sans disposition, tous les champs visibles sont placés', () => {
    expect(emptyDefinition().fields).toHaveLength(1)
    expect(placed(boardOf(DEF))).toEqual(['ref', 'qty', 'kind', 'target', 'copy']) // pas le champ masqué
  })

  it('ajouter un champ : nommé d’après son libellé, prêt pour son type', () => {
    const { def, name } = addField(DEF, 'Select', 'Qté')
    expect(name).toBe('qte')
    expect(def.fields.at(-1)).toEqual({ fieldname: 'qte', fieldtype: 'Select', label: 'Qté', options: ['Option 1', 'Option 2'] })
    expect(addField(DEF, 'Decimal').def.fields.at(-1)).toMatchObject({ fieldtype: 'Decimal', decimals: 2 })
    expect(addField(DEF, 'Int', 'Qty').name).toBe('qty_2')
  })

  it('une propriété vide est retirée : le YAML ne garde que ce qui compte', () => {
    let def = patchField(DEF, 'qty', { required: true, label: 'Quantité', description: '' })
    expect(def.fields[1]).toEqual({ fieldname: 'qty', fieldtype: 'Int', required: true, label: 'Quantité' })
    def = patchField(def, 'qty', { required: false, label: '' })
    expect(def.fields[1]).toEqual({ fieldname: 'qty', fieldtype: 'Int' })
    expect(patchField(DEF, 'qty', { fieldname: 'x' }).fields[1]!.fieldname).toBe('qty') // un renommage passe par renameField
  })

  it('changer de type emporte ce qui était propre à l’ancien', () => {
    const select = retypeField(DEF, 'qty', 'Select')
    expect(select.fields[1]).toEqual({ fieldname: 'qty', fieldtype: 'Select', options: ['Option 1', 'Option 2'] })
    expect(retypeField(select, 'qty', 'Date').fields[1]).toEqual({ fieldname: 'qty', fieldtype: 'Date' })
  })

  it('renommer un champ le renomme PARTOUT : disposition, titre, nommage, fetch_from, DynamicLink', () => {
    const got = renameField(DEF, boardOf(DEF), 'ref', 'code')!
    expect(got.def.title_field).toBe('code')
    expect(got.def.naming).toEqual({ field: 'code' })
    expect(got.def.fields.find((f) => f.fieldname === 'copy')!.fetch_from).toBe('code.label')
    expect(placed(got.board)).toContain('code')
    expect(renameField(DEF, boardOf(DEF), 'kind', 'type')!.def.fields.find((f) => f.fieldname === 'target')!.options).toBe('type')
    // Refusés : un nom pris, invalide, ou inchangé.
    expect(renameField(DEF, boardOf(DEF), 'ref', 'qty')).toBeNull()
    expect(renameField(DEF, boardOf(DEF), 'ref', 'Code!')).toBeNull()
    expect(renameField(DEF, boardOf(DEF), 'ref', 'ref')).toBeNull()
  })

  it('les index déclarés suivent un champ renommé, et partent avec un champ supprimé', () => {
    const def = { ...DEF, indexes: [['ref', 'kind'], ['kind']] }
    expect(renameField(def, boardOf(def), 'ref', 'code')!.def.indexes).toEqual([['code', 'kind'], ['kind']])
    expect(removeField(def, boardOf(def), 'ref').def.indexes).toEqual([['kind']])
    expect('indexes' in removeField(def, boardOf(def), 'kind').def).toBe(false)
    expect('indexes' in renameField(DEF, boardOf(DEF), 'ref', 'code')!.def).toBe(false)
  })

  it('supprimer un champ retire ce qui le citait', () => {
    const got = removeField(DEF, boardOf(DEF), 'ref')
    expect(got.def.fields.map((f) => f.fieldname)).not.toContain('ref')
    expect(got.def.title_field).toBeUndefined()
    expect(got.def.naming).toBeUndefined()
    expect(placed(got.board)).not.toContain('ref')
  })

  it('assembler : la disposition du tableau, sans champ masqué ni disparu ; le reste de la définition intact', () => {
    let board = moveField(boardOf(DEF), 'qty', { tab: 0, section: 0, column: 0, index: 0 })
    board = moveField(unplace(board, 'copy'), 'copy', { tab: 0, section: 0, column: 0, index: 99 })
    const def = patchField(DEF, 'kind', { hidden: true })
    const out = assemble(def, board)
    expect(out.layout![0]!.columns[0]).toEqual(['qty', 'ref', 'target', 'copy'])
    expect(out.hooks).toEqual({ validate: ['stock.check'] })
    expect(assemble(DEF, unplace(unplace(unplace(unplace(unplace(boardOf(DEF), 'ref'), 'qty'), 'kind'), 'target'), 'copy')).layout).toBeUndefined()
  })

  it('assembler : un type enfant (`istable`) n\'émet jamais de disposition', () => {
    const def: DevDefinition = { ...DEF, istable: true }
    const out = assemble(def, boardOf(def))
    expect(out.layout).toBeUndefined()
    expect(out.fields.length).toBeGreaterThan(0)
  })

  it('le sens de `options` selon le type', () => {
    expect(['Select', 'Link', 'Table', 'DynamicLink', 'Text'].map((t) => optionsKind(t as never))).toEqual(['values', 'doctype', 'child', 'typeField', null])
  })

  it('la valeur par défaut tapée prend le type du champ', () => {
    expect(typedDefault('Int', ' 12 ')).toBe(12)
    expect(typedDefault('Number', '2.5')).toBe(2.5)
    expect(typedDefault('Int', 'abc')).toBe('abc') // le serveur dira pourquoi
    expect(typedDefault('Decimal', '12.50')).toBe('12.50') // un décimal reste une chaîne exacte
    expect(typedDefault('Date', 'today')).toBe('today')
    expect(typedDefault('Text', '  ')).toBeUndefined()
  })

  it('les droits : absent = convention, `[]` = personne, une liste = des grants ; `if_owner` fait un objet', () => {
    const def: DevDefinition = { ...DEF, permissions: { read: ['sales:invoice:read', { grant: 'stock:item:read', if_owner: true }], write: [] } }
    expect(permMode(def, 'read')).toBe('custom')
    expect(permMode(def, 'write')).toBe('closed')
    expect(permMode(def, 'delete')).toBe('default')
    expect(permEntries(def, 'read')).toHaveLength(2)
    expect(permRows(permEntries(def, 'read'))).toEqual([
      { grant: 'sales:invoice:read', if_owner: false },
      { grant: 'stock:item:read', if_owner: true },
    ])
    // Le mode « défaut » retire la clé ; `permissions` disparaît s'il ne reste rien.
    const cleared = withPermEntries(withPermEntries(def, 'read', null), 'write', null)
    expect(permEntries(cleared, 'read')).toBeUndefined()
    expect(cleared.permissions).toBeUndefined()
    // Les lignes de l'écran : un grant seul reste une chaîne, `if_owner` un objet ; les vides sont ignorées.
    const edited = withPermRows(def, 'create', [
      { grant: '@authenticated', if_owner: false },
      { grant: 'system:system_settings:write', if_owner: true },
      { grant: '', if_owner: false },
    ])
    expect((edited.permissions as Record<string, unknown>).create).toEqual(['@authenticated', { grant: 'system:system_settings:write', if_owner: true }])
    expect(PERM_ACTIONS).toContain('submit')
    expect(PERM_ACTIONS).toContain('email')
  })
})

describe('les aides à la saisie d’un champ (`picker`)', () => {
  const RULE = { ...DEF, fields: [{ fieldname: 'kind', fieldtype: 'Text', picker: 'doctype' }, { fieldname: 'watched', fieldtype: 'Text', picker: 'field', picker_from: 'kind', picker_types: ['Date'] }] } as DevDefinition

  it('seulement celles que le schéma admet : du texte, et deux dans une ligne', () => {
    expect(pickersFor('Text', false)).toContain('condition')
    expect(pickersFor('LongText', false)).toEqual(['template'])
    expect(pickersFor('Text', true)).toEqual(['doctype', 'member'])
    expect(pickersFor('Link', false)).toEqual([])
  })

  it('renommer le champ du type suit dans `picker_from` ; changer de type retire l’aide', () => {
    expect(renameField(RULE, boardOf(RULE), 'kind', 'target')!.def.fields[1]!.picker_from).toBe('target')
    expect(retypeField(RULE, 'watched', 'Int').fields[1]).toEqual({ fieldname: 'watched', fieldtype: 'Int' })
  })
})
