import { computed, reactive, ref, type Ref } from 'vue'
import type { DocTypeMeta, FieldMeta } from '@/lib/types'
import { readListColumns, writeListColumns } from '@/lib/viewprefs'

/**
 * CHOISIR ses colonnes. Le serveur savait déjà les stocker dans une vue sauvegardée (`config.columns`, validées) et la liste
 * savait les lire : il ne manquait que le geste. Les choix offerts sont les CHAMPS du type (ni cachés, ni Table) — ceux dont
 * `list_columns` est tiré ; la table montre déjà le numéro, l'état et la date de modification à part, les offrir ici les
 * imprimerait deux fois. Le choix tient sur l'appareil (`viewprefs`, comme celui du rapport, sous sa propre clé) et une vue
 * sauvegardée l'emporte quand elle s'applique.
 */
export function useListColumns(doctype: () => string, meta: Readonly<Ref<DocTypeMeta | null>>) {
  /** Les colonnes choisies (à la main ou par une vue sauvegardée) ; `null` : celles du type. */
  const picked = ref<string[] | null>(null)

  const fields = computed<FieldMeta[]>(() => {
    const m = meta.value
    if (!m) return []
    const names = picked.value ?? m.list_columns
    return names.map((n) => m.fields.find((f) => f.fieldname === n)).filter((f): f is FieldMeta => !!f)
  })
  const choices = computed(() =>
    (meta.value?.fields ?? [])
      .filter((f) => !f.hidden && f.fieldtype !== 'Table')
      .map((f) => ({ value: f.fieldname, label: f.label ?? f.fieldname })),
  )
  const defaults = (): string[] => meta.value?.list_columns ?? []
  const chosen = computed<string[]>({
    get: () => fields.value.map((f) => f.fieldname),
    set: (names) => {
      const known = new Set(choices.value.map((c) => c.value))
      const kept = names.filter((n) => known.has(n))
      // Aucune colonne cochée : on revient à celles du type plutôt que de servir une table sans colonne.
      picked.value = kept.length ? kept : null
      writeListColumns(doctype(), kept)
    },
  })
  const custom = computed(() => chosen.value.join() !== defaults().join())

  function reset(): void {
    picked.value = null
    writeListColumns(doctype(), [])
  }

  /** Les colonnes que CET appareil avait choisies pour ce type, filtrées par ce que le type a encore. */
  function recall(): void {
    const remembered = readListColumns(doctype())?.filter((n) => meta.value!.fields.some((f) => f.fieldname === n && !f.hidden && f.fieldtype !== 'Table'))
    if (remembered?.length) picked.value = remembered
  }

  return reactive({ picked, fields, choices, chosen, custom, reset, recall })
}

export type ListColumns = ReturnType<typeof useListColumns>
