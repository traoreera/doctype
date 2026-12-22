<script setup lang="ts">
import Button from 'primevue/button'
import Checkbox from 'primevue/checkbox'
import InputText from 'primevue/inputtext'
import Message from 'primevue/message'
import Select from 'primevue/select'
import { computed, onMounted, ref, watch } from 'vue'
import { useRouter } from 'vue-router'
import DevFieldPanel from '@/components/formbuilder/DevFieldPanel.vue'
import FieldCard from '@/components/formbuilder/FieldCard.vue'
import FormCanvas, { type CardView, type Selection } from '@/components/formbuilder/FormCanvas.vue'
import SectionPanel from '@/components/formbuilder/SectionPanel.vue'
import { useLeaveGuard } from '@/composables/useLeaveGuard'
import { describeError, useNotify } from '@/composables/useNotify'
import { t } from '@/i18n'
import { ApiError } from '@/lib/api'
import {
  FIELD_GROUPS, PERM_ACTIONS, addField, assemble, boardOf, emptyDefinition, patchField, permEntries, permMode, permRows, removeField, renameField, retypeField, withPermEntries, withPermRows, yamlFileName,
  type DevDefinition, type DevField, type PermAction,
} from '@/lib/doctypebuilder'
import { DRAG_FIELD, boardProblems, locate, moveField, nudge, placed, unplace, type Board, type Nudge } from '@/lib/formbuilder'
import { useHost } from '@/lib/host'
import { useServices } from '@/lib/services'
import type { AuthPermission } from '@/lib/xauth'
import type { FieldType } from '@/lib/types'
import { useSession } from '@/stores/session'
import { useMeta } from '@/stores/meta'

/**
 * Le constructeur de DocTypes du MODE DÉVELOPPEUR (process/programme.md §3.5), à la manière du DocType de Frappe en developer mode : créer un
 * type entier — ou en modifier un existant, à partir de son YAML d'origine — puis le TÉLÉCHARGER en YAML, à poser dans le dossier
 * `doctypes/` d'un plugin. Rien n'est enregistré : un type vit dans un plugin, chargé au démarrage, avec ses grants déclarés à auth.
 *
 * Même canevas que « Personnaliser » (`FormCanvas`), mais les champs ont ici TOUTES leurs propriétés (`DevFieldPanel`) et le type les
 * siennes (nom, module, nommage…). « Vérifier » fait juger la définition par le serveur COMME AU CHARGEMENT (`POST /devtools/check`) :
 * ce qu'il refuse s'affiche ligne par ligne ; ce qu'il accepte donne son YAML et les grants que le plugin devra déclarer. Ce que le
 * constructeur n'édite pas (hooks, permissions, workflow, vues) voyage tel quel.
 *
 * La page n'existe que si l'opérateur a ouvert le mode développeur (`doctype.desk.developer_mode`) ; le serveur répond sinon 404.
 */
const props = defineProps<{ doctype?: string; organization?: boolean }>()
const services = useServices()
const api = services.api
const session = useSession()
const host = useHost()
const metaStore = useMeta()
const router = useRouter()
const notify = useNotify()

const def = ref<DevDefinition>(emptyDefinition())
const board = ref<Board>(boardOf(def.value))
const owner = ref<string | null>(null)
const doctypes = ref<{ name: string; label: string }[]>([])
const childTypes = ref<{ name: string; label: string }[]>([])
const selected = ref<Selection | { kind: 'type' }>({ kind: 'type' })
const activeTab = ref(0)
const loading = ref(true)
const failure = ref('')
const checking = ref(false)
const saving = ref(false)
const verdict = ref<{ ok: true; yaml: string; grants: string[] } | { ok: false; message: string; lines: string[] } | null>(null)
const initial = ref('')

const assembled = computed(() => assemble(def.value, board.value))
const dirty = computed(() => !!initial.value && JSON.stringify(assembled.value) !== initial.value)
const problems = computed(() => boardProblems(board.value))
const isNew = computed(() => !props.doctype)
const isOrganization = computed(() => props.organization === true)
const canvasSelected = computed<Selection>({
  get: () => (selected.value?.kind === 'type' ? null : (selected.value as Selection)),
  set: (v) => (selected.value = v ?? { kind: 'type' }),
})
const chosenField = computed<DevField | null>(() => {
  const s = selected.value
  return s?.kind === 'field' ? def.value.fields.find((f) => f.fieldname === s.name) ?? null : null
})

function display(name: string): CardView {
  const f = def.value.fields.find((x) => x.fieldname === name)
  return { label: f?.label || name, fieldtype: f?.fieldtype ?? '?', mandatory: f?.required === true, readOnly: f?.read_only === true, hidden: f?.hidden === true }
}
/** La palette : les champs visibles qui ne sont pas placés (le serveur les mettrait à la fin du premier onglet). Un type enfant n'a pas de mise en page : tous ses champs y sont. */
const unplaced = computed(() => {
  const here = new Set(placed(board.value))
  return def.value.fields.filter((f) => !f.hidden && (def.value.istable === true || !here.has(f.fieldname))).map((f) => f.fieldname)
})

async function load(): Promise<void> {
  loading.value = true
  failure.value = ''
  verdict.value = null
  try {
    const summaries = await metaStore.loadSummaries()
    const custom = isOrganization.value ? (await api.customDocTypes()).items : []
    childTypes.value = custom.filter((item) => item.definition.istable === true).map((item) => ({ name: item.name, label: item.definition.label || item.name }))
    doctypes.value = [
      ...summaries.map((d) => ({ name: d.name, label: d.label && d.label !== d.name ? `${d.label} (${d.name})` : d.name })),
      // Une table enfant n'est pas une cible de lien : elle n'entre pas dans la liste des types citables.
      ...custom.filter((item) => item.definition.istable !== true && !summaries.some((d) => d.name === item.name)).map((item) => ({ name: item.name, label: item.definition.label || item.name })),
    ]
    if (props.doctype) {
      if (isOrganization.value) {
        const got = custom.find((item) => item.name === props.doctype)
        if (!got) throw new ApiError(404, 'doctype_not_found', t.devBuilder.organizationMissing(props.doctype))
        def.value = got.definition
        owner.value = 'organisation'
      } else {
        const got = await api.devDefinition(props.doctype)
        def.value = got.definition
        owner.value = got.owner
      }
    } else {
      def.value = emptyDefinition()
      if (isOrganization.value) def.value = { ...def.value, module: 'custom' }
      owner.value = null
    }
    board.value = boardOf(def.value)
    selected.value = { kind: 'type' }
    activeTab.value = 0
    initial.value = JSON.stringify(assemble(def.value, board.value))
  } catch (e) {
    failure.value = e instanceof ApiError && e.code === 'developer_mode_off' ? t.devBuilder.off : describeError(e)
  } finally {
    loading.value = false
  }
}

// ── Les champs ──
function newField(type: FieldType): void {
  const got = addField(def.value, type)
  def.value = got.def
  const s = selected.value
  if (got.def.istable !== true) {
    const at = s?.kind === 'section' ? { tab: s.tab, section: s.section } : { tab: activeTab.value, section: Math.max(0, (board.value.tabs[activeTab.value]?.sections.length ?? 1) - 1) }
    board.value = moveField(board.value, got.name, { ...at, column: 0, index: Infinity })
  }
  selected.value = { kind: 'field', name: got.name }
}
function patch(value: Record<string, unknown>): void {
  if (!chosenField.value) return
  const name = chosenField.value.fieldname
  def.value = patchField(def.value, name, value)
  if (value.hidden === true) board.value = unplace(board.value, name) // un champ masqué ne se place pas (le schéma le refuserait)
}
function retype(type: FieldType): void {
  if (chosenField.value) def.value = retypeField(def.value, chosenField.value.fieldname, type)
}
function rename(to: string): void {
  if (!chosenField.value) return
  const got = renameField(def.value, board.value, chosenField.value.fieldname, to)
  if (!got) return
  def.value = got.def
  board.value = got.board
  selected.value = { kind: 'field', name: to }
}
function remove(): void {
  if (!chosenField.value) return
  const got = removeField(def.value, board.value, chosenField.value.fieldname)
  def.value = got.def
  board.value = got.board
  selected.value = { kind: 'type' }
}
function onNudge(how: Nudge): void {
  if (!chosenField.value) return
  board.value = nudge(board.value, chosenField.value.fieldname, how)
  const at = locate(board.value, chosenField.value.fieldname)
  if (at) activeTab.value = at.tab
}
function place(): void {
  if (!chosenField.value) return
  board.value = moveField(board.value, chosenField.value.fieldname, { tab: activeTab.value, section: Math.max(0, (board.value.tabs[activeTab.value]?.sections.length ?? 1) - 1), column: 0, index: Infinity })
}
const overPalette = ref(false)
function dropOnPalette(e: DragEvent): void {
  overPalette.value = false
  const name = e.dataTransfer?.getData(DRAG_FIELD)
  if (!name) return
  e.preventDefault()
  board.value = unplace(board.value, name)
}

// ── Le type ──
type NamingKind = 'hash' | 'owner' | 'prompt' | 'series' | 'field'
const NAMINGS: { value: NamingKind; label: string }[] = [
  { value: 'hash', label: t.devBuilder.naming.hash },
  { value: 'series', label: t.devBuilder.naming.series },
  { value: 'field', label: t.devBuilder.naming.field },
  { value: 'prompt', label: t.devBuilder.naming.prompt },
  { value: 'owner', label: t.devBuilder.naming.owner },
]
const namingKind = computed<NamingKind>(() => {
  const n = def.value.naming
  return !n ? 'hash' : typeof n === 'string' ? n : 'series' in n ? 'series' : 'field'
})
function setNaming(kind: NamingKind): void {
  const next: DevDefinition = { ...def.value }
  if (kind === 'hash') delete next.naming
  else if (kind === 'series') next.naming = { series: `${(def.value.name || 'DOC').slice(0, 3).toUpperCase()}-{YYYY}-{#####}` }
  else if (kind === 'field') next.naming = { field: def.value.fields[0]?.fieldname ?? '' }
  else next.naming = kind
  def.value = next
}
function setType(key: string, value: unknown): void {
  const next: DevDefinition = { ...def.value }
  if (value === '' || value === false || value === null || value === undefined) delete next[key]
  else next[key] = value
  def.value = next
}
/** Un drapeau du type. Cocher `istable` ou `single` nettoie ce que le schéma refuse pour ce cas (enfant : module, nommage, titre, icône ; unique : soumission, nommage). */
function setFlag(flag: string, on: boolean): void {
  const next: DevDefinition = { ...def.value }
  if (on) next[flag] = true
  else delete next[flag]
  if (flag === 'istable' && on) {
    for (const key of ['submittable', 'single', 'naming', 'title_field', 'icon', 'module', 'image_field']) delete next[key]
    board.value = { tabs: [{ key: 't0', name: null, sections: [] }] } // un enfant n'a pas de mise en page
  } else if (flag === 'single' && on) {
    delete next.submittable
    delete next.naming
  }
  def.value = next
}
const fieldNames = computed(() => def.value.fields.map((f) => f.fieldname))

// ── Les droits (mode organisation : le type cite des grants EXISTANTS, déclarés par les plugins — jamais de code) ──
const grantable = ref<AuthPermission[]>([])
const ADMIN_GRANT = 'system:system_settings:write' // le grant que le serveur injecte par défaut sur chaque action
const grantOptions = computed(() => [
  { value: '@authenticated', label: t.devBuilder.perms.everyone },
  { value: ADMIN_GRANT, label: t.devBuilder.perms.adminGrant },
  ...grantable.value.map((p) => ({ value: p.name, label: p.description ? `${p.name} — ${p.description}` : p.name })),
])
const PERM_MODES = computed(() => [
  { value: 'default', label: t.devBuilder.perms.modeDefault },
  { value: 'closed', label: t.devBuilder.perms.modeClosed },
  { value: 'custom', label: t.devBuilder.perms.modeCustom },
])
/** `submit`/`cancel` n'existent que pour un type soumettable ; une table enfant n'a pas de droits propres. */
const permActions = computed<PermAction[]>(() =>
  PERM_ACTIONS.filter((a) => !(a === 'submit' || a === 'cancel') || def.value.submittable === true),
)
async function loadGrantable(): Promise<void> {
  const client = services.auth
  if (!isOrganization.value || !client) return
  try {
    grantable.value = await client.grantable(session.tenant ?? '')
  } catch {
    grantable.value = [] // sans catalogue, `@authenticated` reste proposable ; le serveur juge le reste
  }
}
function modeOf(action: PermAction): string {
  return permMode(def.value, action)
}
function setPermMode(action: PermAction, mode: string): void {
  if (mode === 'default') def.value = withPermEntries(def.value, action, null)
  else if (mode === 'closed') def.value = withPermEntries(def.value, action, [])
  else {
    const current = permEntries(def.value, action)
    def.value = withPermEntries(def.value, action, current?.length ? current : [grantOptions.value[0]?.value ?? '@authenticated'])
  }
}
function rowsOf(action: PermAction): { grant: string; if_owner: boolean }[] {
  return permRows(permEntries(def.value, action))
}
function patchPermRow(action: PermAction, index: number, patch: { grant?: string; if_owner?: boolean }): void {
  const rows = rowsOf(action).map((r, i) => (i === index ? { ...r, ...patch } : r))
  def.value = withPermRows(def.value, action, rows)
}
function addPermRow(action: PermAction): void {
  def.value = withPermRows(def.value, action, [...rowsOf(action), { grant: grantOptions.value[0]?.value ?? '@authenticated', if_owner: false }])
}
function removePermRow(action: PermAction, index: number): void {
  def.value = withPermRows(def.value, action, rowsOf(action).filter((_, i) => i !== index))
}

// ── Juger, télécharger ──
async function check(): Promise<boolean> {
  checking.value = true
  try {
    if (isOrganization.value) {
      const got = await api.checkCustomDocType(assembled.value)
      verdict.value = { ok: true, yaml: '', grants: got.grants }
    } else {
      const got = await api.devCheck(assembled.value)
      verdict.value = { ok: true, yaml: got.yaml, grants: got.grants }
    }
    return true
  } catch (e) {
    const lines = e instanceof ApiError ? e.details.map((d) => (d.field ? `${d.field} : ${d.msg}` : String(d.msg))) : []
    verdict.value = { ok: false, message: describeError(e), lines }
    return false
  } finally {
    checking.value = false
  }
}
async function download(): Promise<void> {
  if (isOrganization.value) return
  if (!(await check()) || verdict.value?.ok !== true) return
  if ((await host.saveText(yamlFileName(def.value), verdict.value.yaml, 'application/yaml;charset=utf-8')) !== 'saved') return
  initial.value = JSON.stringify(assembled.value) // téléchargé : plus rien à perdre en quittant
}

async function saveOrganization(): Promise<void> {
  if (!isOrganization.value || !(await check()) || verdict.value?.ok !== true) return
  saving.value = true
  try {
    const saved = await api.saveCustomDocType(assembled.value)
    def.value = saved.definition
    board.value = boardOf(def.value)
    owner.value = 'organisation'
    initial.value = JSON.stringify(assemble(def.value, board.value))
    verdict.value = { ok: true, yaml: '', grants: saved.grants }
    notify.success(t.devBuilder.organizationSaved)
    if (!props.doctype) await router.replace({ name: 'tenant-doctype', params: { doctype: saved.name } })
  } catch (e) {
    verdict.value = { ok: false, message: describeError(e), lines: e instanceof ApiError ? e.details.map((d) => (d.field ? `${d.field} : ${d.msg}` : String(d.msg))) : [] }
  } finally {
    saving.value = false
  }
}
// Le verdict vaut pour la définition jugée : on la change, il ne dit plus rien.
watch(assembled, () => {
  if (verdict.value?.ok) verdict.value = null
}, { deep: true })

useLeaveGuard(() => dirty.value, t.devBuilder.leave)
watch(() => [props.doctype, props.organization], () => void load())
onMounted(() => {
  void loadGrantable()
  void load()
})
</script>

<template>
  <div class="desk-page fb-page">
    <div class="desk-page-head">
      <h1 data-testid="dev-title">{{ isOrganization ? (isNew ? t.devBuilder.organizationTitleNew : t.devBuilder.organizationTitle(doctype!)) : (isNew ? t.devBuilder.titleNew : t.devBuilder.title(doctype!)) }}</h1>
      <span class="desk-spacer" />
      <template v-if="!failure && !loading">
        <RouterLink v-if="isOrganization" class="desk-button-link" :to="{ name: 'tenant-doctypes' }" data-testid="custom-doctype-back">{{ t.devBuilder.organizationList }}</RouterLink>
        <Button :label="t.devBuilder.check" icon="pi pi-check-circle" severity="secondary" outlined size="small" :loading="checking" data-testid="dev-check" @click="check" />
        <Button v-if="isOrganization" :label="t.devBuilder.organizationSave" icon="pi pi-save" size="small" :disabled="problems.length > 0 || !dirty" :loading="saving || checking" data-testid="custom-doctype-save" @click="saveOrganization" />
        <Button v-else :label="t.devBuilder.download" icon="pi pi-download" size="small" :disabled="problems.length > 0" data-testid="dev-download" @click="download" />
      </template>
    </div>

    <Message v-if="failure" severity="info" class="banner-error" data-testid="dev-error">{{ failure }}</Message>
    <template v-else-if="!loading">
      <p class="desk-muted wf-hint">{{ isOrganization ? t.devBuilder.organizationHint : t.devBuilder.hint }}</p>
      <Message v-if="owner && !isOrganization" severity="secondary" class="banner-error">{{ t.devBuilder.ownedBy(owner) }}</Message>
      <Message v-for="p in problems" :key="p" severity="warn" class="banner-error">{{ p }}</Message>

      <div class="fb-body">
        <aside
          class="fb-palette"
          :class="{ 'fb-drop': overPalette }"
          :aria-label="t.formBuilder.palette"
          data-testid="fb-palette"
          @dragover="$event.dataTransfer?.types.includes(DRAG_FIELD) && ($event.preventDefault(), (overPalette = true))"
          @dragleave="overPalette = false"
          @drop="dropOnPalette"
        >
          <Button :label="t.devBuilder.typeSettings" icon="pi pi-cog" text size="small" class="fb-type-button" :class="{ 'fb-type-active': selected?.kind === 'type' }" data-testid="dev-type-settings" @click="selected = { kind: 'type' }" />
          <h2 class="fb-side-title">{{ t.devBuilder.addField }}</h2>
          <div v-for="g in FIELD_GROUPS" :key="g.label" class="fb-group">
            <span class="fb-group-label">{{ g.label }}</span>
            <div class="fb-type-grid">
              <button v-for="type in g.types" :key="type" type="button" class="fb-type" :data-testid="`dev-add-${type}`" @click="newField(type)">{{ type }}</button>
            </div>
          </div>
          <template v-if="unplaced.length">
            <h2 class="fb-side-title">{{ t.formBuilder.unplacedTitle }}</h2>
            <div class="fb-stack">
              <FieldCard v-for="name in unplaced" :key="name" v-bind="display(name)" :name="name" :selected="selected?.kind === 'field' && selected.name === name" draggable @choose="selected = { kind: 'field', name: $event }" />
            </div>
          </template>
        </aside>

        <FormCanvas v-if="def.istable !== true" v-model:board="board" v-model:selected="canvasSelected" v-model:active-tab="activeTab" :display="display" can-edit />
        <p v-else class="fb-canvas-empty desk-muted" data-testid="dev-istable-canvas">{{ t.devBuilder.istableCanvas }}</p>

        <aside class="fb-props" :aria-label="t.workflowBuilder.properties" data-testid="fb-panel">
          <DevFieldPanel
            v-if="chosenField"
            :key="chosenField.fieldname"
            :field="chosenField"
            :siblings="fieldNames.filter((n) => n !== chosenField!.fieldname)"
            :doctypes="doctypes"
            :child-types="childTypes"
            :istable="def.istable === true"
            :is-placed="!!locate(board, chosenField.fieldname)"
            @patch="patch"
            @retype="retype"
            @rename="rename"
            @remove="remove"
            @nudge="onNudge"
            @place="place"
            @unplace="board = unplace(board, chosenField!.fieldname)"
          />
          <SectionPanel
            v-else-if="selected?.kind === 'section'"
            v-model:board="board"
            v-model:selected="canvasSelected"
            :tab="selected.tab"
            :section="selected.section"
            can-edit
          />
          <div v-else class="fb-panel-body" data-testid="dev-type-panel">
            <p class="wf-kicker">{{ t.devBuilder.typeKicker }}</p>
            <h2 class="wf-panel-title">{{ def.label || def.name || t.devBuilder.titleNew }}</h2>
            <details class="fb-fold" open>
              <summary class="fb-fold-title">{{ t.devBuilder.general }}</summary>
              <label class="wf-field" for="dev-type-name">
                <span>{{ t.devBuilder.typeName }}</span>
                <InputText id="dev-type-name" :model-value="def.name" :readonly="isOrganization && !isNew" size="small" placeholder="Stock Entry" data-testid="dev-type-name" @update:model-value="setType('name', $event ?? '')" />
                <span class="desk-muted wf-help">{{ t.devBuilder.typeNameHint(yamlFileName(def)) }}</span>
              </label>
              <label class="wf-field" for="dev-type-label">
                <span>{{ t.addedFields.label }}</span>
                <InputText id="dev-type-label" :model-value="def.label ?? ''" size="small" data-testid="dev-type-label" @update:model-value="setType('label', $event ?? '')" />
              </label>
              <label v-if="!def.istable && !isOrganization" class="wf-field" for="dev-type-module">
                <span>{{ t.devBuilder.module }}</span>
                <InputText id="dev-type-module" :model-value="def.module ?? ''" size="small" placeholder="stock" data-testid="dev-type-module" @update:model-value="setType('module', $event ?? '')" />
                <span class="desk-muted wf-help">{{ t.devBuilder.moduleHint }}</span>
              </label>
              <label v-if="!def.istable" class="wf-field" for="dev-type-icon">
                <span>{{ t.devBuilder.icon }}</span>
                <InputText id="dev-type-icon" :model-value="def.icon ?? ''" size="small" placeholder="box" @update:model-value="setType('icon', $event ?? '')" />
              </label>
            </details>
            <details v-if="!def.istable && !def.single" class="fb-fold" open>
              <summary class="fb-fold-title">{{ t.devBuilder.namingLabel }}</summary>
              <label class="wf-field" for="dev-naming">
                <span>{{ t.devBuilder.namingLabel }}</span>
                <Select input-id="dev-naming" :model-value="namingKind" :options="NAMINGS" option-label="label" option-value="value" size="small" data-testid="dev-naming" @update:model-value="setNaming($event)" />
              </label>
              <label v-if="namingKind === 'series'" class="wf-field" for="dev-series">
                <span>{{ t.devBuilder.series }}</span>
                <InputText id="dev-series" :model-value="(def.naming as { series: string }).series" size="small" @update:model-value="def = { ...def, naming: { series: $event ?? '' } }" />
              </label>
              <label v-if="namingKind === 'field'" class="wf-field" for="dev-naming-field">
                <span>{{ t.devBuilder.namingField }}</span>
                <Select input-id="dev-naming-field" :model-value="(def.naming as { field: string }).field" :options="fieldNames" size="small" @update:model-value="def = { ...def, naming: { field: $event } }" />
              </label>
              <label class="wf-field" for="dev-title-field">
                <span>{{ t.devBuilder.titleField }}</span>
                <Select input-id="dev-title-field" :model-value="def.title_field ?? null" :options="fieldNames" show-clear size="small" @update:model-value="setType('title_field', $event)" />
              </label>
            </details>
            <details class="fb-fold" open>
              <summary class="fb-fold-title">{{ t.devBuilder.behaviour }}</summary>
              <label v-for="flag in (['istable', 'submittable', 'single', 'allow_rename'] as const)" :key="flag" class="wf-check">
                <Checkbox
                  :model-value="def[flag] === true"
                  binary
                  :input-id="`dev-type-${flag}`"
                  :data-testid="`dev-type-${flag}`"
                  :disabled="flag === 'submittable' && (def.istable === true || def.single === true) || flag === 'single' && def.istable === true"
                  @update:model-value="setFlag(flag, $event === true)"
                />
                <span>{{ t.devBuilder.flags[flag] }}</span>
              </label>
              <label class="wf-check">
                <Checkbox :model-value="def.track_changes !== false" binary input-id="dev-type-track" @update:model-value="setType('track_changes', $event === true ? undefined : false)" />
                <span>{{ t.devBuilder.flags.track_changes }}</span>
              </label>
            </details>
            <details v-if="isOrganization && !def.istable" class="fb-fold">
              <summary class="fb-fold-title">{{ t.devBuilder.perms.title }}</summary>
              <p class="desk-muted wf-help">{{ t.devBuilder.perms.hint }}</p>
              <div v-for="action in permActions" :key="action" class="dev-perm" :data-testid="`dev-perm-${action}`">
                <div class="dev-perm-head">
                  <span class="dev-perm-label">{{ t.devBuilder.perms.actions[action] }}</span>
                  <Select
                    :model-value="modeOf(action)"
                    :options="PERM_MODES"
                    option-label="label"
                    option-value="value"
                    size="small"
                    :aria-label="t.devBuilder.perms.actions[action]"
                    :data-testid="`dev-perm-mode-${action}`"
                    @update:model-value="setPermMode(action, String($event))"
                  />
                </div>
                <template v-if="modeOf(action) === 'custom'">
                  <div v-for="(row, i) in rowsOf(action)" :key="i" class="dev-perm-row">
                    <Select
                      :model-value="row.grant"
                      :options="grantOptions"
                      option-label="label"
                      option-value="value"
                      filter
                      size="small"
                      :aria-label="`${t.devBuilder.perms.actions[action]} ${i + 1}`"
                      :data-testid="`dev-perm-grant-${action}-${i}`"
                      @update:model-value="patchPermRow(action, i, { grant: String($event) })"
                    />
                    <label class="dev-perm-own">
                      <Checkbox :model-value="row.if_owner" binary :input-id="`dev-perm-own-${action}-${i}`" :data-testid="`dev-perm-own-${action}-${i}`" @update:model-value="patchPermRow(action, i, { if_owner: $event === true })" />
                      <span>{{ t.devBuilder.perms.ownOnly }}</span>
                    </label>
                    <Button icon="pi pi-times" text rounded severity="secondary" size="small" :aria-label="t.devBuilder.perms.remove" :data-testid="`dev-perm-remove-${action}-${i}`" @click="removePermRow(action, i)" />
                  </div>
                  <Button :label="t.devBuilder.perms.addGrant" icon="pi pi-plus" text size="small" :data-testid="`dev-perm-add-${action}`" @click="addPermRow(action)" />
                </template>
              </div>
            </details>
          </div>
        </aside>
      </div>

      <!-- Le verdict du serveur : ce qu'il refuse, ligne par ligne ; ou le YAML et les grants à déclarer. -->
      <section v-if="verdict" class="fb-verdict" aria-live="polite" data-testid="dev-verdict">
        <template v-if="verdict.ok">
          <Message severity="success" class="banner-error" data-testid="dev-ok">{{ isOrganization ? t.devBuilder.organizationChecked : t.devBuilder.valid(yamlFileName(def)) }}</Message>
          <p class="desk-muted">{{ t.devBuilder.grants }} <code v-for="g in verdict.grants" :key="g" class="fb-grant">{{ g }}</code></p>
          <pre v-if="verdict.yaml" class="fb-yaml" data-testid="dev-yaml">{{ verdict.yaml }}</pre>
        </template>
        <template v-else>
          <Message severity="error" class="banner-error" data-testid="dev-refused">{{ verdict.message }}</Message>
          <ul class="fb-refusals">
            <li v-for="(line, i) in verdict.lines" :key="i">{{ line }}</li>
          </ul>
        </template>
      </section>
    </template>
  </div>
</template>
