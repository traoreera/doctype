<script setup lang="ts">
import { computed, shallowRef, watch } from 'vue'
import { t } from '@/i18n'
import { useServices } from '@/lib/services'
import type { NotificationChoices } from '@/lib/types'

/** Sous « Par où » d'une règle de notification : l'e-mail choisi ne partirait pas d'ici, et pourquoi. Un avertissement, jamais un refus. */
const props = defineProps<{ channel: unknown }>()
const { api } = useServices()

const byMail = computed(() => props.channel === 'E-mail' || props.channel === 'Cloche et e-mail')
const email = shallowRef<NotificationChoices['email'] | null>(null)
watch(
  byMail,
  async (asked) => {
    if (!asked || email.value) return
    try {
      email.value = (await api.notificationChoices()).email
    } catch {
      // pas de réponse : on n'annonce rien, l'essai de la règle le dira
    }
  },
  { immediate: true },
)
</script>

<template>
  <small v-if="byMail && email && !email.available" class="picker-note warn rule-email-note" role="status" data-testid="rule-email-off">{{ email.reason ? t.ruleTry.emailOff(email.reason) : t.ruleTry.emailOffPlain }}</small>
</template>
