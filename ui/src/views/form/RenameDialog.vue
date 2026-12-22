<script setup lang="ts">
import Button from 'primevue/button'
import Dialog from 'primevue/dialog'
import InputText from 'primevue/inputtext'
import { t } from '@/i18n'
import type { Rename } from './useRename'

/**
 * Le dialogue « Renommer » : il montre et demande, `useRename` envoie. L'état arrive en un seul objet, dont les références ne sont lues
 * qu'ICI : taper un nom ne redessine pas la fiche entière derrière.
 */
const props = defineProps<{ formId: string; renaming: Rename }>()
const { visible, draft, busy, error, rename } = props.renaming
</script>

<template>
  <Dialog v-model:visible="visible" modal :header="t.form.renameTitle" :style="{ width: '28rem', maxWidth: '95vw' }" data-testid="rename-dialog">
    <div class="form-field">
      <label :for="`${formId}-rename`">{{ t.form.newName }}</label>
      <InputText :id="`${formId}-rename`" v-model="draft" :invalid="!!error" maxlength="140" autocomplete="off" fluid data-testid="rename-input" @keydown.enter.prevent="rename" />
      <span v-if="error" class="error" role="alert" data-testid="rename-error">{{ error }}</span>
      <span v-else class="hint">{{ t.form.renameHint }}</span>
    </div>
    <template #footer>
      <Button :label="t.cancel" severity="secondary" text @click="visible = false" />
      <Button :label="t.form.rename" icon="pi pi-check" :loading="busy" data-testid="rename-confirm" @click="rename" />
    </template>
  </Dialog>
</template>
