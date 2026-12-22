import { computed, onBeforeUnmount, reactive, ref, watch, type Ref } from 'vue'
import { t } from '@/i18n'
import { statusLabel } from '@/lib/docstatus'
import { buildFilters, rowsFromFilters, type FilterRow } from '@/lib/filters'
import { stateLabel } from '@/lib/format'
import { TAG_FILTER, sameTag, supportsTags, type TagFilter } from '@/lib/tags'
import type { DocTypeMeta, Filters } from '@/lib/types'

/** L'état de départ d'une vue ou d'une adresse : un nom d'état pour un type à workflow, un `docstatus` pour un type soumettable, sinon rien. */
function startStatus(m: DocTypeMeta, value: number | string | null): number | string | null {
  if (m.workflow) return typeof value === 'string' ? value : null
  return m.submittable && typeof value === 'number' ? value : null
}

/**
 * Ce qui restreint la liste : recherche rapide, barre de filtres, état, étiquette. L'utilisateur règle, puis `commit` (donné par la page)
 * met le tout en vigueur (`apply`) et relit ce qui doit l'être.
 */
export function useListFilters(meta: Readonly<Ref<DocTypeMeta | null>>, commit: () => void) {
  const quick = ref('')
  const filterRows = ref<FilterRow[]>([])
  const showFilters = ref(false)
  /** Documents soumettables : `null` tous, sinon 0 brouillons, 1 soumis, 2 annulés. */
  const status = ref<number | string | null>(null)
  /** Les filtres EN VIGUEUR (ce que les vues demandent au serveur) : ce que l'utilisateur a validé, pas ce qu'il est en train de taper. */
  const applied = ref<Filters>({})
  /** L'étiquette filtrée (`_tag`), hors de la barre de filtres : une pastille dans la barre d'outils la montre et la retire. */
  const tagFilter = ref<TagFilter | null>(null)
  /** L'étiquette filtrée par égalité : celle que la barre latérale et les pastilles mettent en évidence. */
  const activeTag = computed(() => (typeof tagFilter.value === 'string' ? tagFilter.value : null))
  let seq = Date.now()

  // Un type à WORKFLOW se filtre par son état métier : « Brouillon / Soumis / Annulé » n'en dit pas assez (plusieurs états
  // peuvent partager le même `docstatus`). Le filtre porte alors sur la colonne `workflow_state`.
  const flowStates = computed(() => meta.value?.workflow?.states.map((st) => st.name) ?? [])
  const statusChoices = computed(() =>
    flowStates.value.length
      ? [{ label: t.list.allStatuses, value: null }, ...flowStates.value.map((name) => ({ label: stateLabel(meta.value, name), value: name }))]
      : [{ label: t.list.allStatuses, value: null }, ...[0, 1, 2].map((v) => ({ label: statusLabel(v), value: v }))],
  )
  // Seules les lignes complètes filtrent vraiment : « Filtres · 1 » ne doit pas s'afficher pour une ligne encore vide.
  const activeFilters = computed(() => (meta.value ? Object.keys(buildFilters(filterRows.value, meta.value.fields)).length : 0))

  /**
   * Quelque chose restreint la liste, quoi que ce soit (même une recherche tapée à l'instant, pas encore en vigueur) : ce qu'on dit d'une page
   * vide, et la question « l'utilisateur a-t-il déjà réglé quelque chose ? » se décident ici, une fois.
   */
  const any = computed(() => !!quick.value || activeFilters.value > 0 || status.value !== null || tagFilter.value !== null)

  // ── Filtres en vigueur ──────────────────────────────────────
  function built(): Filters {
    const m = meta.value
    if (!m) return {}
    const filters = buildFilters(filterRows.value, m.fields, { field: m.title_field ?? 'name', text: quick.value })
    if (status.value !== null) {
      if (flowStates.value.length) filters.workflow_state = status.value
      else if (m.submittable) filters.docstatus = status.value
    }
    if (tagFilter.value !== null) filters[TAG_FILTER] = tagFilter.value
    return filters
  }
  function apply(): void {
    applied.value = built()
  }

  function reset(): void {
    quick.value = ''
    filterRows.value = []
    status.value = null
    applied.value = {}
    tagFilter.value = null
    showFilters.value = false
  }

  /** Part de filtres tout faits (l'adresse, une vue sauvegardée) : ils apparaissent dans la barre, on VOIT ce qui filtre et on peut le retirer. */
  function startFrom(m: DocTypeMeta, given: Filters): void {
    const start = rowsFromFilters(given, m.fields, () => ++seq)
    quick.value = ''
    filterRows.value = start.rows
    status.value = startStatus(m, start.status)
    tagFilter.value = supportsTags(m) ? start.tag : null
    showFilters.value = start.rows.length > 0
  }

  // ── Les gestes ──────────────────────────────────────────────
  // Recherche rapide : on attend la fin de la frappe.
  let timer: ReturnType<typeof setTimeout> | undefined
  watch(quick, () => {
    clearTimeout(timer)
    timer = setTimeout(commit, 300)
  })
  onBeforeUnmount(() => clearTimeout(timer))

  function pickStatus(value: number | string | null): void {
    status.value = value
    commit()
  }

  /** Une étiquette cliquée (barre latérale, pastille d'une ligne) filtre la liste ; la même, cliquée à nouveau, retire le filtre. */
  function pickTag(tag: string): void {
    tagFilter.value = activeTag.value !== null && sameTag(activeTag.value, tag) ? null : tag
    commit()
  }
  function clearTag(): void {
    tagFilter.value = null
    commit()
  }

  /** Un clic dans la barre latérale : filtre sur cette valeur, ou retire le filtre si elle y est déjà. */
  function pickValue(field: string, value: string | number | boolean): void {
    const already = filterRows.value.find((r) => r.field === field && r.op === '=' && r.value === value)
    if (already) {
      filterRows.value = filterRows.value.filter((r) => r !== already)
      commit()
    } else drill(field, value)
  }

  /** Un groupe du rapport a été cliqué : on filtre sur sa valeur (la barre de filtres la montre) et on revient à la liste des documents. */
  function drill(field: string, value: string | number | boolean): void {
    if (field === 'docstatus' || field === 'workflow_state') {
      if (meta.value) status.value = startStatus(meta.value, value as number | string)
    } else {
      filterRows.value = [...filterRows.value.filter((r) => r.field !== field), { id: ++seq, field, op: '=', value }]
      showFilters.value = true
    }
    commit()
  }

  return reactive({
    quick, filterRows, showFilters, status, applied, tagFilter, activeTag, flowStates, statusChoices, activeFilters, any,
    apply, reset, startFrom, commit, pickStatus, pickTag, clearTag, pickValue, drill,
  })
}

export type ListFilters = ReturnType<typeof useListFilters>
