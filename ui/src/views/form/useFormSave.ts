import { useConfirm } from 'primevue/useconfirm'
import { useNotify } from '@/composables/useNotify'
import { t } from '@/i18n'
import { ApiError } from '@/lib/api'
import { creationPayload, toPayload, validate } from '@/lib/form'
import { useHost } from '@/lib/host'
import { useServices } from '@/lib/services'
import type { DocRecord } from '@/lib/types'
import { PROFILE_DOCTYPE, useProfile } from '@/stores/profile'
import type { FormErrors } from './useFormErrors'
import type { FormLoading } from './useFormLoading'
import type { FormRights } from './useFormRights'
import type { FormState } from './useFormState'

/** Enregistrer : créer ou modifier, et ce que chaque refus du serveur demande à l'utilisateur. `onSaved` : un document existant vient d'être modifié. */
export function useFormSave(page: FormState, { states, writable }: FormRights, { revealFirstError, showRefusal }: FormErrors, { askReload }: FormLoading, onSaved: (rec: DocRecord) => void) {
  const { meta, record, values, saving, banner, errors, unfinished, newName, isNew, departing, init, anchor, follow } = page
  const { api, license } = useServices()
  const host = useHost()
  const confirm = useConfirm()
  const notify = useNotify()
  const profile = useProfile()

  /** Mon profil vient d'être enregistré : le nom et la photo de la barre du haut le suivent sans recharger la page. */
  function refreshProfile(doctype: string): void {
    if (doctype === PROFILE_DOCTYPE) void profile.load(true)
  }

  async function save(): Promise<void> {
    const m = meta.value
    if (!m || saving.value || !writable.value) return
    const isPrompt = m.naming === 'prompt'
    banner.value = null
    const found = { ...validate(m, values.value, states.value), ...unfinished.value }
    if (isNew.value && isPrompt && !newName.value.trim()) found.name = t.form.required
    if (Object.keys(found).length) {
      errors.value = found
      banner.value = t.form.fixErrors
      void revealFirstError()
      return
    }
    errors.value = {}
    saving.value = true
    const { target, here } = anchor()
    const current = record.value
    try {
      const data = target.name === null ? creationPayload(m, values.value) : toPayload(m, values.value)
      if (target.name === null) {
        const rec = isPrompt ? await api.create(target.doctype, data, newName.value.trim()) : await api.create(target.doctype, data)
        notify.success(t.form.createdToast)
        refreshProfile(target.doctype)
        if (!here()) return // enregistré, mais l'utilisateur est déjà ailleurs : on ne l'y suit pas
        init(m, rec, undefined, true)
        // Il est en train de partir, et sa navigation n'attendait que cette réponse : le suivre vers la fiche créée l'y ramènerait.
        if (!departing.value) await follow(rec.name)
      } else {
        const rec = await api.update(target.doctype, current!.name, current!.version, data)
        notify.success(t.form.savedToast)
        refreshProfile(target.doctype)
        if (here()) init(m, rec, undefined, true)
        onSaved(rec)
      }
    } catch (e) {
      if (!here()) return void notify.error(e)
      if (e instanceof ApiError && e.isConflict) return askReload()
      // Prendre un module payant comme s'il était gratuit : ce n'est pas une saisie à corriger, c'est un
      // paiement à faire. On propose la caisse plutôt qu'un message d'erreur que l'utilisateur ne peut pas résoudre.
      if (e instanceof ApiError && e.isPaymentRequired) return askToPay(e.message)
      if (e instanceof ApiError && (e.status === 422 || e.status === 413 || e.code.startsWith('hook_'))) showRefusal(e, m)
      else notify.error(e)
    } finally {
      if (here()) saving.value = false
    }
  }

  /**
   * « Ce module est payant » : on emmène à la caisse du prestataire.
   *
   * Le code du module est celui que la fiche porte — jamais une valeur devinée — et c'est le SERVEUR qui construit
   * l'adresse de retour et les métadonnées de la session : le navigateur n'a ici qu'à suivre l'URL rendue.
   */
  function askToPay(why: string): void {
    const code = String(values.value.module ?? '').trim()
    if (!license || !code) return void notify.fail(why)
    confirm.require({
      header: t.billing.payHeader,
      message: why && why !== 'payment_required' ? why : t.billing.payNeeded, // xlicense rend un code sans phrase
      acceptLabel: t.billing.pay,
      rejectLabel: t.cancel,
      accept: async () => {
        try {
          const { url } = await license.checkout(code)
          await host.leave(url)
        } catch (e) {
          notify.error(e)
        }
      },
    })
  }

  return { save }
}
