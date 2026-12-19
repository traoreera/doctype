<script setup lang="ts">
import { computed, inject } from 'vue'
import type { Component } from 'vue'
import { useRoute } from 'vue-router'
import { t } from '@/i18n'
import { EXTENSIONS } from './keys'
import ExtensionSlot from './ExtensionSlot.vue'

/** Une page qu'une extension ajoute (`#/x/<plugin>/…`) : le titre `h1` du Desk (toute page en a un), puis le composant, qui reçoit les paramètres de l'adresse. */
const props = defineProps<{ extension: string; title: string | null; component: Component }>()
const route = useRoute()
// D28 : le serveur ne montre une extension qu'à qui peut écrire un DocType de son plugin ; un rôle en lecture seule n'a rien à y faire,
// même par un lien direct — la page le dit au lieu de charger le composant.
const host = inject(EXTENSIONS, null)
const allowed = computed(() => host?.isVisible(props.extension) ?? true)
</script>

<template>
  <div class="desk-page" :data-extension="extension">
    <div v-if="!allowed" class="desk-card ext-denied" role="status" data-testid="ext-denied">{{ t.extensions.hidden }}</div>
    <template v-else>
      <div v-if="title" class="desk-page-head"><h1>{{ title }}</h1></div>
      <!--
        Une clé par CHEMIN : une page à paramètre (`deal/:id`) repart de zéro pour un autre document, panne comprise. La query n'en fait
        pas partie : une page qui garde ses filtres dans l'adresse (`useQuery`) n'est pas détruite et relue à chaque filtre.
      -->
      <ExtensionSlot :key="route.path" :extension="extension" :component="component" :props="{ ...route.params }" />
    </template>
  </div>
</template>

<style scoped>
.ext-denied {
  padding: 0.75rem 1rem;
  color: var(--p-text-muted-color);
  font-size: 0.875rem;
}
</style>
