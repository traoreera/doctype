import type { MenuItem } from 'primevue/menuitem'
import { computed, ref, type Ref } from 'vue'
import { useExtensions } from '@/extensions/host'
import { piIcon } from '@/lib/icons'
import type { DocRecord, DocTypeMeta } from '@/lib/types'
import type ActionMenu from './ActionMenu.vue'

/**
 * Les actions d'extension sur UNE ligne, dans un menu « ⋯ » en fin de ligne (et sur la carte, sous 700 px). UN seul
 * `Menu`, dont le modèle est posé à l'ouverture : un composant par ligne coûterait cher sur une page de cent documents.
 * La colonne n'existe que si le type a des actions de ligne.
 */
export function useRowActions(doctype: () => string, meta: Readonly<Ref<DocTypeMeta | null>>, reload: () => Promise<void>) {
  const extensions = useExtensions()
  const hasRowActions = computed(() => !!meta.value && extensions.hasRowActions({ doctype: doctype(), meta: meta.value }))
  const rowMenu = ref<InstanceType<typeof ActionMenu> | null>(null)
  const rowMenuItems = ref<MenuItem[]>([])

  function rowActionsFor(row: DocRecord): MenuItem[] {
    if (!meta.value) return []
    const ctx = { doctype: doctype(), meta: meta.value, record: row }
    return extensions.rowActions(ctx).map<MenuItem>((a) => ({
      label: a.label,
      icon: piIcon(a.icon, 'bolt'),
      testid: `ext-row-${a.extension}-${a.label}`,
      command: () => void extensions.run(a.extension, (tools) => a.run({ ...ctx, ...tools, reload: () => void reload() })),
    }))
  }

  function openRowMenu(event: Event, row: DocRecord): void {
    rowMenuItems.value = rowActionsFor(row)
    if (rowMenuItems.value.length) rowMenu.value?.show(event)
  }

  return { hasRowActions, rowMenu, rowMenuItems, rowActionsFor, openRowMenu }
}
