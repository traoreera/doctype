<script setup lang="ts">
import Button from 'primevue/button'
import { ref } from 'vue'
import type BlockEditorType from '@/components/BlockEditor.vue'
import { t } from '@/i18n'
import { lazyView } from '@/lib/lazyview'
import { useServices } from '@/lib/services'
import type { DocTypeMeta, LayoutScope } from '@/lib/types'

// L'éditeur de blocs ne se charge que si l'on ouvre le tableau de bord : une liste s'ouvre le plus souvent en Liste.
const BlockEditor = lazyView(() => import('@/components/BlockEditor.vue'))

/**
 * Le tableau de bord du type, et sa personnalisation : le serveur valide, puis on relit la définition (qui porte le nouveau tableau). Quitter
 * le tableau (autre vue, autre type) démonte ce composant, et le brouillon s'en va avec lui.
 */
const props = defineProps<{ doctype: string; meta: DocTypeMeta; refresh: () => Promise<void> }>()

const { api } = useServices()
const editing = ref(false)
const editor = ref<InstanceType<typeof BlockEditorType> | null>(null)

async function save(blocks: unknown[], scope: LayoutScope): Promise<void> {
  await api.saveDashboardOverride(props.doctype, { blocks }, scope)
  await props.refresh()
}
async function reset(scope: LayoutScope): Promise<void> {
  await api.removeDashboardOverride(props.doctype, scope)
  await props.refresh()
}
</script>

<template>
  <div data-testid="doctype-dashboard">
    <div v-if="!editing" class="dash-tools">
      <Button :label="t.editor.start" icon="pi pi-pencil" severity="secondary" text size="small" data-testid="dashboard-edit" :disabled="!editor" @click="editor?.start()" />
    </div>
    <BlockEditor ref="editor" v-model:editing="editing" :blocks="meta.views?.dashboard ?? []" :doctype="doctype" :layer="meta.views?.dashboard_layer" :shareable="meta.views?.dashboard_shareable" :save="save" :reset="reset" />
  </div>
</template>
