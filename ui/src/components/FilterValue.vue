<script setup lang="ts">
/** UNE valeur de filtre, saisie selon le type du champ : la barre en pose une, ou deux pour « compris entre ». */
import DatePicker from 'primevue/datepicker'
import InputNumber from 'primevue/inputnumber'
import InputText from 'primevue/inputtext'
import Select from 'primevue/select'
import { intlLocale } from '@/i18n'
import { dateFromUtc, utcFromDate } from '@/lib/datetime'
import { dateFromIso, datePattern, isoFromDate, optionLabel } from '@/lib/format'
import type { FieldMeta } from '@/lib/types'

defineProps<{ field: FieldMeta; value: unknown; label: string }>()
const emit = defineEmits<{ 'update:value': [value: unknown]; apply: [] }>()
</script>

<template>
  <Select
    v-if="field.fieldtype === 'Select'"
    :model-value="value"
    :options="((field.options as string[]) ?? []).map((v) => ({ label: optionLabel(field, v), value: v }))"
    option-label="label"
    option-value="value"
    size="small"
    :aria-label="label"
    @update:model-value="emit('update:value', $event)"
  />
  <InputNumber
    v-else-if="['Number', 'Rating', 'Int', 'Percent'].includes(field.fieldtype)"
    :model-value="typeof value === 'number' ? value : null"
    :use-grouping="false"
    :max-fraction-digits="10"
    :locale="intlLocale"
    size="small"
    :aria-label="label"
    @input="emit('update:value', $event.value ?? null)"
    @update:model-value="emit('update:value', $event)"
    @keydown.enter="emit('apply')"
  />
  <DatePicker
    v-else-if="field.fieldtype === 'Date'"
    :model-value="dateFromIso(typeof value === 'string' ? value : null)"
    :date-format="datePattern()"
    size="small"
    :aria-label="label"
    @update:model-value="emit('update:value', $event instanceof Date ? isoFromDate($event) : null)"
  />
  <DatePicker
    v-else-if="field.fieldtype === 'Datetime'"
    :model-value="dateFromUtc(typeof value === 'string' ? value : null)"
    :date-format="datePattern()"
    show-time
    hour-format="24"
    size="small"
    :aria-label="label"
    @update:model-value="emit('update:value', $event instanceof Date ? utcFromDate(new Date(new Date($event).setSeconds(0, 0))) : null)"
  />
  <InputText
    v-else
    :model-value="typeof value === 'string' ? value : ''"
    size="small"
    :aria-label="label"
    @update:model-value="emit('update:value', $event)"
    @keydown.enter="emit('apply')"
  />
</template>
