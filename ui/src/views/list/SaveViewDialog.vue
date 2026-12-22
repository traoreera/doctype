<script setup lang="ts">
import Button from 'primevue/button'
import Checkbox from 'primevue/checkbox'
import Dialog from 'primevue/dialog'
import InputText from 'primevue/inputtext'
import { t } from '@/i18n'
import type { SavedViews } from './useSavedViews'

/** Nommer la vue à enregistrer, et dire si elle s'ouvre d'elle-même. */
defineProps<{ saved: SavedViews }>()
</script>

<template>
  <Dialog
    v-model:visible="saved.showSave"
    :header="t.list.saveView"
    modal
    :draggable="false"
    :style="{ width: '24rem' }"
    data-testid="save-view-dialog"
  >
    <div class="desk-field">
      <label for="view-name">{{ t.list.viewName }}</label>
      <InputText id="view-name" v-model="saved.saveName" data-testid="view-name" autofocus @keyup.enter="saved.save" />
    </div>
    <label class="desk-inline">
      <Checkbox v-model="saved.saveDefault" binary data-testid="view-default" />
      <span>{{ t.list.viewDefault }}</span>
    </label>
    <template #footer>
      <Button :label="t.cancel" text severity="secondary" @click="saved.showSave = false" />
      <Button :label="t.save" :loading="saved.saveBusy" data-testid="save-view" @click="saved.save" />
    </template>
  </Dialog>
</template>
