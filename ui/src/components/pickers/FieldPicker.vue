<script setup lang="ts">
import { computed } from 'vue'
import ListPicker from './ListPicker.vue'
import type { PickerProps } from './props'
import { useTargetMeta } from './useTargetMeta'
import { t } from '@/i18n'
import { pickableFields, type Choice } from '@/lib/pickers'

/** Un champ du type choisi à côté, par son libellé. Changer de type n'efface rien : un champ qui n'y est plus se montre comme inconnu. */
const props = defineProps<PickerProps>()
const emit = defineEmits<{ 'update:modelValue': [value: string | null] }>()

const { meta, failed } = useTargetMeta(() => props.target)
const choices = computed<Choice[] | null>(() => meta.value && pickableFields(meta.value, props.field.picker_types).map((f) => ({ value: f.fieldname, label: f.label ?? f.fieldname, hint: f.label ? f.fieldname : undefined })))
</script>

<template>
  <ListPicker
    :model-value="modelValue"
    :input-id="inputId"
    :label="field.label ?? field.fieldname"
    :choices="choices"
    :failed="failed"
    :locked="target ? null : t.pickers.typeFirst"
    :placeholder="t.pickers.field.placeholder"
    :empty-text="t.pickers.field.empty"
    :unknown-text="t.pickers.field.unknown"
    :required="field.required"
    :invalid="invalid"
    @update:model-value="emit('update:modelValue', $event)"
  />
</template>
