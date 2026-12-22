<script setup lang="ts">
import Button from 'primevue/button'
import InputText from 'primevue/inputtext'
import MultiSelect from 'primevue/multiselect'
import Select from 'primevue/select'
import { computed, ref, watch } from 'vue'
import FieldInput from '@/components/FieldInput.vue'
import type { PickerProps } from './props'
import { useTargetMeta } from './useTargetMeta'
import { useUnfinishedInput } from '@/composables/useUnfinishedInput'
import { t } from '@/i18n'
import {
  MAX_CONDITION, conditionLength, isDateField, operatorsFor, readCondition, rowFits, takesList, takesNoValue, usableInCondition, writeCondition, writeRow,
  type ConditionMode, type ConditionOp, type ConditionRow, type ConditionValue,
} from '@/lib/conditions'
import { optionLabel } from '@/lib/format'
import { pickableFields } from '@/lib/pickers'
import type { FieldMeta } from '@/lib/types'

/**
 * Une condition en lignes : [champ] [comparaison] [valeur], « toutes » ou « au moins une ». La valeur du champ reste le TEXTE du serveur
 * (`lib/conditions`), écrit à chaque choix. Une condition que les lignes ne savent pas dire à l'identique s'affiche telle quelle et se
 * modifie à la main : elle n'est jamais reformulée d'office. Une ligne commencée sans valeur ne s'écrit pas : la fiche refuse alors
 * d'enregistrer, car la condition écrite viserait plus de documents que ce que l'écran montre.
 */
const props = defineProps<PickerProps>()
const emit = defineEmits<{ 'update:modelValue': [value: string | null] }>()

const { meta, failed } = useTargetMeta(() => props.target)
const text = computed(() => (typeof props.modelValue === 'string' ? props.modelValue : ''))
const fieldOf = (name: string): FieldMeta | undefined => meta.value?.fields.find((f) => f.fieldname === name)

interface Line extends ConditionRow {
  /** Une clé stable : retirer la ligne 1 ne doit pas faire « glisser » la saisie de la 2. */
  key: number
}
let seq = 0
const mode = ref<ConditionMode>('all')
const lines = ref<Line[]>([])
/** Le texte n'a pas la forme de lignes : il ne se modifie qu'à la main. */
const unreadable = ref(false)
/** Il l'a, mais une valeur ne se montrerait pas telle qu'elle est écrite (`statut == 5`, `pct < 150`) : le texte, lui, le dit. */
const odd = ref(false)
/** L'utilisateur a choisi d'écrire lui-même. */
const byHand = ref(false)

/** La ligne a une valeur, que le contrôle du champ sait montrer : elle compte. */
const complete = (l: ConditionRow): boolean => writeRow(l) !== null && rowFits(l, fieldOf(l.field))
/** Jugé sur le texte RELU, jamais sur ce qui se tape : « 1: », en route vers « 1:30 », n'est pas une condition écrite à la main. */
function judge(rows: ConditionRow[] | undefined): void {
  odd.value = !!meta.value && !!rows && !rows.every(complete)
}
/** Ce que ces lignes viennent d'écrire : son retour par `modelValue` ne les relit pas (une ligne encore incomplète disparaîtrait). */
let written: string | null | undefined
function read(now: string): void {
  written = undefined
  const got = readCondition(now)
  unreadable.value = got === null
  mode.value = got?.mode ?? 'all'
  lines.value = (got?.rows ?? []).map((r) => ({ ...r, key: ++seq }))
  judge(got?.rows)
}
watch(text, (now) => (written !== undefined && (written ?? '') === now ? undefined : read(now)), { immediate: true })
watch(meta, () => judge(readCondition(text.value)?.rows))
const manual = computed(() => byHand.value || unreadable.value || odd.value)

function push(): void {
  written = writeCondition({ mode: mode.value, rows: lines.value.filter(complete) })
  emit('update:modelValue', written)
}
function change(key: number, patch: Partial<ConditionRow>): void {
  lines.value = lines.value.map((l) => (l.key === key ? { ...l, ...patch } : l))
  push()
}
/** Un autre champ : sa première comparaison, sans valeur (celle d'avant n'est peut-être pas de la même nature). Revalider le même ne change rien. */
function changeField(key: number, name: string): void {
  if (lines.value.find((l) => l.key === key)?.field === name) return
  const f = fieldOf(name)
  change(key, { field: name, op: f ? operatorsFor(f)[0]! : '==', value: null })
}
function changeOp(line: Line, op: ConditionOp): void {
  const value: ConditionValue = takesNoValue(op) ? null : takesList(op) ? (Array.isArray(line.value) ? line.value : typeof line.value === 'string' ? [line.value] : []) : Array.isArray(line.value) ? (line.value[0] ?? null) : line.value
  change(line.key, { op, value })
}
function add(): void {
  lines.value = [...lines.value, { key: ++seq, field: '', op: '==', value: null }]
}
function remove(key: number): void {
  lines.value = lines.value.filter((l) => l.key !== key)
  push()
}
function changeMode(to: ConditionMode): void {
  mode.value = to
  push()
}
/** Ce qu'on tape à la main : relu à chaque frappe, pour savoir si l'on peut revenir aux lignes. */
function type(value: string | undefined): void {
  byHand.value = true // un texte qui redevient lisible ne reprend pas la main à qui est en train de l'écrire
  written = undefined
  emit('update:modelValue', value || null)
}

/** Ce qui se voit en lignes et ne compte pas encore. Une condition écrite à la main n'en a jamais : le serveur seul la juge. */
const unfinished = computed(() => !!props.target && !failed.value && !manual.value && lines.value.some((l) => !!l.field && !complete(l)))
useUnfinishedInput(
  () => props.field.fieldname,
  () => (unfinished.value ? t.pickers.condition.unfinished : null),
  // Un autre document est à l'écran, peut-être avec le même texte : ses lignes à lui, sans celle qu'on avait commencée.
  () => lines.value.every(complete) || read(text.value),
)

/** Un montant exact est un texte pour le serveur, qui refuse de le comparer : son absence de la liste se dit. */
const hasAmounts = computed(() => !!meta.value && pickableFields(meta.value, ['Decimal', 'Currency']).length > 0)
const offered = computed(() => (meta.value ? pickableFields(meta.value).filter(usableInCondition) : []))
/** Les champs d'une ligne : ceux qu'on propose, et le sien s'il n'en est pas (masqué, réservé, ou d'un autre type). */
function fieldChoices(line: Line): { value: string; label: string }[] {
  const own = line.field && !offered.value.some((f) => f.fieldname === line.field) ? [{ value: line.field, label: fieldOf(line.field)?.label ?? line.field }] : []
  return [...own, ...offered.value.map((f) => ({ value: f.fieldname, label: f.label ?? f.fieldname }))]
}
const usable = (line: Line): boolean => {
  const f = fieldOf(line.field)
  return !!f && usableInCondition(f)
}
function opLabel(op: ConditionOp, f: FieldMeta | undefined): string {
  const words = t.pickers.condition.ops
  if (f?.fieldtype === 'Boolean' && (op === 'set' || op === 'unset')) return op === 'set' ? words.checked : words.unchecked
  if (isDateField(f) && op in t.pickers.condition.dateOps) return t.pickers.condition.dateOps[op as keyof typeof t.pickers.condition.dateOps]
  // Sur un nombre, « rempli » (`champ`) écarte aussi zéro, et « a une valeur » (`champ != null`) non : les deux se disent autrement.
  if (f && operatorsFor(f).includes('null') && (op === 'set' || op === 'unset')) return op === 'set' ? words.nonzero : words.zero
  return words[op]
}
function opChoices(line: Line): { value: ConditionOp; label: string }[] {
  const f = fieldOf(line.field)
  const ops = f ? operatorsFor(f) : []
  return (ops.includes(line.op) ? ops : [line.op, ...ops]).map((op) => ({ value: op, label: opLabel(op, f) }))
}
/** Le champ de saisie de la valeur : le vrai contrôle du type (date, options, document lié…), débarrassé de ses règles. */
function valueField(line: Line): FieldMeta {
  const f = fieldOf(line.field)
  const base = { fieldname: `${line.field}_value`, label: t.pickers.condition.value, required: true, hidden: false, in_list_view: false }
  if (!f || !usableInCondition(f)) return { ...base, fieldtype: typeof line.value === 'number' ? 'Number' : 'Text' }
  if (f.fieldtype === 'Select') {
    const options = Array.isArray(f.options) ? f.options : []
    const unlisted = typeof line.value === 'string' && line.value && !options.includes(line.value) ? [line.value] : [] // gardée visible, même retirée du type
    return { ...base, fieldtype: 'Select', options: [...unlisted, ...options], option_labels: f.option_labels }
  }
  if (f.fieldtype === 'Link') return { ...base, fieldtype: 'Link', options: f.options }
  const plain = f.fieldtype === 'LongText' || f.fieldtype === 'DynamicLink' // une valeur à comparer tient sur une ligne
  return { ...base, fieldtype: plain ? 'Text' : f.fieldtype, stars: f.stars }
}
function listOptions(line: Line): { value: string; label: string }[] {
  const f = fieldOf(line.field)
  const options = Array.isArray(f?.options) ? f.options : []
  const extra = Array.isArray(line.value) ? line.value.filter((v) => !options.includes(v)) : []
  return [...extra, ...options].map((v) => ({ value: v, label: f ? optionLabel(f, v) : v }))
}
const yesNo = [
  { value: true, label: t.yes },
  { value: false, label: t.no },
]
const modes = [
  { value: 'all' as const, label: t.pickers.condition.all },
  { value: 'any' as const, label: t.pickers.condition.any },
]
const tooLong = computed(() => conditionLength(text.value) > MAX_CONDITION)
const labelOf = computed(() => props.field.label ?? props.field.fieldname)
</script>

<template>
  <div class="picker condition" role="group" :aria-label="labelOf" data-testid="condition-builder">
    <!-- Pas encore de type : rien à comparer. Une condition déjà écrite reste lisible. -->
    <template v-if="!target || failed">
      <InputText v-if="text || failed" :id="inputId" :model-value="text" :invalid="invalid" class="code-input" autocomplete="off" spellcheck="false" :aria-label="labelOf" fluid data-testid="condition-text" @update:model-value="type" />
      <small class="picker-note" data-testid="condition-note">{{ failed ? t.pickers.condition.typeFailed : t.pickers.typeFirst }}</small>
    </template>

    <template v-else-if="manual">
      <InputText :id="inputId" :model-value="text" :invalid="invalid" class="code-input" autocomplete="off" spellcheck="false" :aria-label="labelOf" fluid data-testid="condition-text" @update:model-value="type" />
      <small class="picker-note" data-testid="condition-note">{{ unreadable || odd ? t.pickers.condition.handOnly : t.pickers.condition.handHint }}</small>
      <div v-if="!unreadable && !odd"><Button :label="t.pickers.condition.back" icon="pi pi-list" text size="small" severity="secondary" data-testid="condition-rows" @click="byHand = false" /></div>
    </template>

    <p v-else-if="!meta" class="desk-muted picker-note">{{ t.loading }}</p>

    <template v-else>
      <p v-if="!lines.length" class="picker-note" data-testid="condition-none">{{ t.pickers.condition.none }}</p>
      <Select
        v-if="lines.length > 1"
        :model-value="mode"
        :options="modes"
        option-label="label"
        option-value="value"
        size="small"
        class="condition-mode"
        :aria-label="`${t.pickers.condition.mode} : ${modes.find((m) => m.value === mode)!.label}`"
        data-testid="condition-mode"
        @update:model-value="changeMode"
      />
      <ul v-if="lines.length" class="condition-lines">
        <li v-for="(line, i) in lines" :key="line.key" class="condition-line" role="group" :aria-label="t.pickers.condition.line(i + 1)" :data-testid="`condition-line-${i}`">
          <Select
            :label-id="i === 0 ? inputId : `${inputId}-f-${line.key}`"
            :model-value="line.field || null"
            :options="fieldChoices(line)"
            option-label="label"
            option-value="value"
            :filter="offered.length > 6"
            :filter-placeholder="t.search"
            auto-filter-focus
            :empty-filter-message="t.noResult"
            :placeholder="t.pickers.field.placeholder"
            :aria-label="`${t.pickers.condition.field} : ${fieldOf(line.field)?.label ?? (line.field || t.pickers.field.placeholder)}`"
            :invalid="!!line.field && !usable(line)"
            class="condition-field"
            data-part="field"
            @update:model-value="changeField(line.key, $event)"
          />
          <Select
            v-if="line.field"
            :model-value="line.op"
            :options="opChoices(line)"
            option-label="label"
            option-value="value"
            :aria-label="`${t.pickers.condition.op} : ${opLabel(line.op, fieldOf(line.field))}`"
            class="condition-op"
            data-part="op"
            @update:model-value="changeOp(line, $event)"
          />
          <div v-if="line.field && !takesNoValue(line.op)" class="condition-value" data-part="value">
            <label class="visually-hidden" :for="`${inputId}-v-${line.key}`">{{ t.pickers.condition.value }}</label>
            <MultiSelect
              v-if="takesList(line.op)"
              :model-value="line.value"
              :options="listOptions(line)"
              option-label="label"
              option-value="value"
              :show-toggle-all="false"
              :placeholder="t.pickers.condition.values"
              :input-id="`${inputId}-v-${line.key}`"
              fluid
              @update:model-value="change(line.key, { value: $event ?? [] })"
            />
            <Select v-else-if="typeof line.value === 'boolean' || fieldOf(line.field)?.fieldtype === 'Boolean'" :model-value="line.value" :options="yesNo" option-label="label" option-value="value" fluid @update:model-value="change(line.key, { value: $event })" />
            <FieldInput v-else :key="`${line.field}:${line.op}`" :field="valueField(line)" :model-value="line.value" :input-id="`${inputId}-v-${line.key}`" :doctype="doctype" @update:model-value="change(line.key, { value: $event as ConditionValue })" />
          </div>
          <Button icon="pi pi-times" text rounded size="small" severity="secondary" class="condition-remove" :aria-label="t.pickers.condition.remove(i + 1)" :title="t.pickers.condition.remove(i + 1)" @click="remove(line.key)" />
          <small v-if="line.field && !usable(line)" class="picker-note warn" data-testid="condition-unknown">{{ t.pickers.field.unknown }}</small>
          <small v-else-if="!complete(line)" class="picker-note" data-testid="condition-incomplete">{{ t.pickers.condition.incomplete }}</small>
        </li>
      </ul>
      <small v-if="hasAmounts && lines.length" class="picker-note" data-testid="condition-amounts">{{ t.pickers.condition.amounts }}</small>
      <div class="picker-actions">
        <Button :label="t.pickers.condition.add" icon="pi pi-plus" text size="small" data-testid="condition-add" @click="add" />
        <Button :label="t.pickers.condition.byHand" icon="pi pi-pencil" text size="small" severity="secondary" data-testid="condition-by-hand" @click="byHand = true" />
      </div>
    </template>
    <small v-if="tooLong" class="picker-note warn" role="alert">{{ t.pickers.condition.tooLong(MAX_CONDITION) }}</small>
  </div>
</template>
