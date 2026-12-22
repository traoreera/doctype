import AutoComplete from 'primevue/autocomplete'
import MultiSelect from 'primevue/multiselect'
import Select from 'primevue/select'
import { afterEach, describe, expect, it } from 'vitest'
import { defineComponent, h, ref } from 'vue'
import type { VueWrapper } from '@vue/test-utils'
import CellValue from '@/components/CellValue.vue'
import FieldInput from '@/components/FieldInput.vue'
import QuickEntryDialog from '@/components/QuickEntryDialog.vue'
import TableField from '@/components/TableField.vue'
import { insertVariable, pickableDoctypes, pickableFields, pickerTarget, templateParts } from '@/lib/pickers'
import type { ChildMeta, DocTypeMeta, DocTypeSummary, FieldMeta, Person } from '@/lib/types'
import { useMeta } from '@/stores/meta'
import { useSession } from '@/stores/session'
import { flushPromises, mountWith, TASK, unmountAll, vi } from './views-fixtures'

const f = (o: Partial<FieldMeta> & Pick<FieldMeta, 'fieldname' | 'fieldtype'>): FieldMeta => ({ required: false, hidden: false, in_list_view: false, ...o })
const text = (picker: FieldMeta['picker'], o: Partial<FieldMeta> = {}) => f({ fieldname: 'champ', label: 'Champ', fieldtype: 'Text', picker, ...o })

const ORDER: DocTypeMeta = {
  ...TASK,
  name: 'Sales Order',
  label: 'Commande',
  fields: [
    ...TASK.fields,
    f({ fieldname: 'urgent', label: 'Urgent', fieldtype: 'Boolean' }),
    f({ fieldname: 'lines', label: 'Lignes', fieldtype: 'Table', options: 'X' }),
    f({ fieldname: 'secret', label: 'Secret', fieldtype: 'Password' }),
    f({ fieldname: 'salary', label: 'Salaire', fieldtype: 'Number', access: 'read' }),
    f({ fieldname: 'approver', label: 'Responsable', fieldtype: 'Text' }),
    f({ fieldname: 'internal', label: 'Interne', fieldtype: 'Text', hidden: true }),
    f({ fieldname: 'rate', label: 'Remise', fieldtype: 'Percent' }),
    f({ fieldname: 'lasts', label: 'Durée', fieldtype: 'Duration' }),
  ],
}
const type = (name: string, label: string, o: Partial<DocTypeSummary> = {}): DocTypeSummary => ({ name, label, module: 'sales_team', ...o })
const TYPES = [type('Task', 'Tâche', { module: 'shop' }), type('Sales Order', 'Commande', { icon: 'receipt' }), type('Settings', 'Réglages', { single: true }), type('Member', 'Membre', { virtual: true }), type('Notification Rule', 'Règle')]
const BOB: Person = { id: 'u-bob', email: 'bob@acme.test', name: 'bob@acme.test' }

/** Un champ dans un conteneur qui garde sa valeur, comme la fiche. */
async function field(meta: FieldMeta, start: unknown = null, extra: Record<string, unknown> = {}, api: Record<string, unknown> = {}) {
  const value = ref<unknown>(start)
  const attrs = ref<Record<string, unknown>>(extra)
  const Host = defineComponent({ setup: () => () => h(FieldInput, { field: meta, modelValue: value.value, inputId: 'champ', ...attrs.value, 'onUpdate:modelValue': (v: unknown) => (value.value = v) }) })
  const { w } = mountWith(Host, {}, {
    doctypes: vi.fn(async () => TYPES),
    meta: vi.fn(async (d: string) => {
      if (d === 'Sales Order') return ORDER
      if (d === 'Task') return TASK
      if (d === 'Sans montant') return { ...TASK, name: d, fields: TASK.fields.filter((x) => x.fieldtype !== 'Decimal') }
      throw new Error('introuvable')
    }),
    people: vi.fn(async () => [BOB]),
    ...api,
  })
  // Le composant d'une aide est chargé à la demande.
  await vi.waitFor(() => expect(w.find('.picker').exists()).toBe(true))
  await flushPromises()
  return { w, value, attrs }
}
const note = (w: VueWrapper) => w.find('[data-testid="picker-note"]')
const labels = (w: VueWrapper) => (w.findComponent(Select).props('options') as { label: string }[]).map((o) => o.label)
const choose = (c: VueWrapper, v: unknown) => c.vm.$emit('update:modelValue', v)

afterEach(() => {
  unmountAll()
  document.body.innerHTML = ''
})

describe('un type de document se choisit par son libellé', () => {
  it('propose les types qui ont une liste, montre le module, garde le nom technique', async () => {
    const { w, value } = await field(text('doctype'), null, { doctype: 'Notification Rule' })
    expect(labels(w)).toEqual(['Commande', 'Réglages', 'Tâche']) // ni type virtuel, ni la règle elle-même
    expect((w.findComponent(Select).props('options') as { hint: string }[])[0]!.hint).toBe('Sales team')
    choose(w.findComponent(Select), 'Sales Order')
    await flushPromises()
    expect(value.value).toBe('Sales Order')
    expect(w.find('[role="combobox"]').text()).toBe('Commande')
    expect(w.find('[role="combobox"]').attributes('aria-label')).toBe('Champ : Commande')
  })

  it('un réglage se propose à une règle de notification, et à elle seule ; déjà gardé ailleurs, il se lit par son libellé', async () => {
    const rule = await field(text('doctype'), 'Settings', { doctype: 'Notification Rule' })
    expect(labels(rule.w)).toEqual(['Commande', 'Réglages', 'Tâche'])
    expect(rule.w.find('[role="combobox"]').text()).toBe('Réglages')
    expect(note(rule.w).exists()).toBe(false)
    const other = await field(text('doctype'), 'Settings', { doctype: 'Assignment Rule' })
    expect(labels(other.w)).toEqual(['Réglages', 'Commande', 'Règle', 'Tâche'])
    expect(other.w.find('[role="combobox"]').text()).toBe('Réglages')
    expect(note(other.w).exists()).toBe(false)
    expect(labels((await field(text('doctype'), null, { doctype: 'Assignment Rule' })).w)).toEqual(['Commande', 'Règle', 'Tâche'])
  })

  it('un nom gardé qu’on ne connaît pas reste visible, choisi, et le dit', async () => {
    const { w, value } = await field(text('doctype'), 'Vieux Type')
    expect(w.find('[role="combobox"]').text()).toBe('Vieux Type')
    expect(note(w).text()).toContain('inconnu')
    expect(value.value).toBe('Vieux Type')
  })

  it('la liste ne se lit pas : le champ se tape comme avant', async () => {
    const { w, value } = await field(text('doctype'), null, {}, { doctypes: vi.fn(async () => Promise.reject(new Error('panne'))) })
    await w.find('input#champ').setValue('Task')
    expect(value.value).toBe('Task')
    expect(note(w).text()).toContain('nom technique')
  })

  it('dans une liste ou une fiche en lecture, le type se lit par son libellé', async () => {
    const { w } = mountWith(CellValue, { field: text('doctype'), value: 'Sales Order', text: 'Sales Order' })
    useMeta().summaries = TYPES
    await flushPromises()
    expect(w.text()).toBe('Commande')
  })

  it('une aide que ce Desk ne connaît pas laisse la zone de texte', () => {
    const { w } = mountWith(FieldInput, { field: text('futur' as never), modelValue: 'x', inputId: 'champ' })
    expect((w.find('input#champ').element as HTMLInputElement).value).toBe('x')
  })
})

describe('un champ du type choisi', () => {
  const meta = text('field', { picker_from: 'document_type' })

  it('sans type : rien à choisir, et on dit pourquoi, sans perdre la valeur', async () => {
    const { w, value } = await field(meta, 'approver', { pickerTarget: null })
    expect(w.findComponent(Select).props('disabled')).toBe(true)
    expect(note(w).text()).toBe('Choisissez d’abord le type de document.')
    expect(value.value).toBe('approver')
  })

  it('propose les champs par libellé : ni table, ni secret, ni réservé, ni masqué', async () => {
    const { w } = await field(meta, null, { pickerTarget: 'Sales Order' })
    expect(labels(w)).toEqual(['Titre', 'État', 'Priorité', 'Début', 'Fin', 'Heures', 'Coût', 'Urgent', 'Responsable', 'Remise', 'Durée'])
  })

  it('`picker_types` borne la liste', async () => {
    const { w } = await field({ ...meta, picker_types: ['Text'] }, null, { pickerTarget: 'Sales Order' })
    expect(labels(w)).toEqual(['Titre', 'Responsable'])
  })

  it('changer de type garde un champ devenu faux, et le montre comme inconnu', async () => {
    const { w, value, attrs } = await field(meta, 'approver', { pickerTarget: 'Sales Order' })
    expect(w.find('[role="combobox"]').text()).toBe('Responsable')
    expect(note(w).exists()).toBe(false)
    attrs.value = { pickerTarget: 'Task' }
    await flushPromises()
    expect(value.value).toBe('approver')
    expect(w.find('[role="combobox"]').text()).toBe('approver')
    expect(note(w).text()).toContain('n’existe pas dans ce type')
  })
})

describe('un membre', () => {
  it('se cherche pour le type de la fiche et garde son e-mail, l’identifiant à défaut', async () => {
    const people = vi.fn(async () => [BOB])
    const { w, value } = await field(text('member', { format: 'email' }), null, { doctype: 'Notification Rule' }, { people })
    const auto = w.findComponent(AutoComplete)
    auto.vm.$emit('complete', { query: ' bo ' })
    await flushPromises()
    expect(people).toHaveBeenCalledWith('Notification Rule', 'bo')
    expect(auto.props('suggestions')).toEqual([BOB])
    choose(auto, BOB)
    expect(value.value).toBe('bob@acme.test')
    choose(auto, { id: 'u-x', email: null, name: 'X' })
    expect(value.value).toBe('u-x')
  })

  it('une réponse tardive n’écrase pas celle de ce qui est tapé, même quand elle échoue', async () => {
    const wait: Record<string, { ok: (p: Person[]) => void; fail: (e: Error) => void }> = {}
    const people = vi.fn((_d: string, s: string) => new Promise<Person[]>((ok, fail) => (wait[s] = { ok, fail })))
    const { w } = await field(text('member'), null, { doctype: 'Notification Rule' }, { people })
    const auto = w.findComponent(AutoComplete)
    for (const query of ['a', 'al', 'bob']) auto.vm.$emit('complete', { query })
    wait.bob!.ok([BOB])
    await flushPromises()
    wait.al!.ok([{ id: 'u-al', email: 'alice@acme.test', name: 'Alice' }])
    wait.a!.fail(new Error('panne'))
    await flushPromises()
    expect(auto.props('suggestions')).toEqual([BOB])
  })

  it('la saisie libre est gardée, et vider rend vide', async () => {
    const { w, value } = await field(text('member'), null, { doctype: 'Notification Rule' }, { people: vi.fn(async () => Promise.reject(new Error('pas d’annuaire'))) })
    await w.find('input#champ').setValue('eve@acme.test')
    expect(value.value).toBe('eve@acme.test')
    await w.find('input#champ').setValue('')
    expect(value.value).toBeNull()
  })

  it('« Moi » en un clic, dans une ligne de table aussi', async () => {
    const child: ChildMeta = { name: 'Recipient', fields: [text('member', { fieldname: 'email', label: 'E-mail', in_list_view: true })] }
    const people = vi.fn(async () => [BOB])
    const { w } = mountWith(TableField, { field: f({ fieldname: 'recipients', fieldtype: 'Table', options: 'Recipient' }), child, modelValue: [{ email: null }], required: false, readOnly: false, errors: {}, formId: 'f', parentValues: {}, doctype: 'Notification Rule' }, { people })
    const charge = btoa(JSON.stringify({ sub: 'u-me', email: 'me@acme.test', exp: 9999999999 })).replace(/=+$/, '')
    ;(useSession() as unknown as { token: string }).token = `x.${charge}.y`
    await vi.waitFor(() => expect(w.find('[data-testid="member-me"]').exists()).toBe(true))
    await w.find('[data-testid="member-me"]').trigger('click')
    expect(w.emitted('cell')).toEqual([[0, 'email', 'me@acme.test']])
    w.findComponent(AutoComplete).vm.$emit('complete', { query: 'b' })
    await flushPromises()
    expect(people).toHaveBeenCalledWith('Notification Rule', 'b')
  })
})

describe('une condition en lignes', () => {
  const meta = text('condition', { picker_from: 'document_type' })
  const on = { pickerTarget: 'Sales Order' }
  const line = (w: VueWrapper, i: number) => w.find(`[data-testid="condition-line-${i}"]`)
  const part = (w: VueWrapper, i: number, name: string) => (line(w, i).findAllComponents(Select) as VueWrapper[]).find((s) => s.attributes('data-part') === name)!

  it('se construit en choisissant : champ, comparaison, valeur du bon type', async () => {
    const { w, value } = await field(meta, null, on)
    expect(w.find('[data-testid="condition-none"]').text()).toContain('tous les documents')
    await w.find('[data-testid="condition-add"]').trigger('click')
    choose(part(w, 0, 'field'), 'state')
    await flushPromises()
    expect(value.value).toBeNull() // pas de valeur : la ligne ne compte pas encore, et le dit
    expect(line(w, 0).find('[data-testid="condition-incomplete"]').exists()).toBe(true)
    const values = line(w, 0).find('.condition-value').findComponent(Select)
    expect((values.props('options') as { value: string }[]).map((o) => o.value)).toEqual(['À faire', 'En cours', 'Fait'])
    choose(values, 'En cours')
    await flushPromises()
    expect(value.value).toBe("state == 'En cours'")

    await w.find('[data-testid="condition-add"]').trigger('click')
    choose(part(w, 1, 'field'), 'urgent')
    await flushPromises()
    expect(value.value).toBe("state == 'En cours' and urgent") // un champ coché n'attend pas de valeur
    choose(w.findAllComponents(Select).find((s) => s.attributes('data-testid') === 'condition-mode')!, 'any')
    choose(part(w, 1, 'op'), 'unset')
    await flushPromises()
    expect(value.value).toBe("state == 'En cours' or not urgent")

    choose(part(w, 0, 'op'), 'in')
    await flushPromises()
    choose(line(w, 0).findComponent(MultiSelect), ['En cours', 'Fait'])
    await line(w, 1).find('button.condition-remove').trigger('click')
    expect(value.value).toBe("state in ['En cours', 'Fait']")
  })

  it('relit ce qui est enregistré ; ne propose aucun champ que le serveur refuse', async () => {
    const { w } = await field(meta, "hours >= 3 and approver != 'L\\'été'", on)
    expect((line(w, 0).find('.condition-value input').element as HTMLInputElement).value).toBe('3')
    expect((line(w, 1).find('.condition-value input').element as HTMLInputElement).value).toBe('L\'été')
    const names = ((part(w, 0, 'field') as VueWrapper<InstanceType<typeof Select>>).props('options') as { value: string }[]).map((o) => o.value)
    for (const refused of ['cost', 'lines', 'secret', 'salary', 'internal']) expect(names).not.toContain(refused)
  })

  it.each(["state == 'Fait' and urgent or hours > 2", 'state == 5', 'cost > 10 and', 'state = ouvert'])('ce qui ne se dit pas en lignes reste tel quel, modifiable à la main : %s', async (written) => {
    const { w, value } = await field(meta, written, on)
    const input = w.find('[data-testid="condition-text"]')
    expect((input.element as HTMLInputElement).value).toBe(written)
    expect(w.find('[data-testid="condition-note"]').text()).toContain('écrite à la main')
    expect(value.value).toBe(written) // rien n'est récrit d'office
    await input.setValue('urgent')
    expect(value.value).toBe('urgent')
    expect(w.find('[data-testid="condition-text"]').exists()).toBe(true) // on ne lui retire pas la main pendant qu'il écrit
    await w.find('[data-testid="condition-rows"]').trigger('click')
    expect(line(w, 0).exists()).toBe(true)
  })

  it('revalider le champ déjà choisi garde sa comparaison et sa valeur', async () => {
    const { w, value } = await field(meta, "prio == 'Haute' and hours > 3", on)
    choose(part(w, 0, 'field'), 'prio')
    await flushPromises()
    expect(value.value).toBe("prio == 'Haute' and hours > 3")
    choose(part(w, 1, 'field'), 'approver') // un autre champ, lui, repart sans valeur
    await flushPromises()
    expect(value.value).toBe("prio == 'Haute'")
  })

  it('une durée se tape en h:mm sans que les lignes disparaissent en chemin', async () => {
    const { w, value } = await field(meta, 'lasts > 60', on)
    const seen: unknown[] = []
    for (const typed of ['1', '1:', '1:3', '1:30']) {
      await w.find('[data-testid="condition-line-0"] .condition-value input').setValue(typed)
      seen.push(value.value)
    }
    expect(seen).toEqual(['lasts > 1', null, 'lasts > 3780', 'lasts > 5400'])
    expect(w.find('[data-testid="condition-text"]').exists()).toBe(false)
  })

  it.each(['rate < 150', "start >= '01/02/2026'", 'lasts > 1.5'])('une valeur que le contrôle montrerait autrement reste écrite à la main : %s', async (written) => {
    const { w, value } = await field(meta, written, on)
    expect((w.find('[data-testid="condition-text"]').element as HTMLInputElement).value).toBe(written)
    expect(value.value).toBe(written)
  })

  it('dit pourquoi un montant ne se propose pas, dès qu’on cherche un champ', async () => {
    const { w, attrs } = await field(meta, null, on)
    expect(w.find('[data-testid="condition-amounts"]').exists()).toBe(false)
    await w.find('[data-testid="condition-add"]').trigger('click')
    expect(w.find('[data-testid="condition-amounts"]').text()).toContain('montants')
    attrs.value = { pickerTarget: 'Sans montant' }
    await flushPromises()
    expect(w.find('[data-testid="condition-line-0"]').exists()).toBe(true)
    expect(w.find('[data-testid="condition-amounts"]').exists()).toBe(false)
  })

  it('changer de type garde la condition et signale le champ qui n’y est plus', async () => {
    const { w, value, attrs } = await field(meta, "approver == 'x' and state == 'Fait'", on)
    expect(w.find('[data-testid="condition-unknown"]').exists()).toBe(false)
    attrs.value = { pickerTarget: 'Task' }
    await flushPromises()
    expect(value.value).toBe("approver == 'x' and state == 'Fait'")
    expect(line(w, 0).find('[data-testid="condition-unknown"]').exists()).toBe(true)
    expect(line(w, 1).find('[data-testid="condition-unknown"]').exists()).toBe(false)
  })

  it('sans type choisi : on le demande, et une condition déjà là se lit encore', async () => {
    const { w } = await field(meta, 'urgent', { pickerTarget: null })
    expect(w.find('[data-testid="condition-note"]').text()).toBe('Choisissez d’abord le type de document.')
    expect((w.find('[data-testid="condition-text"]').element as HTMLInputElement).value).toBe('urgent')
  })
})

describe('un texte où l’on insère', () => {
  const meta = f({ fieldname: 'message', label: 'Message', fieldtype: 'LongText', picker: 'template', picker_from: 'document_type' })

  it('propose les informations communes et les champs du type, et insère au curseur', async () => {
    const { w, value } = await field(meta, 'Bonjour , merci', { pickerTarget: 'Sales Order' })
    const groups = w.findComponent(Select).props('options') as { label: string; items: { value: string; label: string }[] }[]
    expect(groups[0]!.items.map((i) => i.label)).toEqual(['Numéro du document', 'Type de document', 'Qui a agi', 'Ce qui s’est passé', 'Lien vers le document'])
    expect(groups[1]!.label).toContain('Commande')
    expect(groups[1]!.items.map((i) => i.value)).toContain('doc.cost')
    expect(groups[1]!.items.map((i) => i.value)).not.toContain('doc.salary')
    const area = w.find('textarea').element as HTMLTextAreaElement
    area.focus()
    area.setSelectionRange(8, 8)
    area.blur()
    choose(w.findComponent(Select), 'actor')
    await flushPromises()
    expect(value.value).toBe('Bonjour {{ actor }}, merci')
    choose(w.findComponent(Select), 'doc.title') // sans y revenir : à la suite de ce qu'on vient d'insérer
    await flushPromises()
    expect(value.value).toBe('Bonjour {{ actor }}{{ doc.title }}, merci')
  })

  it('jamais visité, il s’ajoute à la fin', async () => {
    const { w, value } = await field({ ...meta, fieldtype: 'Text' }, 'Facture ', { pickerTarget: null })
    choose(w.findComponent(Select), 'name')
    await flushPromises()
    expect(value.value).toBe('Facture {{ name }}')
  })

  it('se relit avec les noms de tous les jours, et signale ce qui n’existe pas', async () => {
    const { w } = await field(meta, '{{ doc.approver }} a vu {{name}} et {{ doc.parti }}', { pickerTarget: 'Sales Order' })
    expect(w.find('[data-testid="template-preview"]').text()).toBe('Se lira : Responsable a vu Numéro du document et doc.parti')
    expect(note(w).exists()).toBe(true)
  })
})

describe('un canal, un rapport', () => {
  it('le canal vient des applications installées', async () => {
    const { w, value } = await field(text('channel'), null, {}, { notificationChoices: vi.fn(async () => ({ channels: [{ name: 'whatsapp', label: 'WhatsApp' }], email: { available: true, reason: null }, desk_url: true, can_message: true })) })
    expect(labels(w)).toEqual(['WhatsApp'])
    choose(w.findComponent(Select), 'whatsapp')
    expect(value.value).toBe('whatsapp')
  })

  it('aucun canal : la liste vide dit pourquoi', async () => {
    const { w } = await field(text('channel'), null, {}, { notificationChoices: vi.fn(async () => ({ channels: [], email: { available: false, reason: 'x' }, desk_url: false, can_message: false })) })
    expect(w.findComponent(Select).props('disabled')).toBe(true)
    expect(note(w).text()).toContain('Aucune application installée')
  })

  it('le rapport vient de la liste des rapports', async () => {
    const { w } = await field(text('report'), 'parti', {}, { pluginReports: vi.fn(async () => ({ items: [{ name: 'sales.ca', label: 'Chiffre d’affaires', doctype: 'Task', filters: [], page_size: 20 }] })) })
    expect(labels(w)).toEqual(['parti', 'Chiffre d’affaires'])
    expect(note(w).text()).toContain('inconnu')
  })
})

it('la saisie rapide donne elle aussi le type choisi au champ voisin', async () => {
  const quick: DocTypeMeta = { ...TASK, name: 'Quick', fields: [text('doctype', { fieldname: 'kind', required: true }), text('field', { fieldname: 'watched', required: true, picker_from: 'kind' })] }
  const { w } = mountWith(QuickEntryDialog, { visible: true, doctype: 'Quick' }, { doctypes: async () => TYPES, meta: async (d: string) => (d === 'Quick' ? quick : ORDER) })
  const selects = () => w.findAllComponents(Select) as VueWrapper[]
  await vi.waitFor(() => expect(selects()).toHaveLength(2))
  await flushPromises()
  expect(selects()[1]!.classes()).toContain('p-disabled')
  choose(selects()[0]!, 'Sales Order')
  await flushPromises()
  expect(selects()[1]!.classes()).not.toContain('p-disabled')
})

describe('règles pures', () => {
  it('le type choisi se lit dans le conteneur du champ', () => {
    const cond = text('condition', { picker_from: 'document_type' })
    expect(pickerTarget(cond, { document_type: 'Task' })).toBe('Task')
    expect(pickerTarget(cond, { document_type: '' })).toBeNull()
    expect(pickerTarget(text('doctype'), { document_type: 'Task' })).toBeNull()
  })

  it('types et champs proposés', () => {
    expect(pickableDoctypes(TYPES).map((d) => d.name)).toEqual(['Sales Order', 'Notification Rule', 'Task'])
    expect(pickableDoctypes(TYPES, 'Notification Rule').map((d) => d.name)).toEqual(['Sales Order', 'Settings', 'Task'])
    expect(pickableFields(ORDER, ['Date']).map((x) => x.fieldname)).toEqual(['start', 'stop'])
  })

  it('un modèle se découpe et reçoit une variable à la place de la sélection', () => {
    expect(templateParts('a {{ name }}{{doc.x}} b {{')).toEqual([{ text: 'a ' }, { variable: 'name' }, { variable: 'doc.x' }, { text: ' b {{' }])
    expect(insertVariable('ab', 'name', 1, 2)).toEqual({ text: 'a{{ name }}', caret: 11 })
  })
})
