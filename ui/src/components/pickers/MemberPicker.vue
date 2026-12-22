<script setup lang="ts">
import AutoComplete from 'primevue/autocomplete'
import { computed, ref } from 'vue'
import type { PickerProps } from './props'
import { t } from '@/i18n'
import { useServices } from '@/lib/services'
import type { Person } from '@/lib/types'
import { useSession } from '@/stores/session'
import { useUsers } from '@/stores/users'

/**
 * Un membre de l'organisation, trouvé en tapant le début de son adresse. On garde son e-mail (l'identifiant à défaut) ; ce qu'on tape sans
 * choisir est gardé tel quel, le serveur dira s'il ne connaît personne de ce nom. « Moi » en un clic. Sert aussi dans une ligne de table.
 */
const props = defineProps<PickerProps>()
const emit = defineEmits<{ 'update:modelValue': [value: string | null] }>()

const { api } = useServices()
const session = useSession()
const users = useUsers()

const suggestions = ref<Person[]>([])
const addressOf = (p: Person): string => p.email || p.id
const value = computed(() => (typeof props.modelValue === 'string' ? props.modelValue : ''))

const myId = computed(() => (typeof session.claims?.sub === 'string' ? session.claims.sub : null))
/** Mon adresse : le jeton la porte ; sinon l'annuaire la connaît peut-être. */
const mine = computed(() => {
  const claims = session.claims
  const email = claims?.email ?? claims?.user?.email
  if (email) return email
  if (myId.value) users.want([myId.value])
  return (myId.value && users.people[myId.value]?.email) || myId.value
})

/** Un identifiant gardé à la place d'une adresse ne dit rien : on écrit de qui il s'agit. */
const who = computed(() => {
  if (!value.value || value.value.includes('@')) return null
  users.want([value.value])
  const name = users.people[value.value]?.name
  return name && name !== value.value ? name : null
})

let ticket = 0
async function complete(e: { query: string }): Promise<void> {
  const mine = ++ticket
  let found: Person[] = []
  try {
    if (props.doctype) found = await api.people(props.doctype, e.query.trim())
  } catch {
    // pas d'annuaire, pas de droit : l'adresse se tape
  }
  if (mine === ticket) suggestions.value = found // une réponse tardive ne parle plus de ce qui est tapé
}
/** Le composant rend le texte tapé, ou la personne choisie. */
function pick(v: unknown): void {
  emit('update:modelValue', (typeof v === 'string' ? v.trim() : v ? addressOf(v as Person) : '') || null)
}
</script>

<template>
  <div class="picker picker-member">
    <div class="picker-line">
      <AutoComplete
        :model-value="value"
        :suggestions="suggestions"
        :option-label="(p: Person | string) => (typeof p === 'string' ? p : addressOf(p))"
        :input-id="inputId"
        :invalid="invalid"
        :placeholder="t.pickers.member.placeholder"
        complete-on-focus
        :delay="200"
        :min-length="0"
        fluid
        @update:model-value="pick"
        @complete="complete"
      >
        <template #option="{ option }">
          <span>{{ option.name }}</span>
          <small v-if="option.email && option.email !== option.name" class="desk-muted picker-hint">{{ option.email }}</small>
        </template>
        <template #empty><span class="desk-muted picker-empty">{{ t.pickers.member.none }}</span></template>
      </AutoComplete>
      <button v-if="mine && value !== mine" type="button" class="link-button picker-me" :title="mine" data-testid="member-me" @click="emit('update:modelValue', mine)">{{ t.pickers.member.me }}</button>
    </div>
    <small v-if="who" class="picker-note" data-testid="picker-note">{{ who }}</small>
  </div>
</template>
