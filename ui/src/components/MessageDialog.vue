<script setup lang="ts">
import AutoComplete from 'primevue/autocomplete'
import Button from 'primevue/button'
import Dialog from 'primevue/dialog'
import InputText from 'primevue/inputtext'
import Message from 'primevue/message'
import Textarea from 'primevue/textarea'
import { computed, ref } from 'vue'
import { describeError, useNotify } from '@/composables/useNotify'
import { t } from '@/i18n'
import { useServices } from '@/lib/services'
import type { Person } from '@/lib/types'

/**
 * Écrire à quelqu'un : un ou plusieurs membres, un titre facultatif, un message ; leur cloche sonne.
 *
 * Depuis une fiche (`doctype` + `name`), le document est cité et le message y mène : il suffit de le lire. Depuis la cloche, sans document,
 * il faut le droit d'écrire une règle de notification (le serveur le dit par `notificationChoices().can_message`, et le rejuge à l'envoi).
 * L'expéditeur est écrit par le serveur. Un refus garde la saisie, et la fenêtre fermée par mégarde aussi : seul un envoi réussi la vide.
 */
const props = defineProps<{ visible: boolean; doctype?: string; name?: string; /** Le document, tel qu'on le lit à l'écran. */ about?: string }>()
const emit = defineEmits<{ 'update:visible': [value: boolean] }>()
const { api } = useServices()
const notify = useNotify()

/** Les limites du serveur (`POST /notify`) : la saisie s'y arrête, au lieu d'être refusée ensuite. */
const MAX_PEOPLE = 50
const MAX_TITLE = 200
const MAX_MESSAGE = 2000
const PEOPLE_ID = 'message-people'
const EMAIL = /^[^\s@]+@[^\s@]+$/

const people = ref<Person[]>([])
const title = ref('')
const message = ref('')
const suggestions = ref<Person[]>([])
const sending = ref(false)
const problem = ref<string | null>(null)
let asked = 0

const target = computed(() => (props.doctype && props.name ? { doctype: props.doctype, name: props.name } : null))

async function search(e: { query: string }): Promise<void> {
  const mine = ++asked
  const q = e.query.trim()
  let found: Person[] = []
  try {
    found = target.value ? (await api.mentionable(target.value.doctype, target.value.name, q)).items : await api.people('Notification Rule', q)
  } catch {
    found = [] // l'adresse tapée en entier reste proposée ci-dessous
  }
  if (mine !== asked) return
  // Une adresse entière que l'annuaire n'a pas proposée : le serveur dira si c'est un membre.
  if (EMAIL.test(q) && !found.some((p) => p.email?.toLowerCase() === q.toLowerCase())) found = [...found, { id: q, email: q, name: q }]
  const taken = new Set(people.value.map((p) => p.id))
  suggestions.value = found.filter((p) => !taken.has(p.id))
}

/** Ce qui est tapé et pas choisi dans la liste. L'envoyer sans le dire laisserait croire que cette personne a été prévenue. */
function takeTyped(): string | null {
  const field = document.getElementById(PEOPLE_ID) as HTMLInputElement | null
  const typed = field?.value.trim() ?? ''
  if (!typed) return null
  if (!EMAIL.test(typed)) return t.messages.unpicked(typed)
  if (!people.value.some((p) => p.id === typed)) people.value = [...people.value, { id: typed, email: typed, name: typed }]
  if (field) field.value = ''
  return null
}

async function send(): Promise<void> {
  if (sending.value) return
  problem.value = takeTyped()
  if (problem.value) return
  const users = [...new Set(people.value.map((p) => p.id))]
  const text = message.value.trim()
  problem.value = !users.length ? t.messages.noOne : users.length > MAX_PEOPLE ? t.messages.tooMany(MAX_PEOPLE) : !text ? t.messages.noText : null
  if (problem.value) return
  sending.value = true
  try {
    const { sent } = await api.notify({ users, message: text, ...(title.value.trim() ? { title: title.value.trim() } : {}), ...(target.value ?? {}) })
    emit('update:visible', false)
    people.value = []
    title.value = ''
    message.value = ''
    // Moins de monde que demandé : le dire, au lieu de laisser croire que tous ont été prévenus.
    if (sent < users.length) notify.warn(t.messages.sentPartly(sent, users.length))
    else notify.success(t.messages.sent(sent))
  } catch (e) {
    problem.value = describeError(e)
  } finally {
    sending.value = false
  }
}
</script>

<template>
  <Dialog
    :visible="visible"
    modal
    :header="target ? t.messages.notifyTitle : t.messages.writeTitle"
    :style="{ width: '480px', maxWidth: '95vw' }"
    data-testid="message-dialog"
    @update:visible="emit('update:visible', $event)"
  >
    <form class="message-form" @submit.prevent>
      <p v-if="target" class="desk-muted message-about" data-testid="message-about">{{ t.messages.about(about || target.name) }}</p>
      <div class="message-field">
        <!-- `autofocus` : la fenêtre s'ouvre sur ce champ, pas sur sa croix. -->
        <label for="message-people">{{ t.messages.to }}</label>
        <AutoComplete
          v-model="people"
          :suggestions="suggestions"
          multiple
          option-label="name"
          data-key="id"
          auto-option-focus
          fluid
          :min-length="1"
          :delay="200"
          :placeholder="people.length ? undefined : t.messages.toHint"
          :empty-search-message="t.messages.nobodyFound"
          :input-id="PEOPLE_ID"
          data-testid="message-people"
          :pt="{ input: { autofocus: '' } }"
          @complete="search"
        />
      </div>
      <div class="message-field">
        <label for="message-title">{{ t.messages.subject }}</label>
        <InputText id="message-title" v-model="title" :maxlength="MAX_TITLE" data-testid="message-title" />
      </div>
      <div class="message-field">
        <label for="message-text">{{ t.messages.text }}</label>
        <Textarea id="message-text" v-model="message" rows="5" auto-resize :maxlength="MAX_MESSAGE" data-testid="message-text" />
      </div>
      <div role="alert">
        <Message v-if="problem" severity="error" class="banner-error" data-testid="message-problem">{{ problem }}</Message>
      </div>
    </form>
    <template #footer>
      <Button :label="t.cancel" severity="secondary" text @click="emit('update:visible', false)" />
      <Button :label="t.messages.send" icon="pi pi-send" :loading="sending" data-testid="message-send" @click="send" />
    </template>
  </Dialog>
</template>

<style scoped>
.message-form {
  display: grid;
  gap: 0.875rem;
}

.message-about {
  margin: 0;
  overflow-wrap: anywhere;
}

.message-field {
  display: grid;
  gap: 0.3rem;
  min-width: 0;
}

.message-field > label {
  color: var(--p-text-muted-color);
  font-size: 0.85rem;
}

/* Retirer une personne : la croix se dessine à 14 px mais se touche sur 24, sans grandir la pastille. */
.message-field :deep(.p-chip-remove-icon) {
  box-sizing: content-box;
  margin: -5px;
  padding: 5px;
}
</style>
