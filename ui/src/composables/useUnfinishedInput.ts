import { inject, onBeforeUnmount, provide, ref, watch, type InjectionKey, type Ref } from 'vue'

/**
 * Une saisie COMMENCÉE dans un champ et que sa valeur ne dit pas encore (une ligne de condition sans valeur). La fiche qui la porte refuse
 * d'enregistrer tant qu'il en reste : sinon elle enregistrerait autre chose que ce qui se voit à l'écran.
 */
export interface UnfinishedInputs {
  /** Par champ, ce qui reste à faire. */
  messages: Ref<Record<string, string>>
  /** Compte les documents posés sur la fiche : la saisie en suspens appartenait au précédent. */
  loads: Ref<number>
}
const KEY: InjectionKey<UnfinishedInputs> = Symbol('unfinished-inputs')

/** Côté fiche. */
export function provideUnfinishedInputs(): UnfinishedInputs {
  const inputs: UnfinishedInputs = { messages: ref({}), loads: ref(0) }
  provide(KEY, inputs)
  return inputs
}

/** Côté champ : `message` dit ce qui manque (`null` : rien), `forget` oublie la saisie en suspens. Hors d'une fiche, sans effet. */
export function useUnfinishedInput(field: () => string, message: () => string | null, forget: () => void): void {
  const inputs = inject(KEY, null)
  if (!inputs) return
  const tell = (name: string, text: string | null): void => {
    const { [name]: before, ...others } = inputs.messages.value
    if ((before ?? null) !== text) inputs.messages.value = text ? { ...others, [name]: text } : others
  }
  watch([field, message], ([name, text]) => tell(name, text), { immediate: true, flush: 'sync' })
  watch(inputs.loads, forget)
  onBeforeUnmount(() => tell(field(), null))
}
