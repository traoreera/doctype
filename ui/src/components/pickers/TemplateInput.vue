<script setup lang="ts">
import InputText from 'primevue/inputtext'
import Select from 'primevue/select'
import Textarea from 'primevue/textarea'
import { computed, nextTick, ref } from 'vue'
import type { PickerProps } from './props'
import { useTargetMeta } from './useTargetMeta'
import { t } from '@/i18n'
import { insertVariable, isTemplateWord, quotableFields, templateParts, TEMPLATE_WORDS } from '@/lib/pickers'

/**
 * Un texte où l'on INSÈRE ce qui change d'un document à l'autre (son numéro, qui a agi, un de ses champs) au lieu de taper `{{ doc.total }}`.
 * Dessous, le texte se relit avec les noms de tous les jours.
 */
const props = defineProps<PickerProps>()
const emit = defineEmits<{ 'update:modelValue': [value: string | null] }>()

const { meta } = useTargetMeta(() => props.target)
const text = computed(() => (typeof props.modelValue === 'string' ? props.modelValue : ''))

const groups = computed(() => [
  { label: t.pickers.template.common, items: TEMPLATE_WORDS.map((w) => ({ value: w as string, label: t.pickers.template.words[w] })) },
  ...(meta.value ? [{ label: t.pickers.template.fieldsOf(meta.value.label ?? meta.value.name), items: quotableFields(meta.value).map((f) => ({ value: `doc.${f.fieldname}`, label: f.label ?? f.fieldname })) }] : []),
])

/** Le nom d'une variable tel qu'on le lit ; `null` : elle ne correspond à rien (un champ d'un autre type, une faute de frappe). */
function variableLabel(name: string): string | null {
  if (isTemplateWord(name)) return t.pickers.template.words[name]
  if (!name.startsWith('doc.')) return null
  const f = meta.value?.fields.find((x) => x.fieldname === name.slice(4))
  if (f) return f.label ?? f.fieldname
  return meta.value ? null : name.slice(4) // sans type, on ne peut pas juger
}
const parts = computed(() => templateParts(text.value).map((p) => ('text' in p ? { text: p.text, kind: 'text' as const } : { text: variableLabel(p.variable) ?? p.variable, kind: variableLabel(p.variable) === null ? ('unknown' as const) : ('known' as const) })))
const hasVariables = computed(() => parts.value.some((p) => p.kind !== 'text'))
const hasUnknown = computed(() => parts.value.some((p) => p.kind === 'unknown'))

// Le curseur se retient quand le texte perd le focus (ouvrir la liste le lui prend) ; jamais visité, on ajoute à la fin.
const caret = ref<{ start: number; end: number } | null>(null)
function leave(e: FocusEvent): void {
  const el = e.target as HTMLInputElement | HTMLTextAreaElement
  caret.value = { start: el.selectionStart ?? el.value.length, end: el.selectionEnd ?? el.value.length }
}
const picked = ref<string | null>(null)
let resumeAt: number | null = null
async function insert(variable: string | null): Promise<void> {
  if (!variable) return
  const end = text.value.length
  const at = caret.value ?? { start: end, end }
  const next = insertVariable(text.value, variable, Math.min(at.start, end), Math.min(at.end, end))
  emit('update:modelValue', next.text)
  caret.value = { start: next.caret, end: next.caret }
  resumeAt = next.caret
  picked.value = variable
  await nextTick()
  picked.value = null // la liste propose, elle ne garde pas de choix
}
/** La liste rend le focus à son bouton en se fermant : on le ramène juste après, là où la frappe continue. */
function resume(): void {
  if (resumeAt === null) return
  const at = resumeAt
  resumeAt = null
  setTimeout(() => {
    const el = document.getElementById(props.inputId) as HTMLInputElement | HTMLTextAreaElement | null
    el?.focus()
    el?.setSelectionRange(at, at)
  }, 0)
}
</script>

<template>
  <div class="picker">
    <component
      :is="field.fieldtype === 'LongText' ? Textarea : InputText"
      :id="inputId"
      :model-value="text"
      :invalid="invalid"
      v-bind="field.fieldtype === 'LongText' ? { rows: 4, autoResize: true } : { autocomplete: 'off' }"
      fluid
      @update:model-value="emit('update:modelValue', $event || null)"
      @blur="leave"
    />
    <div class="picker-actions">
      <Select
        :model-value="picked"
        :options="groups"
        option-label="label"
        option-value="value"
        option-group-label="label"
        option-group-children="items"
        filter
        :filter-placeholder="t.search"
        reset-filter-on-hide
        auto-filter-focus
        :empty-filter-message="t.noResult"
        size="small"
        :placeholder="t.pickers.template.insert"
        :aria-label="t.pickers.template.insertIn(field.label ?? field.fieldname)"
        data-testid="template-insert"
        @update:model-value="insert"
        @before-hide="resume"
      />
    </div>
    <!-- eslint-disable-next-line vue/singleline-html-element-content-newline -->
    <p v-if="hasVariables" class="template-preview" data-testid="template-preview"><span class="desk-muted">{{ t.pickers.template.preview }}</span>{{ ' ' }}<template v-for="(p, i) in parts" :key="i"><template v-if="p.kind === 'text'">{{ p.text }}</template><span v-else :class="['template-word', p.kind]" :title="p.kind === 'unknown' ? t.pickers.template.unknown : undefined">{{ p.text }}</span></template></p>
    <small v-if="hasUnknown" class="picker-note warn" data-testid="picker-note">{{ t.pickers.template.unknown }}</small>
  </div>
</template>
