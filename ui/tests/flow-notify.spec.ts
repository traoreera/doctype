import { afterEach, describe, expect, it } from 'vitest'
import StepPanel from '@/components/flow/StepPanel.vue'
import { actionOf, withAction } from '@/lib/flowactions'
import { flowProblems, readFlow, stepSummary } from '@/lib/flowgraph'
import Select from 'primevue/select'
import { mountWith, unmountAll } from './views-fixtures'

afterEach(() => {
  unmountAll()
  document.body.innerHTML = ''
})

describe('le geste « Prévenir quelqu’un » d’une automatisation', () => {
  const raw = (payload: Record<string, unknown>) => ({ id: 'dire', type: 'action', plugin: 'xcore-doctype', action: 'doc.notify', payload })
  const flow = (payload: Record<string, unknown>) => readFlow({ name: 'f', trigger: { type: 'manual' }, steps: [raw(payload)] })
  const CITED = { doctype: '{{ trigger.doctype }}', name: '{{ trigger.name }}' }

  it('part en liste, cite le document déclencheur, et reprend ce qui était déjà réglé', () => {
    const empty = { id: 'x', type: 'action', plugin: 'xcore-doctype', action: 'doc.save', payload: { doctype: '', data: {} } }
    expect(withAction(empty, 'notify')).toMatchObject({ action: 'doc.notify', payload: { users: [''], message: '', ...CITED } })
    const assign = { ...empty, action: 'doc.assign', payload: { doctype: 'Task', name: 'T-1', assignee: 'bob', description: 'Relire' } }
    const notify = withAction(assign, 'notify')
    expect(notify.payload).toEqual({ users: ['bob'], message: 'Relire', doctype: 'Task', name: 'T-1' })
    expect(actionOf(notify)).toBe('notify') // relu, c'est le même geste
    expect((withAction(notify, 'assign').payload as Record<string, unknown>).assignee).toBe('bob')
  })

  it('exige un destinataire et un message ; le document reste facultatif', () => {
    const missing = (p: Record<string, unknown>) => flowProblems(flow(p)).join(' ')
    expect(missing({ users: [''], message: '' })).toMatch(/qui prévenir.*le message/)
    expect(missing({ users: ['bob', ''], message: 'x' })).toMatch(/qui prévenir/)
    expect(missing({ users: ['bob'], message: 'x', doctype: '', name: 'T-1' })).toMatch(/type de document/)
    expect(flowProblems(flow({ users: ['{{ trigger.user }}'], message: 'x' }))).toEqual([])
    expect(flowProblems(flow({ users: '{{ steps.a.result.gens }}', message: 'x', ...CITED }))).toEqual([])
    expect(stepSummary(flow({ users: ['bob'], message: 'x' }).steps[0]!)).toBe('Prévenir quelqu’un')
  })

  function panel(payload: Record<string, unknown>) {
    const { w } = mountWith(StepPanel, { step: flow(payload).steps[0], others: [], sources: [], stepFields: {}, doctypes: [], target: null })
    const last = () => (w.emitted('patch')!.at(-1)![0] as { payload: Record<string, unknown> }).payload
    return { w, last }
  }

  it('relire un flux retrouve ses destinataires, et chaque réglage écrit la charge attendue', async () => {
    const { w, last } = panel({ users: ['bob@acme.test', '{{ trigger.user }}'], message: 'Relisez', ...CITED })
    expect((w.find('input[data-testid="fl-recipient-0"]').element as HTMLInputElement).value).toBe('bob@acme.test')
    expect(w.find('[data-testid="fl-recipient-1"]').text()).toContain('Qui a agi')
    expect((w.find('input[data-testid="fl-message"]').element as HTMLInputElement).value).toBe('Relisez')
    await w.find('input[data-testid="fl-recipient-0"]').setValue('caro@acme.test')
    expect(last().users).toEqual(['caro@acme.test', '{{ trigger.user }}'])
    await w.find('[data-testid="fl-recipient-remove-0"]').trigger('click')
    expect(last().users).toEqual(['{{ trigger.user }}'])
    await w.find('[data-testid="fl-recipient-add"]').trigger('click')
    expect(last().users).toEqual(['bob@acme.test', '{{ trigger.user }}', ''])
    await w.find('[data-testid="fl-cite"] input').setValue(false)
    expect(last()).toEqual({ users: ['bob@acme.test', '{{ trigger.user }}'], message: 'Relisez' })
  })

  it('revalider le geste déjà choisi ne rattache pas le document qu’on a retiré', () => {
    const { w, last } = panel({ users: ['bob'], message: 'x' })
    const gestures = w.findAllComponents(Select).find((s) => s.props('modelValue') === 'notify')!
    gestures.vm.$emit('update:modelValue', 'notify')
    expect(w.emitted('patch')).toBeUndefined()
    gestures.vm.$emit('update:modelValue', 'assign')
    expect(last().assignee).toBe('bob')
  })

  it('sans document cité, aucun document n’est demandé ; le cocher cite celui du déclencheur', async () => {
    const { w, last } = panel({ users: ['bob'], message: 'x' })
    expect(w.find('[data-testid="fl-target-source"]').exists()).toBe(false)
    await w.find('[data-testid="fl-cite"] input').setValue(true)
    expect(last()).toEqual({ users: ['bob'], message: 'x', ...CITED })
  })
})
