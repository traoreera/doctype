<script setup lang="ts">
import InputText from 'primevue/inputtext'
import Select from 'primevue/select'
import { computed, ref, watch } from 'vue'
import { t } from '@/i18n'

/** Un délai comme on le dit : « 2 jours », pas 172 800 secondes. xflow, lui, garde des secondes (`delay_seconds`). */
const props = defineProps<{ seconds: number | null; disabled?: boolean }>()
const emit = defineEmits<{ update: [seconds: number | undefined] }>()

const SIZES = { minutes: 60, hours: 3600, days: 86_400 } as const
type Unit = keyof typeof SIZES | 'seconds'
const size = (u: Unit): number => (u === 'seconds' ? 1 : SIZES[u])

/** La plus grande unité qui tombe juste : 172 800 s se relit « 2 jours », 90 s reste en secondes. */
function best(seconds: number | null): Unit {
  if (!seconds) return 'days'
  return (['days', 'hours', 'minutes'] as const).find((u) => seconds % SIZES[u] === 0) ?? 'seconds'
}
const unit = ref<Unit>(best(props.seconds))
const count = computed(() => (props.seconds === null ? '' : String(props.seconds / size(unit.value))))
// Une autre étape sélectionnée, une annulation : on relit. Pas pendant la frappe : « 24 heures » ne doit pas sauter à « 1 jour » sous les doigts.
let mine: number | null | undefined
watch(() => props.seconds, (seconds) => { if (seconds !== mine) unit.value = best(seconds) })

const options = computed(() => (['minutes', 'hours', 'days', ...(unit.value === 'seconds' ? ['seconds'] : [])] as Unit[]).map((u) => ({ value: u, label: t.flowBuilder.units[u] })))

function send(text: string, u: Unit): void {
  const n = Number(text.trim().replace(',', '.'))
  mine = text.trim() && Number.isFinite(n) && n > 0 ? Math.round(n * size(u)) : null
  emit('update', mine ?? undefined)
}
function changeUnit(u: Unit): void {
  const kept = count.value
  unit.value = u
  send(kept, u)
}
</script>

<template>
  <div class="fl-delay">
    <InputText id="fl-delay" :model-value="count" :disabled="disabled" size="small" inputmode="decimal" data-testid="fl-delay" @update:model-value="send(String($event ?? ''), unit)" />
    <Select :model-value="unit" :options="options" option-label="label" option-value="value" :disabled="disabled" size="small" :aria-label="t.flowBuilder.fields.delayUnit" data-testid="fl-delay-unit" @update:model-value="changeUnit($event as Unit)" />
  </div>
</template>

<style scoped>
.fl-delay {
  display: grid;
  grid-template-columns: minmax(4rem, 1fr) minmax(7rem, 1.4fr);
  gap: 0.4rem;
}
</style>
