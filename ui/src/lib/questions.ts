import type { ConfirmationServiceMethods } from 'primevue/confirmationservice'
import type { Router } from 'vue-router'

/**
 * Une question de confirmation porte sur la page qui l'a posée : changer de page la referme. La boîte vit dans `App.vue`, hors de la page ;
 * sans cela elle survivrait à un « Précédent », et l'on répondrait devant un AUTRE document.
 *
 * `close()` de PrimeVue retire la boîte sans rien dire à celui qui a posé la question : on lui répond donc « non » ici (`reject`, sinon
 * `onHide`), pour qu'une promesse en attente se règle.
 *
 * Seulement quand la navigation ABOUTIT (`afterEach` sans échec) : « modifications non enregistrées » se pose pendant une navigation et la
 * retient ; elle a eu sa réponse quand on arrive. Une question qui en REMPLACE une autre ne lui répond pas : deux « Précédent » de suite
 * diraient « rester » à une navigation déjà dépassée, et le routeur reculerait l'adresse sous la nouvelle.
 */
export function closeQuestionOnNavigation(confirm: ConfirmationServiceMethods, router: Router): void {
  const ask = confirm.require
  /** Répondre « non » à la question ouverte ; `null` : aucune n'attend. */
  let decline: (() => void) | null = null

  confirm.require = (options) => {
    const mine = () => (options.reject ?? options.onHide)?.()
    const answered = (reply?: () => void) => () => {
      if (decline === mine) decline = null
      return reply?.()
    }
    decline = mine
    ask({ ...options, accept: answered(options.accept), reject: answered(options.reject), onHide: answered(options.onHide) })
  }

  router.afterEach((_to, _from, failure) => {
    if (failure || !decline) return
    const no = decline
    decline = null
    confirm.close()
    no()
  })
}
