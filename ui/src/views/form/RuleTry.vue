<script setup lang="ts">
import Button from 'primevue/button'
import Message from 'primevue/message'
import { computed, ref, shallowRef, watch } from 'vue'
import LinkField from '@/components/LinkField.vue'
import { describeError } from '@/composables/useNotify'
import { t } from '@/i18n'
import { ApiError } from '@/lib/api'
import { toPayload, type Values } from '@/lib/form'
import { useServices } from '@/lib/services'
import type { DocTypeMeta, RuleTryResult } from '@/lib/types'

/**
 * Essayer une règle de notification avec ce qui est À L'ÉCRAN : qui serait prévenu, de quoi, et sinon pourquoi rien ne partirait. C'est le
 * serveur qui répond (la même évaluation que pour un vrai changement) ; le Desk ne devine rien. L'envoi d'essai ne va qu'à soi.
 */
const props = defineProps<{
  meta: DocTypeMeta
  values: Values
  /** Par champ, ce qui n'est pas fini (une ligne de condition sans valeur) : `values` ne le dit pas, l'essai répondrait à côté. */
  unfinished?: Record<string, string>
}>()
const emit = defineEmits<{ unfinished: [] }>()
const { api } = useServices()

const target = computed(() => (typeof props.values.document_type === 'string' ? props.values.document_type : ''))
const documentName = ref<string | null>(null)
const busy = ref<'run' | 'send' | null>(null)
const result = shallowRef<RuleTryResult | null>(null)
/** Ce que l'envoi d'essai a donné (`null` : on n'a fait que regarder). */
const sent = ref<boolean | null>(null)
const problem = ref<{ title: string; lines: string[] } | null>(null)
const inputId = `try${Math.random().toString(36).slice(2, 8)}`

let ticket = 0
function clear(): void {
  ticket++ // une réponse encore en vol parlait de la règle d'avant
  busy.value = null
  result.value = null
  sent.value = null
  problem.value = null
}
watch(target, () => (documentName.value = null))
watch([() => props.values, documentName], clear)

/** Un refus en clair : chaque défaut sous le libellé du champ, comme sur la fiche. */
function refusal(e: unknown): { title: string; lines: string[] } {
  if (!(e instanceof ApiError) || !e.details.length) return { title: describeError(e), lines: [] }
  return { title: t.ruleTry.refused, lines: e.details.filter((d) => d.msg).map((d) => labelled(d.field, d.msg!)) }
}
function labelled(key: string | undefined, message: string): string {
  const label = props.meta.fields.find((f) => f.fieldname === key?.split('.')[0])?.label
  return label ? `${label} : ${message}` : message
}

async function ask(send: boolean): Promise<void> {
  if (busy.value || !target.value) return
  clear()
  const started = Object.entries(props.unfinished ?? {})
  if (started.length) {
    problem.value = { title: t.ruleTry.refused, lines: started.map(([field, message]) => labelled(field, message)) }
    return emit('unfinished')
  }
  const mine = ticket
  busy.value = send ? 'send' : 'run'
  try {
    const got = await api.tryNotificationRule({ data: toPayload(props.meta, props.values), ...(documentName.value ? { name: documentName.value } : {}), ...(send ? { send: true } : {}) })
    if (mine !== ticket) return
    result.value = got
    sent.value = send ? got.sent : null
  } catch (e) {
    if (mine === ticket) problem.value = refusal(e)
  } finally {
    if (mine === ticket) busy.value = null
  }
}

/** L'e-mail ne partirait pas : dit une seule fois, la raison du serveur le contient quand la règle n'a que ce moyen. */
const emailOff = computed(() => {
  const r = result.value
  if (!r?.email.asked || r.email.available || (r.email.reason && r.reason?.includes(r.email.reason))) return null
  return r.email.reason ? t.ruleTry.emailOff(r.email.reason) : t.ruleTry.emailOffPlain
})
const ways = computed(() => {
  const r = result.value
  if (!r) return ''
  return [r.bell && t.ruleTry.bell, r.email.asked && r.email.available && t.ruleTry.email, r.channel].filter(Boolean).join(', ')
})
</script>

<template>
  <section class="desk-card form-section rule-try" aria-labelledby="rule-try-title" data-testid="rule-try">
    <header id="rule-try-title">{{ t.ruleTry.title }}</header>
    <p class="desk-muted">{{ target ? t.ruleTry.hint : t.ruleTry.typeFirst }}</p>
    <div class="rule-try-ask">
      <div v-if="target" class="form-field">
        <label :for="inputId">{{ t.ruleTry.document }}</label>
        <LinkField v-model="documentName" :target="target" :input-id="inputId" pick-only />
        <span class="hint">{{ t.ruleTry.documentHint }}</span>
      </div>
      <Button type="button" :label="t.ruleTry.run" icon="pi pi-play" outlined size="small" :loading="busy === 'run'" :disabled="!target || !!busy" data-testid="rule-try-run" @click="ask(false)" />
      <Button type="button" :label="t.ruleTry.send" icon="pi pi-send" severity="secondary" outlined size="small" :loading="busy === 'send'" :disabled="!target || !!busy" data-testid="rule-try-send" @click="ask(true)" />
    </div>

    <div role="status">
      <Message v-if="problem" severity="error" :closable="false" data-testid="rule-try-problem">
        {{ problem.title }}
        <ul v-if="problem.lines.length"><li v-for="line in problem.lines" :key="line">{{ line }}</li></ul>
      </Message>
      <div v-else-if="result" class="rule-try-result" data-testid="rule-try-result">
        <Message v-if="sent !== null" :severity="sent ? 'success' : 'warn'" :closable="false" data-testid="rule-try-sent">{{ sent ? t.ruleTry.sent : t.ruleTry.notSent }}</Message>
        <Message v-if="result.reason" severity="warn" :closable="false" data-testid="rule-try-reason">{{ result.reason }}</Message>
        <p v-else class="rule-try-verdict"><strong>{{ result.recipients.length ? t.ruleTry.would(result.recipients.length) : t.ruleTry.nobody }}</strong></p>
        <Message v-if="emailOff" severity="warn" :closable="false" data-testid="rule-try-email">{{ emailOff }}</Message>
        <dl class="rule-try-facts">
          <template v-if="result.document">
            <dt>{{ t.ruleTry.on }}</dt>
            <dd><LinkField :model-value="result.document.name" :target="result.document.doctype" readonly /></dd>
          </template>
          <template v-if="values.condition && result.matches !== null">
            <dt>{{ t.ruleTry.matches }}</dt>
            <dd>{{ result.matches ? t.ruleTry.matchesYes : t.ruleTry.matchesNo }}</dd>
          </template>
          <template v-if="result.recipients.length">
            <dt>{{ t.ruleTry.who }}</dt>
            <dd data-testid="rule-try-who">{{ result.recipients.map((p) => p.name || p.email || p.id).join(', ') }}</dd>
          </template>
          <template v-if="ways">
            <dt>{{ t.ruleTry.ways }}</dt>
            <dd>{{ ways }}</dd>
          </template>
          <template v-if="result.subject">
            <dt>{{ t.ruleTry.subject }}</dt>
            <dd data-testid="rule-try-subject">{{ result.subject }}</dd>
          </template>
          <template v-if="result.message">
            <dt>{{ t.ruleTry.message }}</dt>
            <dd>{{ result.message }}</dd>
          </template>
        </dl>
      </div>
    </div>
  </section>
</template>
