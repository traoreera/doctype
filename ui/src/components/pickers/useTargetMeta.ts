import { ref, shallowRef, watch } from 'vue'
import type { DocTypeMeta } from '@/lib/types'
import { useMeta } from '@/stores/meta'

/** La définition du type choisi à côté (`picker_from`), relue quand il change ; `failed` : ce type n'existe pas, ou l'utilisateur ne le lit pas. */
export function useTargetMeta(target: () => string | null | undefined) {
  const store = useMeta()
  const meta = shallowRef<DocTypeMeta | null>(null)
  const failed = ref(false)

  watch(
    target,
    async (name) => {
      meta.value = null
      failed.value = false
      if (!name) return
      try {
        const got = await store.get(name)
        if (target() === name) meta.value = got // une réponse tardive ne parle plus du type choisi
      } catch {
        if (target() === name) failed.value = true
      }
    },
    { immediate: true },
  )
  return { meta, failed }
}
