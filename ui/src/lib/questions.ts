import type { ConfirmationOptions } from 'primevue/confirmationoptions'
import type { ConfirmationServiceMethods } from 'primevue/confirmationservice'
import type { Router } from 'vue-router'
import { t } from '@/i18n'

/** Une question posée PENDANT une navigation dit quoi répondre si une autre navigation aboutit avant qu'on y ait répondu. */
interface Question extends ConfirmationOptions {
  superseded?: () => void
}

/**
 * Une question de confirmation porte sur la page qui l'a posée : changer de page la referme. La boîte vit dans `App.vue`, hors de la page ;
 * sans cela elle survivrait à un « Précédent », et l'on répondrait devant un AUTRE document.
 *
 * `close()` de PrimeVue retire la boîte sans rien dire à celui qui a posé la question : on lui répond donc ici (`superseded`, sinon « non » :
 * `reject`, `onHide`), pour qu'une promesse en attente se règle.
 *
 * Seulement quand la navigation ABOUTIT (`afterEach` sans échec) : « modifications non enregistrées » se pose pendant une navigation et la
 * retient ; elle a eu sa réponse quand on arrive.
 */
export function closeQuestionOnNavigation(confirm: ConfirmationServiceMethods, router: Router): void {
  const ask = confirm.require
  /** Répondre à la place de l'utilisateur à la question ouverte ; `null` : aucune n'attend. */
  let decline: (() => void) | null = null

  confirm.require = (options: Question) => {
    const mine = () => (options.superseded ?? options.reject ?? options.onHide)?.()
    const answered = (reply?: () => void) => () => {
      if (decline === mine) decline = null
      return reply?.()
    }
    const replaced = decline
    decline = mine
    ask({ ...options, accept: answered(options.accept), reject: answered(options.reject), onHide: answered(options.onHide) })
    replaced?.() // il n'y a qu'une boîte : la question d'avant n'est plus à l'écran, personne n'y répondra
  }

  router.afterEach((_to, _from, failure) => {
    if (failure || !decline) return
    const answer = decline
    decline = null
    confirm.close()
    answer()
  })
}

/**
 * « Modifications non enregistrées », la question des gardes de navigation : vrai pour partir, faux pour rester.
 *
 * Dépassée par une autre navigation, elle laisse passer : le routeur voit de lui-même que celle-ci est périmée et l'abandonne. Lui dire
 * « rester » le ferait REVENIR sur un « Précédent », sous la nouvelle page : l'adresse ne désignerait plus ce qui est à l'écran.
 */
export function askToLeave(confirm: ConfirmationServiceMethods, message: string, onLeave?: () => void): Promise<boolean> {
  return new Promise<boolean>((resolve) => {
    const question: Question = {
      header: t.form.unsavedTitle,
      message,
      icon: 'pi pi-exclamation-triangle',
      acceptLabel: t.form.leave,
      rejectLabel: t.form.stay,
      rejectProps: { severity: 'secondary', text: true },
      accept: () => {
        onLeave?.()
        resolve(true)
      },
      reject: () => resolve(false),
      onHide: () => resolve(false),
      superseded: () => resolve(true),
    }
    confirm.require(question)
  })
}
