import { computed, nextTick } from 'vue'
import { t } from '@/i18n'
import type { ApiError } from '@/lib/api'
import { childOf, mapServerErrors, tabOfField } from '@/lib/form'
import type { DocTypeMeta } from '@/lib/types'
import type { FormLayout } from './useFormLayout'
import type { FormState } from './useFormState'

/** Une erreur du bandeau : le champ (ou la cellule) qu'elle vise, son libellé et ce qu'il faut corriger. */
export interface ErrorLine {
  key: string
  label: string
  message: string
}

/** Les erreurs : on amène l'utilisateur AU premier champ à corriger, et le bandeau les liste. `formId` préfixe les identifiants des champs. */
export function useFormErrors(page: FormState, { fieldOf, tabs, currentTab }: FormLayout, formId: string) {
  const { meta, errors, unfinished, banner, pickedTab } = page

  /** Le libellé d'une erreur : « Objet » pour un champ, « Lignes › Quantité (ligne 2) » pour une cellule. */
  function errorLabel(key: string): string {
    const [first, row, col] = key.split('.')
    const f = fieldOf(first ?? '')
    if (!f) return key
    if (row === undefined) return f.label ?? f.fieldname
    const child = childOf(meta.value!, f)
    const cf = child?.fields.find((c) => c.fieldname === col)
    return `${f.label ?? f.fieldname} › ${cf?.label ?? col ?? ''} (${t.form.rowN(Number(row) + 1)})`
  }

  /** Les erreurs dans l'ordre du formulaire (celles qui n'ont pas de champ, comme le nom d'un document nommé à la saisie, en tête). */
  const errorLines = computed<ErrorLine[]>(() => {
    const order = new Map((meta.value?.fields ?? []).map((f, i) => [f.fieldname, i]))
    return Object.entries(errors.value)
      .sort(([a], [b]) => (order.get(a.split('.')[0] ?? '') ?? -1) - (order.get(b.split('.')[0] ?? '') ?? -1) || a.localeCompare(b))
      .map(([key, message]) => ({ key, label: key === 'name' ? t.form.nameLabel : errorLabel(key), message }))
  })

  /** Pose le focus sur le champ en erreur (ou sa cellule) et l'amène à l'écran. */
  async function focusField(key: string): Promise<void> {
    // Le champ vit peut-être dans un autre onglet : on l'ouvre d'abord (les champs restent montés, il suffit de le montrer).
    const tab = tabs.value.length ? tabOfField(meta.value?.layout ?? [], key) : null
    if (tab && tab !== currentTab.value) {
      pickedTab.value = tab
      await nextTick()
    }
    const [field, row, col] = key.split('.')
    const id = row === undefined ? `${formId}-${key === 'name' ? 'name' : field}` : `${formId}-${field}-${row}-${col}`
    const target =
      document.getElementById(id) ??
      (document.querySelector(`[data-field="${field}"] input, [data-field="${field}"] textarea, [data-field="${field}"] [role="combobox"], [data-field="${field}"] button`) as HTMLElement | null)
    if (!target) return
    const reduce = typeof matchMedia === 'function' && matchMedia('(prefers-reduced-motion: reduce)').matches
    target.scrollIntoView({ block: 'center', behavior: reduce ? 'auto' : 'smooth' })
    target.focus({ preventScroll: true })
  }

  async function revealFirstError(): Promise<void> {
    await nextTick()
    const first = errorLines.value[0]
    if (first) await focusField(first.key)
  }

  /** Un refus du serveur dont le message est écrit pour l'utilisateur : chaque champ en cause est signalé, le reste va dans le bandeau. */
  function showRefusal(e: ApiError, m: DocTypeMeta): void {
    const mapped = mapServerErrors(e, m)
    errors.value = mapped.fields
    banner.value = mapped.general
    void revealFirstError()
  }

  /** Ce qui n'est pas fini se dit sous son champ, sans enregistrer (« Essayer la règle » s'arrête aux mêmes lignes). */
  function showUnfinished(): void {
    errors.value = { ...errors.value, ...unfinished.value }
    void revealFirstError()
  }

  return { errorLines, focusField, revealFirstError, showRefusal, showUnfinished }
}

export type FormErrors = ReturnType<typeof useFormErrors>
