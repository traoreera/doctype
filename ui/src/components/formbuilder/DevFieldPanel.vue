<script setup lang="ts">
import AutoComplete from 'primevue/autocomplete'
import Button from 'primevue/button'
import Checkbox from 'primevue/checkbox'
import InputNumber from 'primevue/inputnumber'
import InputText from 'primevue/inputtext'
import Select from 'primevue/select'
import Textarea from 'primevue/textarea'
import { computed, ref, watch } from 'vue'
import { t } from '@/i18n'
import { FIELD_GROUPS, PICKERS_WITH_TYPE, optionsKind, pickersFor, typedDefault, type DevField } from '@/lib/doctypebuilder'
import type { Nudge } from '@/lib/formbuilder'
import type { FieldType } from '@/lib/types'

/**
 * Les propriétés d'un champ dans le constructeur de DocTypes (mode développeur) : TOUT ce que le schéma connaît d'un champ
 * (`schema.FieldDef`), groupé comme dans le DocType de Frappe. Le panneau n'écrit que des retouches (`patch`, `retype`, `rename`) que
 * `lib/doctypebuilder` applique ; c'est le serveur qui juge la définition entière (« Vérifier »).
 */
const props = defineProps<{
  field: DevField
  /** Les autres champs du type : `options` d'un DynamicLink, et pour dire qu'un nom est pris. */
  siblings: string[]
  /** Les types de document existants (cible d'un Link, exclusions pour DynamicLink). */
  doctypes: { name: string; label: string }[]
  /** Les types enfants (`istable`) de l'organisation : cibles possibles d'un champ Table. */
  childTypes?: { name: string; label: string }[]
  /** Le DocType édité est lui-même un type enfant : les propriétés de ligne refusées par le schéma sont grisées. */
  istable?: boolean
  isPlaced: boolean
}>()
const emit = defineEmits<{
  (e: 'patch', value: Record<string, unknown>): void
  (e: 'retype', value: FieldType): void
  (e: 'rename', value: string): void
  (e: 'remove'): void
  (e: 'nudge', how: Nudge): void
  (e: 'unplace'): void
  (e: 'place'): void
}>()

const TYPES = FIELD_GROUPS.map((g) => ({ label: g.label, items: g.types.map((type) => ({ value: type, label: type })) }))
// Dans les lignes d'une table enfant, le schéma refuse Table (pas d'imbrication), Image et Attach (pas de fichiers).
const CHILD_REFUSED = new Set(['Table', 'Image', 'Attach'])
const typeOptions = computed(() =>
  TYPES.map((g) => ({ ...g, items: g.items.map((it) => ({ ...it, disabled: props.istable === true && CHILD_REFUSED.has(it.value) })) })),
)
const kind = computed(() => optionsKind(props.field.fieldtype))
const str = (key: string): string => (typeof props.field[key] === 'string' ? (props.field[key] as string) : '')
const bool = (key: string): boolean => props.field[key] === true
/** Les aides à la saisie que le schéma admet pour ce champ, et si l'une d'elles a besoin du champ qui dit le type. */
const pickers = computed(() => pickersFor(props.field.fieldtype, props.istable === true).map((value) => ({ value, label: t.devBuilder.pickers[value] })))
/** Une autre aide repart de zéro ; revalider la même (la liste émet quand même) garde ses réglages. */
function setPicker(kind: string | null): void {
  if ((kind ?? '') !== str('picker')) emit('patch', { picker: kind ?? '', picker_from: '', picker_types: [] })
}
const pickerNeedsType = computed(() => (PICKERS_WITH_TYPE as readonly string[]).includes(str('picker')))

// Le nom technique se tape librement et ne s'applique qu'à la validation (Entrée, sortie du champ) : chaque frappe renommerait partout.
const nameDraft = ref(props.field.fieldname)
watch(() => props.field.fieldname, (n) => (nameDraft.value = n))
const nameProblem = computed(() =>
  nameDraft.value === props.field.fieldname ? null
  : !/^[a-z][a-z0-9_]{0,62}$/.test(nameDraft.value) ? t.devBuilder.badName
  : props.siblings.includes(nameDraft.value) ? t.devBuilder.takenName
  : null,
)
function applyName(): void {
  if (nameDraft.value !== props.field.fieldname && !nameProblem.value) emit('rename', nameDraft.value)
}

const values = computed(() => (Array.isArray(props.field.options) ? (props.field.options as string[]).join('\n') : ''))
const defaultText = computed(() => (props.field.default === undefined || props.field.default === null ? '' : String(props.field.default)))

// Le type enfant d'une Table : autocomplétion sur les `istable` connus (ceux de l'organisation), saisie libre pour les autres
// (un plugin peut fournir un type enfant que l'écran ne liste pas — le serveur seul connaît tout le registre).
interface ChildOption { name: string; label: string }
const childShown = ref<string | ChildOption | null>(null)
const childOptions = ref<ChildOption[]>([])
watch(() => props.field.options, (v) => {
  const name = typeof v === 'string' ? v : ''
  childShown.value = name ? (props.childTypes ?? []).find((d) => d.name === name) ?? name : null
}, { immediate: true })
function childInput(v: unknown): void {
  childShown.value = v as string | ChildOption | null
  const name = typeof v === 'string' ? v.trim() : ((v as ChildOption | null)?.name ?? '')
  emit('patch', { options: name })
}
function childSelect(e: { value: ChildOption }): void {
  childShown.value = e.value
  emit('patch', { options: e.value.name })
}
function childComplete(e: { query: string }): void {
  const q = e.query.trim().toLowerCase()
  childOptions.value = (props.childTypes ?? []).filter((d) => !q || d.name.toLowerCase().includes(q) || d.label.toLowerCase().includes(q))
}
const FLAGS: { key: string; label: () => string; childOk?: false }[] = [
  { key: 'required', label: () => t.overrideProps.mandatory },
  { key: 'in_list_view', label: () => t.addedFields.inList },
  { key: 'read_only', label: () => t.overrideProps.readOnly },
  { key: 'hidden', label: () => t.overrideProps.hidden },
  { key: 'unique', label: () => t.devBuilder.unique, childOk: false }, // une ligne n'a pas d'identité propre (schéma)
  { key: 'set_only_once', label: () => t.devBuilder.setOnlyOnce, childOk: false },
  { key: 'allow_on_submit', label: () => t.devBuilder.allowOnSubmit, childOk: false },
  { key: 'no_copy', label: () => t.devBuilder.noCopy, childOk: false },
]
</script>

<template>
  <div class="fb-panel-body" data-testid="dev-field-panel">
    <p class="wf-kicker">{{ t.devBuilder.field }}</p>
    <h2 class="wf-panel-title" data-testid="fb-panel-title">{{ field.label || field.fieldname }}</h2>

    <div v-if="istable !== true" class="fb-moves" role="group" :aria-label="t.formBuilder.move">
      <template v-if="isPlaced">
        <Button icon="pi pi-arrow-up" text rounded severity="secondary" size="small" :aria-label="t.formBuilder.up" :title="t.formBuilder.up" @click="emit('nudge', 'up')" />
        <Button icon="pi pi-arrow-down" text rounded severity="secondary" size="small" :aria-label="t.formBuilder.down" :title="t.formBuilder.down" @click="emit('nudge', 'down')" />
        <Button icon="pi pi-arrow-left" text rounded severity="secondary" size="small" :aria-label="t.formBuilder.left" :title="t.formBuilder.left" @click="emit('nudge', 'left')" />
        <Button icon="pi pi-arrow-right" text rounded severity="secondary" size="small" :aria-label="t.formBuilder.right" :title="t.formBuilder.right" @click="emit('nudge', 'right')" />
        <Button icon="pi pi-angle-double-up" text rounded severity="secondary" size="small" :aria-label="t.formBuilder.prevSection" :title="t.formBuilder.prevSection" @click="emit('nudge', 'prevSection')" />
        <Button icon="pi pi-angle-double-down" text rounded severity="secondary" size="small" :aria-label="t.formBuilder.nextSection" :title="t.formBuilder.nextSection" @click="emit('nudge', 'nextSection')" />
        <Button :label="t.formBuilder.unplace" icon="pi pi-sign-out" text size="small" severity="secondary" @click="emit('unplace')" />
      </template>
      <Button v-else-if="!field.hidden" :label="t.formBuilder.place" icon="pi pi-sign-in" size="small" outlined @click="emit('place')" />
    </div>

    <label class="wf-field" for="dev-label">
      <span>{{ t.addedFields.label }}</span>
      <InputText id="dev-label" :model-value="str('label')" size="small" data-testid="dev-label" @update:model-value="emit('patch', { label: $event ?? '' })" />
    </label>
    <label class="wf-field" for="dev-name">
      <span>{{ t.addedFields.name }}</span>
      <InputText id="dev-name" v-model="nameDraft" size="small" :invalid="!!nameProblem" data-testid="dev-name" @blur="applyName" @keydown.enter.prevent="applyName" />
      <span v-if="nameProblem" class="wf-help fb-error">{{ nameProblem }}</span>
      <span v-else class="desk-muted wf-help">{{ t.devBuilder.renameHint }}</span>
    </label>
    <label class="wf-field" for="dev-type">
      <span>{{ t.addedFields.type }}</span>
      <Select
        input-id="dev-type"
        :model-value="field.fieldtype"
        :options="typeOptions"
        option-label="label"
        option-value="value"
        option-group-label="label"
        option-group-children="items"
        option-disabled="disabled"
        size="small"
        data-testid="dev-type"
        @update:model-value="emit('retype', $event)"
      />
    </label>

    <label v-if="kind === 'values'" class="wf-field" for="dev-values">
      <span>{{ t.addedFields.options }}</span>
      <Textarea id="dev-values" :model-value="values" rows="4" auto-resize data-testid="dev-values" @update:model-value="emit('patch', { options: ($event ?? '').split('\n').map((v: string) => v.trim()).filter(Boolean) })" />
    </label>
    <label v-else-if="kind === 'doctype'" class="wf-field" for="dev-target">
      <span>{{ t.devBuilder.linkTarget }}</span>
      <Select
        input-id="dev-target"
        :model-value="str('options') || null"
        :options="doctypes"
        option-label="label"
        option-value="name"
        filter
        show-clear
        size="small"
        data-testid="dev-target"
        @update:model-value="emit('patch', { options: $event ?? '' })"
      />
    </label>
    <label v-else-if="kind === 'child'" class="wf-field" for="dev-target">
      <span>{{ t.devBuilder.childType }}</span>
      <AutoComplete
        :model-value="childShown"
        :suggestions="childOptions"
        option-label="label"
        complete-on-focus
        dropdown
        size="small"
        input-id="dev-target"
        data-testid="dev-target"
        @update:model-value="childInput"
        @complete="childComplete"
        @option-select="childSelect"
      >
        <template #option="{ option }">
          <span>{{ option.label }}</span>
          <small v-if="option.label !== option.name" class="desk-muted" style="margin-left: 0.5rem">{{ option.name }}</small>
        </template>
      </AutoComplete>
    </label>
    <label v-else-if="kind === 'typeField'" class="wf-field" for="dev-typefield">
      <span>{{ t.devBuilder.typeField }}</span>
      <Select input-id="dev-typefield" :model-value="str('options') || null" :options="siblings" size="small" @update:model-value="emit('patch', { options: $event ?? '' })" />
    </label>
    <label v-if="field.fieldtype === 'Decimal' || field.fieldtype === 'Currency'" class="wf-field" for="dev-decimals">
      <span>{{ t.devBuilder.decimals }}</span>
      <InputNumber input-id="dev-decimals" :model-value="typeof field.decimals === 'number' ? field.decimals : null" :min="0" :max="9" size="small" @update:model-value="emit('patch', { decimals: $event ?? undefined })" />
    </label>
    <label v-if="field.fieldtype === 'Rating'" class="wf-field" for="dev-stars">
      <span>{{ t.devBuilder.stars }}</span>
      <InputNumber input-id="dev-stars" :model-value="typeof field.stars === 'number' ? field.stars : null" :min="1" :max="10" size="small" @update:model-value="emit('patch', { stars: $event ?? undefined })" />
    </label>
    <label v-if="pickers.length" class="wf-field" for="dev-picker">
      <span>{{ t.devBuilder.picker }}</span>
      <Select label-id="dev-picker" :model-value="str('picker') || null" :options="pickers" option-label="label" option-value="value" show-clear size="small" :placeholder="t.devBuilder.pickerNone" data-testid="dev-picker" @update:model-value="setPicker" />
    </label>
    <label v-if="pickerNeedsType" class="wf-field" for="dev-picker-from">
      <span>{{ t.devBuilder.pickerFrom }}</span>
      <Select label-id="dev-picker-from" :model-value="str('picker_from') || null" :options="siblings" size="small" data-testid="dev-picker-from" @update:model-value="emit('patch', { picker_from: $event ?? '' })" />
      <span class="desk-muted wf-help">{{ t.devBuilder.pickerFromHint }}</span>
    </label>

    <details class="fb-fold" open>
      <summary class="fb-fold-title">{{ t.devBuilder.behaviour }}</summary>
      <label v-for="flag in FLAGS" :key="flag.key" class="wf-check">
        <Checkbox :model-value="bool(flag.key)" binary :input-id="`dev-${flag.key}`" :data-testid="`dev-${flag.key}`" :disabled="props.istable === true && flag.childOk === false" @update:model-value="emit('patch', { [flag.key]: $event === true })" />
        <span>{{ flag.label() }}</span>
      </label>
      <label class="wf-field" for="dev-default">
        <span>{{ t.overrideProps.default }}</span>
        <InputText id="dev-default" :model-value="defaultText" size="small" :placeholder="field.fieldtype === 'Date' && props.istable !== true ? 'today' : ''" data-testid="dev-default" @update:model-value="emit('patch', { default: typedDefault(field.fieldtype, $event ?? '') })" />
      </label>
      <label class="wf-field" for="dev-description">
        <span>{{ t.formBuilder.description }}</span>
        <InputText id="dev-description" :model-value="str('description')" size="small" @update:model-value="emit('patch', { description: $event ?? '' })" />
      </label>
    </details>

    <details class="fb-fold">
      <summary class="fb-fold-title">{{ t.devBuilder.conditions }}</summary>
      <label v-for="key in ['depends_on', 'mandatory_depends_on', 'read_only_depends_on']" :key="key" class="wf-field" :for="`dev-${key}`">
        <span>{{ t.devBuilder.condition[key] }}</span>
        <InputText :id="`dev-${key}`" :model-value="str(key)" size="small" placeholder="statut == 'Ouvert'" @update:model-value="emit('patch', { [key]: $event ?? '' })" />
      </label>
      <label class="wf-field" for="dev-fetch">
        <span>{{ t.devBuilder.fetchFrom }}</span>
        <InputText id="dev-fetch" :model-value="str('fetch_from')" size="small" placeholder="client.ville" @update:model-value="emit('patch', { fetch_from: $event ?? '' })" />
      </label>
    </details>

    <Button :label="t.devBuilder.removeField" icon="pi pi-trash" severity="danger" text size="small" data-testid="dev-remove" @click="emit('remove')" />
  </div>
</template>
