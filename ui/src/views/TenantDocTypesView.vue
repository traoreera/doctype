<script setup lang="ts">
import Button from 'primevue/button'
import Message from 'primevue/message'
import { useConfirm } from 'primevue/useconfirm'
import { onMounted, ref } from 'vue'
import { useNotify } from '@/composables/useNotify'
import { t } from '@/i18n'
import type { DevDefinition } from '@/lib/doctypebuilder'
import { useServices } from '@/lib/services'
import { useRouter } from 'vue-router'

const { api } = useServices()
const router = useRouter()
const confirm = useConfirm()
const notify = useNotify()
const items = ref<{ name: string; definition: DevDefinition }[]>([])
const loading = ref(true)
const failure = ref('')

async function load(): Promise<void> {
  loading.value = true
  failure.value = ''
  try {
    items.value = (await api.customDocTypes()).items
  } catch (error) {
    failure.value = String(error instanceof Error ? error.message : error)
  } finally {
    loading.value = false
  }
}

function edit(name: string): void {
  void router.push({ name: 'tenant-doctype', params: { doctype: name } })
}

function remove(name: string): void {
  confirm.require({
    header: t.devBuilder.organizationDeleteTitle,
    message: t.devBuilder.organizationDeleteConfirm(name),
    icon: 'pi pi-exclamation-triangle',
    acceptLabel: t.delete,
    rejectLabel: t.cancel,
    accept: async () => {
      try {
        await api.deleteCustomDocType(name)
        notify.success(t.devBuilder.organizationDeleted)
        await load()
      } catch (error) {
        notify.error(error)
      }
    },
  })
}

onMounted(load)
</script>

<template>
  <div class="desk-page" data-testid="custom-doctypes">
    <div class="desk-page-head">
      <h1 data-testid="custom-doctypes-title">{{ t.devBuilder.organizationList }}</h1>
      <span class="desk-spacer" />
      <Button :label="t.devBuilder.organizationNew" icon="pi pi-plus" data-testid="custom-doctype-new" @click="router.push({ name: 'tenant-doctype-new' })" />
    </div>
    <p class="desk-muted">{{ t.devBuilder.organizationHint }}</p>
    <Message v-if="failure" severity="error" data-testid="custom-doctypes-error">{{ failure }}</Message>
    <div v-else-if="loading" class="desk-card" aria-busy="true">{{ t.loading }}</div>
    <p v-else-if="!items.length" class="desk-card" data-testid="custom-doctypes-empty">{{ t.devBuilder.organizationNone }}</p>
    <ul v-else class="custom-doctype-list">
      <li v-for="item in items" :key="item.name" class="desk-card custom-doctype-item" :data-testid="`custom-doctype-${item.name}`">
        <div>
          <strong>{{ item.definition.label || item.name }}</strong>
          <div class="desk-muted">{{ item.name }}</div>
        </div>
        <span class="desk-spacer" />
        <Button :label="t.devBuilder.organizationEdit" icon="pi pi-pencil" severity="secondary" outlined data-testid="custom-doctype-edit" @click="edit(item.name)" />
        <Button :label="t.delete" icon="pi pi-trash" severity="danger" text :aria-label="t.devBuilder.organizationDelete(item.name)" :data-testid="`custom-doctype-delete-${item.name}`" @click="remove(item.name)" />
      </li>
    </ul>
  </div>
</template>

<style scoped>
.custom-doctype-list {
  display: grid;
  gap: 0.65rem;
  margin: 0;
  padding: 0;
  list-style: none;
}

.custom-doctype-item {
  display: flex;
  align-items: center;
  gap: 0.6rem;
  min-width: 0;
  padding: 0.75rem;
}

@media (max-width: 40rem) {
  .custom-doctype-item {
    flex-wrap: wrap;
  }

  .custom-doctype-item .desk-spacer {
    display: none;
  }
}
</style>