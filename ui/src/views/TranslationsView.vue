<script setup lang="ts">
import Button from 'primevue/button'
import Dialog from 'primevue/dialog'
import InputText from 'primevue/inputtext'
import Select from 'primevue/select'
import { computed, onMounted, ref, watch } from 'vue'
import { useLeaveGuard } from '@/composables/useLeaveGuard'
import { useNotify } from '@/composables/useNotify'
import { LANGUAGES, t } from '@/i18n'
import type { TranslationCatalog } from '@/lib/types'
import { useHost } from '@/lib/host'
import { useServices } from '@/lib/services'
import { parseTranslationCsv, translationCsv } from '@/lib/translationscsv'

type Section = 'messages' | 'context'
const { api } = useServices()
const host = useHost()
const notify = useNotify()
const language = ref<string>(LANGUAGES[0] ?? 'fr')
const inherited = ref<TranslationCatalog>({ messages: {}, context: {} })
const organization = ref<TranslationCatalog>({ messages: {}, context: {} })
const initial = ref('')
const search = ref('')
const loading = ref(true)
const saving = ref(false)
const failure = ref('')
const addOpen = ref(false)
const addSection = ref<Section>('messages')
const addDoctype = ref('')
const addSource = ref('')
const addValue = ref('')
const fileInput = ref<HTMLInputElement | null>(null)
const languageOptions = LANGUAGES.map((value) => ({ value, label: t.settings.languages[value] ?? value }))

const dirty = computed(() => JSON.stringify(organization.value) !== initial.value)
const visibleKeys = (section: Section) =>
  [...new Set([...Object.keys(inherited.value[section]), ...Object.keys(organization.value[section])])]
    .filter((key) => `${key} ${organization.value[section][key] ?? inherited.value[section][key] ?? ''}`.toLocaleLowerCase().includes(search.value.trim().toLocaleLowerCase()))
    .sort((a, b) => a.localeCompare(b, language.value))

function normalized(catalog: TranslationCatalog): TranslationCatalog {
  return { messages: { ...catalog.messages }, context: { ...catalog.context } }
}

async function load(): Promise<void> {
  loading.value = true
  failure.value = ''
  try {
    const result = await api.tenantTranslations(language.value)
    inherited.value = normalized(result.inherited)
    organization.value = normalized(result.organization)
    initial.value = JSON.stringify(organization.value)
  } catch (error) {
    failure.value = String(error instanceof Error ? error.message : error)
  } finally {
    loading.value = false
  }
}

function setValue(section: Section, key: string, value: string): void {
  const updated = { ...organization.value[section] }
  if (value.trim()) updated[key] = value
  else delete updated[key]
  organization.value = { ...organization.value, [section]: updated }
}

async function save(): Promise<void> {
  if (!dirty.value) return
  saving.value = true
  failure.value = ''
  try {
    if (!Object.keys(organization.value.messages).length && !Object.keys(organization.value.context).length) {
      await api.deleteTenantTranslations(language.value)
      inherited.value = normalized((await api.tenantTranslations(language.value)).inherited)
    } else {
      const result = await api.saveTenantTranslations(language.value, organization.value)
      inherited.value = normalized(result.inherited)
      organization.value = normalized(result.organization)
    }
    initial.value = JSON.stringify(organization.value)
    notify.success(t.translations.saved)
  } catch (error) {
    failure.value = String(error instanceof Error ? error.message : error)
  } finally {
    saving.value = false
  }
}

function exportCsv(): void {
  const filename = `translations-${language.value}.csv`
  void host.saveText(filename, translationCsv(organization.value))
}

async function importCsv(event: Event): Promise<void> {
  const input = event.target as HTMLInputElement
  const file = input.files?.[0]
  if (!file) return
  try {
    organization.value = parseTranslationCsv(await file.arrayBuffer())
    failure.value = ''
  } catch (error) {
    failure.value = error instanceof Error ? error.message : t.translations.invalidCsv
  } finally {
    input.value = ''
  }
}

function openAdd(section: Section): void {
  addSection.value = section
  addDoctype.value = ''
  addSource.value = ''
  addValue.value = ''
  addOpen.value = true
}

function addEntry(): void {
  const source = addSource.value.trim()
  const key = addSection.value === 'context' ? `${addDoctype.value.trim()}|${source}` : source
  if (!source || !addValue.value.trim() || (addSection.value === 'context' && !addDoctype.value.trim())) {
    failure.value = t.translations.required
    return
  }
  if (key in inherited.value[addSection.value] || key in organization.value[addSection.value]) {
    failure.value = t.translations.alreadyExists
    return
  }
  organization.value = { ...organization.value, [addSection.value]: { ...organization.value[addSection.value], [key]: addValue.value } }
  failure.value = ''
  addOpen.value = false
}

watch(language, () => void load())
useLeaveGuard(() => dirty.value, t.form.unsaved, { sending: () => saving.value })
onMounted(load)
</script>

<template>
  <div class="translations-view" data-testid="translations-view">
    <div class="translation-toolbar">
      <Select v-model="language" :options="languageOptions" option-label="label" option-value="value" :aria-label="t.translations.language" :disabled="dirty || saving" data-testid="translations-language" />
      <InputText v-model="search" :placeholder="t.translations.search" :aria-label="t.translations.search" data-testid="translations-search" />
      <span class="desk-spacer" />
      <input ref="fileInput" type="file" accept="text/csv,.csv" class="visually-hidden" data-testid="translations-file" @change="importCsv" />
      <Button :label="t.translations.import" icon="pi pi-upload" severity="secondary" outlined data-testid="translations-import" @click="fileInput?.click()" />
      <Button :label="t.translations.export" icon="pi pi-download" severity="secondary" outlined data-testid="translations-export" @click="exportCsv" />
      <Button :label="t.translations.reset" icon="pi pi-refresh" severity="secondary" text :disabled="!Object.keys(organization.messages).length && !Object.keys(organization.context).length" data-testid="translations-reset" @click="organization = { messages: {}, context: {} }" />
      <Button :label="t.save" icon="pi pi-save" :loading="saving" :disabled="!dirty" data-testid="translations-save" @click="save" />
    </div>
    <Message v-if="failure" severity="error" data-testid="translations-error">{{ failure }}</Message>
    <div v-if="loading" class="desk-card" aria-busy="true">{{ t.loading }}</div>
    <template v-else>
      <section v-for="section in (['messages', 'context'] as const)" :key="section" class="translation-section" :data-testid="`translation-${section}`">
        <div class="translation-section-head">
          <div>
            <h2>{{ section === 'messages' ? t.translations.messages : t.translations.context }}</h2>
            <p class="desk-muted">{{ section === 'messages' ? t.translations.messagesHint : t.translations.contextHint }}</p>
          </div>
          <Button :label="t.translations.add" icon="pi pi-plus" severity="secondary" outlined :data-testid="`translations-add-${section}`" @click="openAdd(section)" />
        </div>
        <div v-if="!visibleKeys(section).length" class="desk-card translation-empty">{{ search ? t.translations.noMatches : t.translations.noEntries }}</div>
        <div v-else class="translation-table" role="table">
          <div class="translation-row translation-head" role="row">
            <span role="columnheader">{{ t.translations.source }}</span>
            <span role="columnheader">{{ t.translations.translation }}</span>
          </div>
          <div v-for="key in visibleKeys(section)" :key="key" class="translation-row" role="row" :data-testid="`translation-row-${section}-${key}`">
            <div class="translation-source" role="cell">{{ key }}</div>
            <div role="cell" class="translation-input">
              <InputText :model-value="organization[section][key] ?? ''" :placeholder="inherited[section][key] ?? ''" :aria-label="t.translations.valueFor(key)" :data-testid="`translation-input-${section}-${key}`" @update:model-value="setValue(section, key, String($event ?? ''))" />
              <small v-if="inherited[section][key]" class="desk-muted">{{ t.translations.inherited }} : {{ inherited[section][key] }}</small>
            </div>
          </div>
        </div>
      </section>
    </template>

    <Dialog v-model:visible="addOpen" modal :header="t.translations.addTitle" :style="{ width: 'min(34rem, 94vw)' }" data-testid="translations-add-dialog">
      <div class="translation-add-form">
        <label v-if="addSection === 'context'" class="wf-field">
          <span>{{ t.translations.doctype }}</span>
          <InputText v-model="addDoctype" data-testid="translations-add-doctype" />
        </label>
        <label class="wf-field">
          <span>{{ t.translations.source }}</span>
          <InputText v-model="addSource" data-testid="translations-add-source" />
        </label>
        <label class="wf-field">
          <span>{{ t.translations.translation }}</span>
          <InputText v-model="addValue" data-testid="translations-add-value" />
        </label>
      </div>
      <template #footer>
        <Button :label="t.cancel" text @click="addOpen = false" />
        <Button :label="t.translations.add" icon="pi pi-plus" data-testid="translations-add-confirm" @click="addEntry" />
      </template>
    </Dialog>
  </div>
</template>

<style scoped>
.translation-toolbar,
.translation-section-head {
  display: flex;
  align-items: center;
  gap: 0.6rem;
  flex-wrap: wrap;
}

.translation-toolbar {
  margin-bottom: 1rem;
}

.translation-toolbar > :deep(.p-inputtext) {
  min-width: min(16rem, 100%);
}

.translation-section {
  margin: 1.5rem 0;
}

.translation-section-head {
  justify-content: space-between;
  margin-bottom: 0.7rem;
}

.translation-section-head h2 {
  margin: 0;
  font-size: 1.1rem;
}

.translation-section-head p {
  margin: 0.2rem 0 0;
}

.translation-table {
  overflow: hidden;
  border: 1px solid var(--p-content-border-color);
  border-radius: var(--desk-radius);
  background: var(--p-content-background);
}

.translation-row {
  display: grid;
  grid-template-columns: minmax(12rem, 1fr) minmax(16rem, 1.5fr);
  gap: 0.7rem;
  padding: 0.55rem 0.7rem;
  border-top: 1px solid var(--p-content-border-color);
}

.translation-head {
  border-top: 0;
  background: var(--p-content-hover-background);
  font-weight: 600;
}

.translation-source {
  min-width: 0;
  overflow-wrap: anywhere;
  align-self: center;
}

.translation-input {
  display: grid;
  gap: 0.25rem;
  min-width: 0;
}

.translation-input :deep(.p-inputtext) {
  width: 100%;
}

.translation-empty {
  padding: 0.8rem;
}

.translation-add-form {
  display: grid;
  gap: 0.8rem;
}

.translation-add-form :deep(.p-inputtext) {
  width: 100%;
}

@media (max-width: 42rem) {
  .translation-row {
    grid-template-columns: 1fr;
    gap: 0.4rem;
  }
}
</style>