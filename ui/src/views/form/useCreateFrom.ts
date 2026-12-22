import { computed, ref, watch } from 'vue'
import { useRouter } from 'vue-router'
import { useServices } from '@/lib/services'
import type { AvailableMapping } from '@/lib/types'
import type { FormState } from './useFormState'
import type { FormMenuItem } from './useMoreMenu'

/** « Créer depuis » : les types que l'on peut créer depuis CE document, lus au serveur, qui seul sait ce qu'il reste à faire. */
export function useCreateFrom(page: FormState) {
  const { props, meta, record, isNew } = page
  const { api } = useServices()
  const router = useRouter()

  /**
   * DÉCLARÉ au-dessus de son chargeur : le `watch` ci-dessous est `immediate`, donc `loadMappings` tourne
   * pendant le `setup`, et sa première branche écrit `mappings.value` SANS attendre. Tant que cette référence
   * vivait bien plus bas que lui, cela levait un `ReferenceError` (zone morte temporelle) à chaque ouverture de
   * fiche — invisible au vitest, trouvé dans un vrai navigateur par le scénario d'impression.
   */
  const mappings = ref<AvailableMapping[]>([])

  /** Relu à chaque version du document : ce qu'il reste à faire change dès qu'un document cible est enregistré. */
  let mapTicket = 0
  async function loadMappings(): Promise<void> {
    const rec = record.value
    if (!rec || isNew.value) {
      mappings.value = []
      return
    }
    const mine = ++mapTicket
    const target = { doctype: props.doctype, name: rec.name }
    try {
      const answer = await api.mappings(target.doctype, target.name)
      if (mine === mapTicket && props.doctype === target.doctype && record.value?.name === target.name) mappings.value = answer.mappings
    } catch {
      if (mine === mapTicket) mappings.value = [] // pas de bouton plutôt qu'un bouton qui échouera
    }
  }
  watch(() => [record.value?.name, record.value?.version, meta.value?.name] as const, () => void loadMappings(), { immediate: true })

  const createItems = computed<FormMenuItem[]>(() =>
    mappings.value.map((m) => ({
      label: m.label,
      icon: 'pi pi-arrow-right',
      testid: `map-${m.doctype}`,
      // La route NOMMÉE « new » (`/app/:doctype/new`, `name: null`), pas « form » avec un nom qui vaudrait « new » : un push par
      // NOM ne repasse pas par le chemin, donc `props.name` valait la chaîne « new », le formulaire chargeait un document ainsi
      // nommé, et « Créer depuis » finissait sur « Document introuvable » — pour TOUS les types. C'est la route que « Dupliquer »
      // emprunte aussi (`useMoreMenu`).
      command: () => void router.push({ name: 'new', params: { doctype: m.doctype }, query: { from: `${props.doctype}/${record.value?.name ?? ""}` } }),
    })),
  )

  return { createItems }
}
