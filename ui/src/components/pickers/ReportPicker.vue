<script setup lang="ts">
import { ref } from 'vue'
import ListPicker from './ListPicker.vue'
import type { PickerProps } from './props'
import { t } from '@/i18n'
import type { Choice } from '@/lib/pickers'
import { useServices } from '@/lib/services'

/** Un rapport fourni par une application : ceux que l'utilisateur peut lancer. */
defineProps<PickerProps>()
const emit = defineEmits<{ 'update:modelValue': [value: string | null] }>()

const { api } = useServices()
const choices = ref<Choice[] | null>(null)
const failed = ref(false)
api
  .pluginReports()
  .then((got) => (choices.value = got.items.map((r) => ({ value: r.name, label: r.label || r.name, icon: 'chart-bar' }))))
  .catch(() => (failed.value = true))
</script>

<template>
  <ListPicker
    :model-value="modelValue"
    :input-id="inputId"
    :label="field.label ?? field.fieldname"
    :choices="choices"
    :failed="failed"
    :placeholder="t.pickers.report.placeholder"
    :empty-text="t.pickers.report.empty"
    :unknown-text="t.pickers.report.unknown"
    :required="field.required"
    :invalid="invalid"
    @update:model-value="emit('update:modelValue', $event)"
  />
</template>
