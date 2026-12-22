<script setup lang="ts">
import { computed, ref } from 'vue'
import ListPicker from './ListPicker.vue'
import type { PickerProps } from './props'
import { t } from '@/i18n'
import { moduleLabel } from '@/lib/modules'
import { pickableDoctypes, type Choice } from '@/lib/pickers'
import { useMeta } from '@/stores/meta'

/** Un type de document, choisi par son libellé (« Commande »), gardé par son nom (`Sales Order`). */
const props = defineProps<PickerProps>()
const emit = defineEmits<{ 'update:modelValue': [value: string | null] }>()

const store = useMeta()
const failed = ref(false)
store.loadSummaries().catch(() => (failed.value = true))

const choices = computed<Choice[] | null>(() => {
  if (!store.summaries) return null
  const offered = pickableDoctypes(store.summaries, props.doctype)
  // Le type déjà gardé se lit par son libellé même s'il ne se propose pas : « inconnu » ne se dit que d'un type absent des résumés.
  const kept = store.summaries.find((d) => d.name === props.modelValue)
  const types = kept && !offered.includes(kept) ? [kept, ...offered] : offered
  return types.map((d) => ({ value: d.name, label: d.label, hint: moduleLabel(d.module), icon: d.icon ?? 'file' }))
})
</script>

<template>
  <ListPicker
    :model-value="modelValue"
    :input-id="inputId"
    :label="field.label ?? field.fieldname"
    :choices="choices"
    :failed="failed"
    :placeholder="t.pickers.doctype.placeholder"
    :empty-text="t.pickers.doctype.empty"
    :unknown-text="t.pickers.doctype.unknown"
    :required="field.required"
    :invalid="invalid"
    @update:model-value="emit('update:modelValue', $event)"
  />
</template>
