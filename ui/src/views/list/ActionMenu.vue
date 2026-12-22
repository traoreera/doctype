<script setup lang="ts">
import Menu from 'primevue/menu'
import type { MenuItem } from 'primevue/menuitem'
import { ref } from 'vue'

/** Un menu volant de la liste (« ⋯ » de la page, « ⋯ » d'une ligne, clic droit) : celui de PrimeVue, dont chaque entrée porte son `testid`. */
defineProps<{ model: MenuItem[] }>()

const menu = ref<InstanceType<typeof Menu> | null>(null)
defineExpose({
  toggle: (event: Event) => menu.value?.toggle(event),
  show: (event: Event) => menu.value?.show(event),
})
</script>

<template>
  <Menu ref="menu" :model="model" popup>
    <template #item="{ item, props: slot }">
      <a v-bind="slot.action" :data-testid="item.testid">
        <span :class="item.icon" aria-hidden="true" />
        <span class="p-menu-item-label">{{ item.label }}</span>
      </a>
    </template>
  </Menu>
</template>
