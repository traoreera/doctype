<script setup lang="ts">
import Button from 'primevue/button'
import InputText from 'primevue/inputtext'
import { computed, watch } from 'vue'
import { useRouter } from 'vue-router'
import FieldControl from '@/components/FieldControl.vue'
import FileThumb from '@/components/FileThumb.vue'
import FormTabs from '@/components/FormTabs.vue'
import CollabPanel from '@/components/collab/CollabPanel.vue'
import ConnectionsPanel from '@/components/ConnectionsPanel.vue'
import HistoryPanel from '@/components/HistoryPanel.vue'
import MessageDialog from '@/components/MessageDialog.vue'
import PrintDialog from '@/components/PrintDialog.vue'
import TableField from '@/components/TableField.vue'
import TagBar from '@/components/tags/TagBar.vue'
import ExtensionSlot from '@/extensions/ExtensionSlot.vue'
import { t } from '@/i18n'
import { childOf, resolveLinkFilters, type Row } from '@/lib/form'
import { actionLabel, formatTimestamp, relativeTime } from '@/lib/format'
import { piIcon } from '@/lib/icons'
import { lazyView } from '@/lib/lazyview'
import { pickerTarget } from '@/lib/pickers'
import { supportsTags } from '@/lib/tags'
import type { DocRecord } from '@/lib/types'
import { useUsers } from '@/stores/users'
import FormBanners from './form/FormBanners.vue'
import FormMenus from './form/FormMenus.vue'
import FormStatus from './form/FormStatus.vue'
import RenameDialog from './form/RenameDialog.vue'
import RuleEmailNote from './form/RuleEmailNote.vue'
import { useCreateFrom } from './form/useCreateFrom'
import { useFormEditing } from './form/useFormEditing'
import { useFormErrors } from './form/useFormErrors'
import { useFormExtensions } from './form/useFormExtensions'
import { useFormLayout } from './form/useFormLayout'
import { useFormLoading } from './form/useFormLoading'
import { useFormRights } from './form/useFormRights'
import { useFormSave } from './form/useFormSave'
import { useFormState } from './form/useFormState'
import { useLiveRecord } from './form/useLiveRecord'
import { useMoreMenu } from './form/useMoreMenu'
import { useRename } from './form/useRename'
import { useSubmission } from './form/useSubmission'
import { useUnsavedGuard } from './form/useUnsavedGuard'
import { useWorkflow } from './form/useWorkflow'

const RuleTry = lazyView(() => import('./form/RuleTry.vue'))

/** La fiche d'un document : ce fichier en est le PLAN (qui tient quoi, et le gabarit) ; chaque sujet vit dans `form/`. */
const props = defineProps<{
  doctype: string
  name: string | null
  /** Dans une autre page (les Paramètres) : pas de flèche de retour, pas de suppression, pas de trace dans les récents, pas de redirection. */
  embedded?: boolean
}>()
const emit = defineEmits<{ dirty: [value: boolean]; saved: [record: DocRecord] }>()

const router = useRouter()
const users = useUsers()
const formId = `f${Math.random().toString(36).slice(2, 8)}`
const panelId = `${formId}-panel`

// L'ordre de ces appels est celui dans lequel leurs `watch` réagissent à un même changement : le chargement vient après ceux qui
// suivent le document chargé.
const page = useFormState(props)
const { meta, record, values, saved, loading, saving, loadError, banner, changedElsewhere, errors, unfinished, collapsed, pickedTab, newName, copiedFrom, mappedFrom, isNew, original, touched } = page
watch(touched, (v) => emit('dirty', v))
const rights = useFormRights(page)
const { states, frozen, editableAfterSubmit, writable, canPrint, submittable } = rights
const layout = useFormLayout(page, rights)
const { fieldOf, sections, tabs, currentTab, tabErrors } = layout
const { flow, flowState, confirmFlow } = useWorkflow(page)
const { createItems } = useCreateFrom(page)
const { unitFor, dynamicTarget, edit, editCell } = useFormEditing(page, layout)
const loader = useFormLoading(page)
const formErrors = useFormErrors(page, layout, formId)
const { errorLines, focusField, showUnfinished } = formErrors
const { save } = useFormSave(page, rights, formErrors, loader, (rec) => emit('saved', rec))
const { transitions, confirmTransition, amend } = useSubmission(page, formErrors, loader)
const extensions = useFormExtensions(page, loader)
const { extPrimary, extPanels, runExtension } = extensions
const { reloadElsewhere } = useLiveRecord(page, loader)
const renaming = useRename(page)
const { moreItems, printing, canNotify, notifying } = useMoreMenu(page, rights, extensions, renaming.open)
useUnsavedGuard(page, save)

const label = computed(() => meta.value?.label ?? props.doctype)
const heading = computed(() => {
  if (isNew.value) return t.form.newTitle(label.value)
  if (meta.value?.single) return label.value // un réglage s'intitule comme son type, pas par un identifiant
  const tf = meta.value?.title_field
  const v = tf ? saved.value?.[tf] : undefined
  return typeof v === 'string' && v ? v : (record.value?.name ?? '')
})
/** `naming: prompt` : à la création, l'utilisateur donne lui-même le nom du document. */
const isPrompt = computed(() => meta.value?.naming === 'prompt')
const frozenNotice = computed(() => (frozen.value && submittable.value ? (editableAfterSubmit.value ? t.form.frozenEditable : t.form.frozen) : null))
</script>

<template>
  <div :class="embedded ? 'form-embedded' : 'desk-page'">
    <div v-if="loading && !meta" class="desk-muted" data-testid="form-loading">{{ t.loading }}</div>

    <div v-else-if="loadError" class="desk-card" style="padding: 2rem; text-align: center" data-testid="form-error">
      <h1>{{ loadError.title }}</h1>
      <p class="desk-muted">{{ loadError.detail }}</p>
      <RouterLink v-if="!embedded" :to="{ name: 'list', params: { doctype } }"><Button :label="label" severity="secondary" /></RouterLink>
    </div>

    <template v-else-if="meta">
      <div class="desk-page-head">
        <Button v-if="!embedded" icon="pi pi-arrow-left" text severity="secondary" size="small" :aria-label="label" @click="router.push({ name: 'list', params: { doctype } })" />
        <FileThumb v-if="meta.image_field && saved?.[meta.image_field]" :id="saved[meta.image_field]" :size="44" round :alt="heading" />
        <h1 data-testid="form-title">{{ heading }}</h1>
        <FormStatus :meta="meta" :record="record" :unsaved="isNew || touched" :flow-state="flowState" :submittable="submittable" :writable="writable" />
        <span class="desk-spacer" />
        <Button
          v-if="transitions.submit"
          :label="t.form.submit"
          icon="pi pi-send"
          size="small"
          :loading="saving"
          :disabled="touched"
          :title="touched ? t.form.saveFirst : undefined"
          data-testid="submit"
          @click="confirmTransition('submit')"
        />
        <Button
          v-for="a in flow?.transitions ?? []"
          :key="a.action"
          :label="actionLabel(meta, a.action)"
          :icon="a.docstatus === 2 ? 'pi pi-ban' : a.docstatus === 1 ? 'pi pi-check' : 'pi pi-send'"
          :severity="a.docstatus === 2 ? 'danger' : undefined"
          :outlined="a.docstatus === 2"
          size="small"
          :loading="saving"
          :disabled="touched"
          :title="touched ? t.form.saveFirst : a.description"
          :data-testid="`flow-${a.action}`"
          @click="confirmFlow(a)"
        />
        <Button v-if="transitions.cancel" :label="t.form.cancelDocument" icon="pi pi-ban" severity="danger" outlined size="small" :loading="saving" data-testid="cancel-doc" @click="confirmTransition('cancel')" />
        <Button v-if="transitions.amend" :label="t.form.amend" icon="pi pi-copy" size="small" :loading="saving" data-testid="amend" @click="amend" />
        <Button
          v-for="a in extPrimary"
          :key="`${a.extension}:${a.label}`"
          :label="a.label"
          :icon="piIcon(a.icon, 'bolt')"
          :severity="a.danger ? 'danger' : 'secondary'"
          outlined
          size="small"
          :data-testid="`ext-action-${a.extension}-${a.label}`"
          @click="runExtension(a)"
        />
        <FormMenus :create-items="createItems" :more-items="moreItems" />
        <Button v-if="writable" :label="t.save" icon="pi pi-check" size="small" :loading="saving" :disabled="!isNew && !touched" :title="t.form.saveShortcut" data-testid="save" @click="save" />
      </div>
      <!-- Les étiquettes d'un document enregistré (ni réglage, ni type virtuel) : elles se posent tout de suite, sans « Enregistrer ». -->
      <TagBar v-if="record && record.doctype === doctype && record.version > 0 && supportsTags(meta) && !embedded" :doctype="doctype" :name="record.name" />

      <FormBanners
        :banner="banner"
        :error-lines="errorLines"
        :changed-elsewhere="changedElsewhere"
        :frozen-notice="frozenNotice"
        :copied-from="copiedFrom"
        :mapped-from="mappedFrom"
        @focus="focusField"
        @reload="reloadElsewhere"
      />

      <form @submit.prevent="save">
        <!-- `naming: prompt` : le nom du document se choisit à la création (il sert d'identifiant dans les liens). -->
        <section v-if="isNew && isPrompt" class="desk-card form-section" data-section="name">
          <div class="form-columns" style="--cols: 1">
            <div class="form-field" data-field="name">
              <label :for="`${formId}-name`">{{ t.form.nameLabel }}<span class="req" aria-hidden="true">*</span></label>
              <InputText :id="`${formId}-name`" v-model="newName" :invalid="!!errors.name" maxlength="140" autocomplete="off" fluid data-testid="new-name" @update:model-value="delete errors.name" />
              <span v-if="errors.name" class="error" role="alert" data-testid="error-name">{{ errors.name }}</span>
              <span v-else class="hint">{{ t.form.nameHint }}</span>
            </div>
          </div>
        </section>
        <FormTabs v-if="tabs.length" :tabs="tabs" :current="currentTab" :errors="tabErrors" :id-prefix="formId" :panel-id="panelId" @select="pickedTab = $event" />
        <div
          :id="panelId"
          :role="tabs.length ? 'tabpanel' : undefined"
          :aria-labelledby="tabs.length && currentTab ? `${formId}-tab-${tabs.indexOf(currentTab)}` : undefined"
          :data-tab="currentTab ?? undefined"
        >
        <!-- Tous les champs restent montés : l'onglet ne fait que MONTRER ses sections (la saisie, la validation et le focus n'en dépendent pas). -->
        <section v-for="x in sections" v-show="!tabs.length || x.s.tab === currentTab" :key="x.index" class="desk-card form-section" :data-section="x.s.section ?? ''" :data-tab="x.s.tab ?? undefined">
          <header
            v-if="x.s.section"
            :class="{ collapsible: x.s.collapsible }"
            :tabindex="x.s.collapsible ? 0 : undefined"
            :role="x.s.collapsible ? 'button' : undefined"
            :aria-expanded="x.s.collapsible ? !collapsed[x.index] : undefined"
            @click="x.s.collapsible && (collapsed[x.index] = !collapsed[x.index])"
            @keydown.enter="x.s.collapsible && (collapsed[x.index] = !collapsed[x.index])"
          >
            <i v-if="x.s.collapsible" :class="['pi', collapsed[x.index] ? 'pi-chevron-right' : 'pi-chevron-down']" />
            {{ x.s.section }}
          </header>
          <div v-show="!collapsed[x.index]" class="form-columns" :style="{ '--cols': x.cols.length }">
            <div v-for="(col, i) in x.cols" :key="i" :class="{ 'auto-cols': x.auto }">
              <template v-for="n in col" :key="n">
                <TableField
                  v-if="fieldOf(n)?.fieldtype === 'Table' && states[n] && childOf(meta, fieldOf(n)!)"
                  :field="fieldOf(n)!"
                  :child="childOf(meta, fieldOf(n)!)!"
                  :model-value="(values[n] as Row[])"
                  :required="states[n]!.required"
                  :read-only="!writable || states[n]!.readOnly"
                  :errors="errors"
                  :parent-values="values"
                  :original="original"
                  :parent-fields="meta.fields"
                  :doctype="doctype"
                  :form-id="formId"
                  @update:model-value="edit(n, $event)"
                  @cell="(i, col, v) => editCell(n, i, col, v)"
                />
                <FieldControl
                  v-else-if="fieldOf(n) && fieldOf(n)!.fieldtype !== 'Table' && states[n]"
                  :field="fieldOf(n)!"
                  :model-value="values[n]"
                  :required="states[n]!.required"
                  :read-only="!writable || states[n]!.readOnly"
                  :error="errors[n]"
                  :unit="unitFor(fieldOf(n)!)"
                  :dynamic-target="dynamicTarget(fieldOf(n)!)"
                  :link-filters="resolveLinkFilters(fieldOf(n)!, values)"
                  :picker-target="pickerTarget(fieldOf(n)!, values)"
                  :form-id="formId"
                  :doctype="doctype"
                  @update:model-value="edit(n, $event)"
                />
                <RuleEmailNote v-if="doctype === 'Notification Rule' && n === 'channel' && states[n]" :channel="values[n]" />
              </template>
            </div>
          </div>
        </section>
        </div>
        <button type="submit" hidden tabindex="-1" aria-hidden="true" />
      </form>

      <!-- Une règle de notification s'essaie avec ce qui est à l'écran, enregistrée ou non. -->
      <RuleTry v-if="doctype === 'Notification Rule' && writable && !embedded" :meta="meta" :values="values" :unfinished="unfinished" @unfinished="showUnfinished" />

      <!-- D28 : les panneaux que des extensions ajoutent à la fiche, chacun isolé (une erreur n'atteint pas la page). -->
      <section v-for="p in extPanels" :key="`${p.extension}:${p.title ?? ''}:${record!.name}`" class="desk-card form-section ext-panel" :data-extension="p.extension" data-testid="ext-panel">
        <header v-if="p.title">{{ p.title }}</header>
        <ExtensionSlot :extension="p.extension" :component="p.component" :props="{ doctype, name: record!.name, record, meta }" />
      </section>

      <!-- Ce qui cite ce document : seulement un document enregistré qui n'est pas un réglage. (Sa propre chaîne `v-if` : il ne doit jamais faire taire l'activité ci-dessous.) -->
      <ConnectionsPanel v-if="record && record.doctype === doctype && record.version > 0 && !meta.single && !embedded" :doctype="doctype" :name="record.name" :version="record.version" />

      <p v-if="record && record.version === 0" class="desk-muted" data-testid="single-unsaved">{{ t.settings.notSaved }}</p>
      <!-- Un document ordinaire : son activité (commentaires + modifications), ses assignations et ses pièces jointes. Un réglage (document unique) garde l'historique seul. -->
      <CollabPanel v-else-if="record && record.doctype === doctype && !meta.single" :meta="meta" :doctype="doctype" :name="record.name" :version="record.version" />
      <HistoryPanel v-else-if="record && meta.track_changes !== false" :meta="meta" :doctype="doctype" :name="record.name" :version="record.version" />

      <!-- Imprimer : l'aperçu du document et, si le serveur a le moteur, son PDF (process/impression.md §7). -->
      <PrintDialog v-if="record && canPrint" v-model:visible="printing" :doctype="doctype" :name="record.name" :label="`${meta.label || doctype} ${record.name}`" />

      <RenameDialog :form-id="formId" :renaming="renaming" />

      <!-- Prévenir quelqu'un de ce document : une fenêtre par document, une saisie ne passe pas d'une fiche à l'autre. -->
      <MessageDialog v-if="record && canNotify" :key="`${doctype}/${record.name}`" v-model:visible="notifying" :doctype="doctype" :name="record.name" :about="`${label} ${record.name}`" />

      <p v-if="record" class="desk-muted" style="font-size: 0.8rem" data-testid="form-footer">
        <template v-if="record.amended_from">
          {{ t.form.amendedFrom }}
          <RouterLink :to="{ name: 'form', params: { doctype, name: record.amended_from } }" data-testid="amended-from">{{ record.amended_from }}</RouterLink> ·
        </template>
        {{ t.form.createdBy(users.label(record.owner)) }} ·
        <span :title="formatTimestamp(record.modified)">{{ t.form.modifiedAt(relativeTime(record.modified), record.version) }}</span>
      </p>
    </template>
  </div>
</template>
