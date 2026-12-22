<script setup lang="ts">
import Button from 'primevue/button'
import Message from 'primevue/message'
import { t } from '@/i18n'

defineOptions({ inheritAttrs: false }) // il remplace une vue : ses propriétés ne sont pas les siennes
const reload = (): void => window.location.reload()
</script>

<template>
  <Message severity="warn" :closable="false" data-testid="lazy-failed">
    {{ t.lazyFailed.text }}
    <Button :label="t.lazyFailed.reload" icon="pi pi-refresh" text size="small" @click="reload" />
  </Message>
</template>
