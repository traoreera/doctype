import { reactive, ref, type Ref } from 'vue'
import { useServices } from '@/lib/services'
import { supportsTags } from '@/lib/tags'
import type { DocTypeMeta } from '@/lib/types'

/** Le type ouvert a-t-il des étiquettes ? La réponse décide de la barre latérale et de la lecture des pastilles des lignes. */
export function useListTags(meta: Readonly<Ref<DocTypeMeta | null>>) {
  const { api } = useServices()
  /** Le type a-t-il des étiquettes en usage (dans ce que l'utilisateur lit) ? Sans elles, pas de groupe « Étiquettes » ni de barre latérale pour lui. */
  const used = ref(false)
  /** Change quand des étiquettes ont été posées depuis la liste : la barre latérale recompte. */
  const stamp = ref(0)
  let asking: Promise<void> = Promise.resolve()

  /** Existe-t-il au moins une étiquette lisible dans ce type ? (Une seule ligne de compte suffit.) */
  async function ask(m: DocTypeMeta): Promise<void> {
    if (!supportsTags(m)) {
      used.value = false
      return
    }
    const asked = m.name // une réponse tardive pour un autre type ne doit rien régler ici
    let found = false
    try {
      found = await api.tagsUsed(asked)
    } catch {
      found = false
    }
    if (meta.value?.name === asked) used.value = found
  }

  const look = (m: DocTypeMeta): Promise<void> => (asking = ask(m))
  /** La question en cours : les pastilles des lignes attendent sa réponse. */
  const ready = (): Promise<void> => asking

  return reactive({ used, stamp, look, ready })
}

export type ListTags = ReturnType<typeof useListTags>
