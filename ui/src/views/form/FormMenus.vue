<script setup lang="ts">
import Button from 'primevue/button'
import Menu from 'primevue/menu'
import { ref } from 'vue'
import { t } from '@/i18n'
import type { FormMenuItem } from './useMoreMenu'

/** Les deux menus volants de l'en-tête : « Créer depuis » et « ⋯ ». Un menu sans entrée n'a pas de bouton. */
defineProps<{ createItems: FormMenuItem[]; moreItems: FormMenuItem[] }>()

const createMenu = ref<InstanceType<typeof Menu> | null>(null)
const moreMenu = ref<InstanceType<typeof Menu> | null>(null)
</script>

<template>
  <Button
    v-if="createItems.length"
    :label="t.form.createFrom"
    icon="pi pi-plus"
    text
    severity="secondary"
    size="small"
    aria-haspopup="menu"
    data-testid="create-from"
    @click="createMenu?.toggle($event)"
  />
  <Menu ref="createMenu" :model="createItems" popup />
  <Button v-if="moreItems.length" icon="pi pi-ellipsis-h" text severity="secondary" size="small" :aria-label="t.list.more" :title="t.list.more" aria-haspopup="menu" data-testid="more-actions" @click="moreMenu?.toggle($event)" />
  <Menu ref="moreMenu" :model="moreItems" popup>
    <template #item="{ item, props: slot }">
      <a v-bind="slot.action" :data-testid="(item as FormMenuItem).testid" :class="{ 'danger-item': (item as FormMenuItem).danger }">
        <span :class="item.icon" aria-hidden="true" />
        <span class="p-menu-item-label">{{ item.label }}</span>
      </a>
    </template>
  </Menu>
</template>
