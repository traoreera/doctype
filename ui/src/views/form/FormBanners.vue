<script setup lang="ts">
import Button from 'primevue/button'
import Message from 'primevue/message'
import { t } from '@/i18n'
import type { ErrorLine } from './useFormErrors'

/** Ce que la fiche a à dire au-dessus du formulaire : les erreurs à corriger, un document modifié ailleurs, figé, ou tiré d'un autre. */
defineProps<{
  banner: string | null
  errorLines: ErrorLine[]
  changedElsewhere: boolean
  /** Un document soumis ou annulé : ce qu'on peut encore y faire. */
  frozenNotice: string | null
  copiedFrom: string | null
  mappedFrom: { doctype: string; name: string } | null
}>()
const emit = defineEmits<{ focus: [key: string]; reload: [] }>()
</script>

<template>
  <Message v-if="banner" severity="error" class="banner-error" data-testid="form-banner" role="alert">
    {{ banner }}
    <ul v-if="errorLines.length" class="error-list" data-testid="error-list">
      <li v-for="e in errorLines.slice(0, 6)" :key="e.key">
        <button type="button" class="error-link" :data-testid="`error-link-${e.key}`" @click="emit('focus', e.key)">{{ e.label }}</button> : {{ e.message }}
      </li>
      <li v-if="errorLines.length > 6" class="desk-muted">{{ t.form.moreErrors(errorLines.length - 6) }}</li>
    </ul>
  </Message>
  <Message v-if="changedElsewhere" severity="warn" class="banner-error" data-testid="form-changed-elsewhere">
    {{ t.form.changedElsewhere }}
    <Button :label="t.form.reloadChanged" text size="small" data-testid="form-reload-changed" @click="emit('reload')" />
  </Message>
  <Message v-if="frozenNotice" severity="info" class="banner-error" data-testid="form-frozen">{{ frozenNotice }}</Message>
  <Message v-if="copiedFrom" severity="info" class="banner-error" data-testid="form-copy">{{ t.form.duplicatedFrom(copiedFrom) }}</Message>
  <Message v-if="mappedFrom" severity="info" class="banner-error" data-testid="form-mapped">{{ t.form.mappedFrom(mappedFrom.doctype, mappedFrom.name) }}</Message>
</template>
