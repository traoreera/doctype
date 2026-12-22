import { computed } from 'vue'
import { errorsByTab, formTabs, isAutoSection } from '@/lib/form'
import type { LayoutSection } from '@/lib/types'
import type { FormRights } from './useFormRights'
import type { FormState } from './useFormState'

/** Les sections et les onglets qui se voient en ce moment (les conditions des champs peuvent en vider). */
export function useFormLayout(page: FormState, { states }: FormRights) {
  const { meta, errors, pickedTab } = page

  const fieldOf = (name: string) => meta.value?.fields.find((f) => f.fieldname === name)

  function visibleColumns(section: LayoutSection): string[][] {
    return section.columns.map((c) => c.filter((n) => states.value[n]?.visible)).filter((c) => c.length)
  }
  const sections = computed(() =>
    (meta.value?.layout ?? [])
      .map((s, index) => ({ s, index, cols: visibleColumns(s), auto: isAutoSection(s) }))
      // Une section dont tous les champs sont masqués par leurs conditions disparaît (comme dans Frappe).
      .filter((x) => x.cols.length),
  )

  // ── Onglets : une fiche dont les sections nomment un `tab` ; les autres s'affichent comme avant ─────────────────────────
  const tabs = computed(() => formTabs(sections.value.map((x) => x.s)))
  /** L'onglet ouvert : celui qu'on a choisi s'il se voit encore (une condition peut l'avoir vidé), sinon le premier. */
  const currentTab = computed(() => (pickedTab.value && tabs.value.includes(pickedTab.value) ? pickedTab.value : (tabs.value[0] ?? null)))
  const tabErrors = computed(() => (tabs.value.length ? errorsByTab(meta.value?.layout ?? [], Object.keys(errors.value)) : {}))

  return { fieldOf, sections, tabs, currentTab, tabErrors }
}

export type FormLayout = ReturnType<typeof useFormLayout>
