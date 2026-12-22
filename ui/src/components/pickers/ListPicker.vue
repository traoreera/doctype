<script setup lang="ts">
import InputText from 'primevue/inputtext'
import Select from 'primevue/select'
import { computed } from 'vue'
import { t } from '@/i18n'
import { piIcon } from '@/lib/icons'
import type { Choice } from '@/lib/pickers'

/**
 * Une liste cherchable par libellé, qui garde un nom technique. Commune aux types, champs, canaux et rapports : ce qui diffère est la
 * liste. Une valeur gardée qu'elle ne connaît pas reste VISIBLE et choisie, et le dit : elle n'est jamais effacée d'office.
 */
const props = defineProps<{
  modelValue: unknown
  inputId: string
  label: string
  /** `null` : la liste se charge encore. */
  choices: Choice[] | null
  /** La liste n'a pas pu être lue : le champ se tape, personne n'est bloqué. */
  failed?: boolean
  /** Pourquoi rien ne se choisit pour l'instant (« choisissez d'abord le type »). */
  locked?: string | null
  /** Ce qu'une liste vide veut dire. */
  emptyText: string
  placeholder: string
  unknownText: string
  required?: boolean
  invalid?: boolean
}>()
const emit = defineEmits<{ 'update:modelValue': [value: string | null] }>()

const value = computed(() => (typeof props.modelValue === 'string' && props.modelValue ? props.modelValue : null))
const known = computed(() => props.choices?.find((c) => c.value === value.value))
const unknown = computed(() => !!value.value && !!props.choices && !known.value)
const options = computed<Choice[]>(() => (value.value && !known.value ? [{ value: value.value, label: value.value }, ...(props.choices ?? [])] : (props.choices ?? [])))
const nothing = computed(() => !!props.choices && !props.choices.length)
const note = computed(() => (props.locked ? props.locked : unknown.value ? props.unknownText : nothing.value ? props.emptyText : null))
</script>

<template>
  <div class="picker">
    <template v-if="failed && !locked">
      <InputText :id="inputId" :model-value="value ?? ''" :invalid="invalid" autocomplete="off" fluid @update:model-value="emit('update:modelValue', $event || null)" />
      <small class="picker-note" data-testid="picker-note">{{ t.pickers.failed }}</small>
    </template>
    <template v-else>
      <Select
        :label-id="inputId"
        :model-value="value"
        :options="options"
        option-label="label"
        option-value="value"
        :placeholder="placeholder"
        :aria-label="`${label} : ${known?.label ?? value ?? placeholder}`"
        :filter="options.length > 6"
        :filter-fields="['label', 'value', 'hint']"
        :filter-placeholder="t.search"
        reset-filter-on-hide
        auto-filter-focus
        :empty-filter-message="t.noResult"
        :empty-message="t.noResult"
        :loading="!choices && !locked"
        :disabled="!!locked || (nothing && !value)"
        :show-clear="!required && !!value && !locked"
        :invalid="invalid"
        fluid
        @update:model-value="emit('update:modelValue', $event ?? null)"
      >
        <template #option="{ option }">
          <i v-if="option.icon" :class="[piIcon(option.icon), 'picker-icon']" aria-hidden="true" />
          <span>{{ option.label }}</span>
          <small v-if="option.hint" class="desk-muted picker-hint">{{ option.hint }}</small>
        </template>
      </Select>
      <small v-if="note" :class="['picker-note', { warn: unknown && !locked }]" data-testid="picker-note">{{ note }}</small>
    </template>
  </div>
</template>
