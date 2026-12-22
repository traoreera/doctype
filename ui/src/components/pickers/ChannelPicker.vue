<script setup lang="ts">
import { ref } from 'vue'
import ListPicker from './ListPicker.vue'
import type { PickerProps } from './props'
import { t } from '@/i18n'
import type { Choice } from '@/lib/pickers'
import { useServices } from '@/lib/services'

/** Un canal d'envoi fourni par un plugin (WhatsApp, SMS…). Sans plugin qui en fournit, la liste est vide et dit pourquoi. */
defineProps<PickerProps>()
const emit = defineEmits<{ 'update:modelValue': [value: string | null] }>()

const { api } = useServices()
const choices = ref<Choice[] | null>(null)
const failed = ref(false)
api
  .notificationChoices()
  .then((got) => (choices.value = got.channels.map((c) => ({ value: c.name, label: c.label || c.name }))))
  .catch(() => (failed.value = true))
</script>

<template>
  <ListPicker
    :model-value="modelValue"
    :input-id="inputId"
    :label="field.label ?? field.fieldname"
    :choices="choices"
    :failed="failed"
    :placeholder="t.pickers.channel.placeholder"
    :empty-text="t.pickers.channel.empty"
    :unknown-text="t.pickers.channel.unknown"
    :required="field.required"
    :invalid="invalid"
    @update:model-value="emit('update:modelValue', $event)"
  />
</template>
