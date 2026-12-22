import { computed, reactive, ref, type Ref } from 'vue'
import { sidebarFields } from '@/lib/sidebar'
import type { DocTypeMeta } from '@/lib/types'
import { readListSidebar, writeListSidebar } from '@/lib/viewprefs'
import type { ListTags } from './useListTags'

/** Barre latérale : les valeurs d'un champ à choix et leur nombre (clic = filtrer). Ouverte ou non : le choix de cet appareil. */
export function useListSidebar(meta: Readonly<Ref<DocTypeMeta | null>>, tags: ListTags) {
  const wanted = ref(readListSidebar())
  /** La colonne de la barre latérale n'existe que si le type a de quoi la remplir : sans cela, le tableau se retrouverait dans sa colonne étroite. */
  const filled = computed(() => !!meta.value && (sidebarFields(meta.value).length > 0 || tags.used))
  const shown = computed(() => wanted.value && filled.value)
  function toggle(): void {
    wanted.value = !wanted.value
    writeListSidebar(wanted.value)
  }
  return reactive({ wanted, filled, shown, toggle })
}

export type ListSidebarState = ReturnType<typeof useListSidebar>
