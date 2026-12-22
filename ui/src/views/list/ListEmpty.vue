<script setup lang="ts">
import Button from 'primevue/button'
import { computed } from 'vue'
import { RouterLink } from 'vue-router'
import { t } from '@/i18n'
import type { ListFilters } from './useListFilters'
import type { ListPage } from './useListPage'

/** Rien à montrer, en tableau, en cartes comme en galerie : on dit si c'est un filtre qui cache les documents, ou s'il n'y en a vraiment aucun. */
const props = defineProps<{ doctype: string; label: string; filters: ListFilters; page: ListPage; canCreate: boolean }>()

/** Aucun filtre ne cache de documents : la liste est vide pour de bon, on propose d'en créer un. Le message et ce bouton se décident sur la MÊME question (`filters.any`). */
const trulyEmpty = computed(() => !props.page.loading && !props.page.total && !props.filters.any)
</script>

<template>
  <div class="empty-state" data-testid="list-empty">
    <p class="desk-muted">{{ filters.any ? t.list.emptyFiltered : t.list.empty(label) }}</p>
    <Button v-if="trulyEmpty && canCreate" :as="RouterLink" :to="{ name: 'new', params: { doctype } }" :label="t.list.createFirst(label)" icon="pi pi-plus" size="small" data-testid="create-first" />
  </div>
</template>
