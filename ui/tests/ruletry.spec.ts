import { afterEach, describe, expect, it } from 'vitest'
import type { VueWrapper } from '@vue/test-utils'
import Select from 'primevue/select'
import LinkField from '@/components/LinkField.vue'
import { ApiClient, ApiError } from '@/lib/api'
import type { HttpRequest, Transport } from '@/lib/transport'
import type { DocTypeMeta, FieldMeta, RuleTryResult } from '@/lib/types'
import RuleTry from '@/views/form/RuleTry.vue'
import FormView from '@/views/FormView.vue'
import { doc, flushPromises, mountWith, page, TASK, unmountAll, vi } from './views-fixtures'

const f = (o: Partial<FieldMeta> & Pick<FieldMeta, 'fieldname' | 'fieldtype'>): FieldMeta => ({ required: false, hidden: false, in_list_view: false, ...o })
const RULE: DocTypeMeta = {
  ...TASK,
  name: 'Notification Rule',
  label: 'Règle de notification',
  title_field: 'rule_name',
  fields: [
    f({ fieldname: 'rule_name', label: 'Nom de la règle', fieldtype: 'Text' }),
    f({ fieldname: 'document_type', label: 'Type de document', fieldtype: 'Text', picker: 'doctype', required: true }),
    f({ fieldname: 'condition', label: 'Condition', fieldtype: 'Text', picker: 'condition', picker_from: 'document_type' }),
    f({ fieldname: 'notify_owner', label: 'Prévenir l’auteur', fieldtype: 'Boolean' }),
    f({ fieldname: 'channel', label: 'Par où', fieldtype: 'Select', options: ['Cloche', 'E-mail', 'Cloche et e-mail'] }),
  ],
  layout: [{ section: null, collapsible: false, collapsed: false, columns: [['rule_name', 'document_type', 'condition', 'notify_owner', 'channel']] }],
}
const answer = (o: Partial<RuleTryResult> = {}): RuleTryResult => ({
  document: { doctype: 'Task', name: 'T-1' }, matches: true, reason: null, recipients: [{ id: 'u-b', name: 'bob@acme.test', email: 'bob@acme.test' }],
  subject: 'Tâche T-1 créée', message: '', link: '#/app/Task/T-1', bell: true, email: { asked: false, available: true, reason: null }, channel: null, sent: false, ...o,
})
const VALUES = { document_type: 'Task', condition: null, notify_owner: true, rule_name: null }

function panel(tryNotificationRule: (...a: never[]) => Promise<RuleTryResult>, values: Record<string, unknown> = VALUES) {
  return mountWith(RuleTry, { meta: RULE, values }, { tryNotificationRule, list: async () => ({ items: [], total: 0, limit: 1, offset: 0 }) }).w
}
const at = (w: VueWrapper, id: string) => w.find(`[data-testid="${id}"]`)
async function click(w: VueWrapper, id: string) {
  await at(w, id).trigger('click')
  await flushPromises()
}

afterEach(() => {
  unmountAll()
  document.body.innerHTML = ''
})

describe('Essayer la règle', () => {
  it('envoie ce qui est à l’écran, et montre qui serait prévenu et de quoi', async () => {
    const api = vi.fn(async () => answer())
    const w = panel(api)
    await click(w, 'rule-try-run')
    expect(api).toHaveBeenCalledWith({ data: { document_type: 'Task', notify_owner: true } })
    expect(w.text()).toContain('1 personne serait prévenue.')
    expect(at(w, 'rule-try-who').text()).toBe('bob@acme.test')
    expect(at(w, 'rule-try-subject').text()).toBe('Tâche T-1 créée')
    expect(at(w, 'rule-try-sent').exists()).toBe(false)
  })

  it('sur un document choisi', async () => {
    const api = vi.fn(async () => answer())
    const w = panel(api)
    w.findComponent(LinkField).vm.$emit('update:modelValue', 'T-9')
    await flushPromises()
    await click(w, 'rule-try-run')
    expect(api).toHaveBeenCalledWith(expect.objectContaining({ name: 'T-9' }))
    expect(w.find('[data-testid="link-create"]').exists()).toBe(false) // on choisit, on ne crée pas
  })

  it('dit pourquoi rien ne partirait, et l’état de l’e-mail', async () => {
    const w = panel(async () => answer({ matches: false, reason: 'La condition est fausse sur ce document', recipients: [], email: { asked: true, available: false, reason: 'aucun serveur d’envoi' } }), { ...VALUES, condition: 'x' })
    await click(w, 'rule-try-run')
    expect(at(w, 'rule-try-reason').text()).toBe('La condition est fausse sur ce document')
    expect(at(w, 'rule-try-email').text()).toContain('aucun serveur d’envoi')
    expect(w.text()).toContain('pas remplie par ce document')
  })

  it('« M’envoyer un essai » n’annonce un envoi que si le serveur le confirme', async () => {
    const api = vi.fn(async () => answer({ sent: true }))
    const w = panel(api)
    await click(w, 'rule-try-send')
    expect(api).toHaveBeenCalledWith(expect.objectContaining({ send: true }))
    expect(at(w, 'rule-try-sent').text()).toContain('regardez votre cloche')
    api.mockResolvedValue(answer({ sent: false }))
    await click(w, 'rule-try-send')
    expect(at(w, 'rule-try-sent').text()).toContain('n’est pas parti')
  })

  it('la raison du serveur dit déjà que l’e-mail ne part pas : elle ne se lit pas deux fois', async () => {
    const w = panel(async () => answer({ reason: 'Aucun serveur d’envoi n’est réglé.', email: { asked: true, available: false, reason: 'Aucun serveur d’envoi n’est réglé' } }))
    await click(w, 'rule-try-run')
    expect(at(w, 'rule-try-reason').exists()).toBe(true)
    expect(at(w, 'rule-try-email').exists()).toBe(false)
  })

  it('un refus se lit sous le libellé des champs', async () => {
    const w = panel(async () => Promise.reject(new ApiError(422, 'invalid_rule', 'incohérente', [{ field: 'condition', msg: 'champ(s) inconnu(s) : statut' }, { field: 'recipients', msg: 'Personne n’est prévenu' }])))
    await click(w, 'rule-try-run')
    expect(at(w, 'rule-try-problem').findAll('li').map((l) => l.text())).toEqual(['Condition : champ(s) inconnu(s) : statut', 'Personne n’est prévenu'])
  })

  it('changer la règle efface le résultat d’avant, même arrivé trop tard', async () => {
    let answerNow!: (r: RuleTryResult) => void
    const w = panel(() => new Promise((r) => (answerNow = r)))
    await click(w, 'rule-try-run')
    await w.setProps({ values: { ...VALUES, notify_owner: false } })
    answerNow(answer())
    await flushPromises()
    expect(at(w, 'rule-try-result').exists()).toBe(false)
    expect(at(w, 'rule-try-run').attributes('disabled')).toBeUndefined()
  })

  it('sans type, on le demande', () => {
    const w = panel(async () => answer(), { ...VALUES, document_type: null })
    expect(w.text()).toContain('Choisissez d’abord le type')
    expect(at(w, 'rule-try-run').attributes('disabled')).toBeDefined()
  })
})

describe('la fiche d’une règle', () => {
  const api = { meta: async (d: string) => (d === 'Notification Rule' ? RULE : TASK), doctypes: async () => [{ name: 'Task', label: 'Tâche', module: 'shop' }] }

  it('porte le panneau dès la création, et ses aides reçoivent le type choisi', async () => {
    const { w } = mountWith(FormView, { doctype: 'Notification Rule', name: null }, api)
    await vi.waitFor(() => expect(at(w, 'rule-try').exists()).toBe(true))
    await vi.waitFor(() => expect(at(w, 'condition-note').text()).toContain('Choisissez d’abord'))
    w.find('[data-field="document_type"]').findComponent({ name: 'Select' }).vm.$emit('update:modelValue', 'Task')
    await flushPromises()
    expect(at(w, 'condition-add').exists()).toBe(true)
    expect(at(w, 'rule-try-run').attributes('disabled')).toBeUndefined()
  })

  describe('une condition commencée sans valeur', () => {
    const rule = (name: string, condition: string | null) => ({ ...doc(name, {}), doctype: 'Notification Rule', data: { document_type: 'Task', condition, notify_owner: true, rule_name: name } })
    const part = (w: VueWrapper, name: string) => (w.find('[data-testid="condition-line-0"]').findAllComponents(Select) as VueWrapper[]).find((s) => s.attributes('data-part') === name)!
    const value = (w: VueWrapper) => w.find('[data-testid="condition-line-0"] .condition-value').findComponent(Select)
    const emit = async (c: { vm: { $emit: (e: string, v: unknown) => void } }, v: unknown) => {
      c.vm.$emit('update:modelValue', v)
      await flushPromises()
    }
    async function form(name: string | null, stored: Record<string, string | null> = {}) {
      const calls = {
        create: vi.fn(async (_d: string, data: Record<string, unknown>) => ({ ...rule('R-9', null), data })),
        update: vi.fn(async (_d: string, n: string, _v: number, data: Record<string, unknown>) => ({ ...rule(n, null), version: 2, data })),
        tryNotificationRule: vi.fn(async () => answer()),
      }
      const { w } = mountWith(FormView, { doctype: 'Notification Rule', name }, {
        ...api, ...calls, get: async (_d: string, n: string) => rule(n, stored[n] ?? null), list: async () => page([]), search: async () => [],
        history: async () => ({ items: [], total: 0, limit: 20, offset: 0 }), users: async () => ({}),
      })
      await vi.waitFor(() => expect(w.find('.condition').exists()).toBe(true))
      await flushPromises()
      if (!name) await emit(w.find('[data-field="document_type"]').findComponent(Select), 'Task')
      return { w, ...calls }
    }

    it('ne s’enregistre pas, et le dit sous le champ ; la valeur donnée, elle part', async () => {
      const { w, create } = await form(null)
      await click(w, 'condition-add')
      await emit(part(w, 'field'), 'prio')
      await click(w, 'save')
      expect(create).not.toHaveBeenCalled()
      expect(at(w, 'error-condition').text()).toContain('n’a pas de valeur')
      await emit(value(w), 'Haute')
      expect(at(w, 'error-condition').exists()).toBe(false)
      await click(w, 'save')
      expect(create.mock.calls[0]![1]).toMatchObject({ condition: "prio == 'Haute'" })
    })

    it('ne s’essaie pas non plus', async () => {
      const { w, tryNotificationRule } = await form(null)
      await click(w, 'condition-add')
      await emit(part(w, 'field'), 'prio')
      await click(w, 'rule-try-run')
      expect(tryNotificationRule).not.toHaveBeenCalled()
      expect(at(w, 'rule-try-problem').text()).toContain('Condition : Une ligne n’a pas de valeur')
      expect(at(w, 'error-condition').exists()).toBe(true)
    })

    it('changer le champ d’une condition enregistrée ne l’efface pas en silence', async () => {
      const { w, update } = await form('R-1', { 'R-1': "prio == 'Haute'" })
      await emit(part(w, 'field'), 'state')
      await click(w, 'save')
      expect(update).not.toHaveBeenCalled()
      expect(at(w, 'error-condition').exists()).toBe(true)
    })

    it('une ligne sans champ ne bloque rien ; retirer la ligne commencée non plus', async () => {
      const { w, create } = await form(null)
      await click(w, 'condition-add')
      await emit(part(w, 'field'), 'prio')
      await click(w, 'save')
      await w.find('.condition-remove').trigger('click')
      expect(at(w, 'error-condition').exists()).toBe(false)
      await click(w, 'condition-add')
      await click(w, 'save')
      expect(create).toHaveBeenCalledTimes(1)
    })

    it.each(["prio = 'Haute", 'prio == 5', "state == 'Fait' and prio == 'Haute' or hours > 2"])('écrite à la main, elle n’est jamais bloquée ici : %s', async (condition) => {
      const { w, update, tryNotificationRule } = await form('R-1', { 'R-1': condition })
      expect((at(w, 'condition-text').element as HTMLInputElement).value).toBe(condition)
      await w.find('[data-field="rule_name"] input').setValue('Autre nom')
      await click(w, 'rule-try-run')
      await click(w, 'save')
      expect(tryNotificationRule).toHaveBeenCalledTimes(1)
      expect(update.mock.calls[0]![3]).toMatchObject({ condition })
    })

    it('passer à l’écriture à la main lève le blocage : le texte montré est celui qui part', async () => {
      const { w, create } = await form(null)
      await click(w, 'condition-add')
      await emit(part(w, 'field'), 'prio')
      await click(w, 'save')
      await click(w, 'condition-by-hand')
      expect(at(w, 'error-condition').exists()).toBe(false)
      await at(w, 'condition-text').setValue("prio == 'Haute'")
      await click(w, 'save')
      expect(create.mock.calls[0]![1]).toMatchObject({ condition: "prio == 'Haute'" })
    })

    it('sur une règle enregistrée, la fiche se dit modifiée ; la ligne ne passe pas à la règle suivante', async () => {
      const { w } = await form('R-1')
      expect(at(w, 'save').attributes('disabled')).toBeDefined()
      await click(w, 'condition-add')
      await emit(part(w, 'field'), 'prio')
      expect(at(w, 'save').attributes('disabled')).toBeUndefined()
      await w.setProps({ name: 'R-2' })
      await vi.waitFor(() => expect(at(w, 'form-title').text()).toBe('R-2'))
      await flushPromises()
      expect(at(w, 'condition-line-0').exists()).toBe(false)
      expect(at(w, 'save').attributes('disabled')).toBeDefined()
    })
  })

  it('l’e-mail choisi ne partirait pas d’ici : c’est dit sous le champ, sans attendre l’essai', async () => {
    const notificationChoices = vi.fn(async () => ({ channels: [], email: { available: false, reason: 'aucun serveur d’envoi' }, desk_url: true, can_message: true }))
    const { w } = mountWith(FormView, { doctype: 'Notification Rule', name: null }, { ...api, notificationChoices })
    await vi.waitFor(() => expect(w.find('[data-field="channel"]').exists()).toBe(true))
    expect(at(w, 'rule-email-off').exists()).toBe(false)
    expect(notificationChoices).not.toHaveBeenCalled()
    const channel = w.find('[data-field="channel"]').findComponent(Select)
    channel.vm.$emit('update:modelValue', 'Cloche et e-mail')
    await flushPromises()
    expect(at(w, 'rule-email-off').text()).toContain('aucun serveur d’envoi')
    channel.vm.$emit('update:modelValue', 'Cloche')
    await flushPromises()
    expect(at(w, 'rule-email-off').exists()).toBe(false)
  })

  it('aucune autre fiche ne l’a', async () => {
    const { w } = mountWith(FormView, { doctype: 'Task', name: null }, api)
    await flushPromises()
    await flushPromises()
    expect(at(w, 'form-title').exists()).toBe(true)
    expect(at(w, 'rule-try').exists()).toBe(false)
  })
})

it('ApiClient : les routes du contrat', async () => {
  const requests: HttpRequest[] = []
  const transport: Transport = { request: async (req) => (requests.push(req), { status: 200, json: {} }) }
  const client = new ApiClient(transport, () => ({ baseUrl: '/api', token: 't', tenant: 'acme' }))
  await client.notificationChoices()
  await client.tryNotificationRule({ data: { document_type: 'Task' }, name: 'T-1', send: true })
  expect(requests.map((r) => [r.method, r.url, r.body])).toEqual([
    ['GET', '/api/notification-choices', undefined],
    ['POST', '/api/notification-rules/try', { data: { document_type: 'Task' }, name: 'T-1', send: true }],
  ])
})
