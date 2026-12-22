import type { Component } from 'vue'
import { lazyView } from '@/lib/lazyview'
import type { PickerKind } from '@/lib/types'

/** Les aides à la saisie, chacune chargée à la première fiche qui en a besoin (`FieldInput` reste léger). */
const PICKERS: Record<PickerKind, Component> = {
  doctype: lazyView(() => import('./DoctypePicker.vue')),
  field: lazyView(() => import('./FieldPicker.vue')),
  member: lazyView(() => import('./MemberPicker.vue')),
  condition: lazyView(() => import('./ConditionBuilder.vue')),
  template: lazyView(() => import('./TemplateInput.vue')),
  channel: lazyView(() => import('./ChannelPicker.vue')),
  report: lazyView(() => import('./ReportPicker.vue')),
}

/** Le composant d'une aide, ou `null` : ce Desk ne la connaît pas (serveur plus récent), le champ se tape alors comme avant. */
export const pickerComponent = (kind: string | undefined): Component | null => (kind && Object.hasOwn(PICKERS, kind) ? PICKERS[kind as PickerKind] : null)
