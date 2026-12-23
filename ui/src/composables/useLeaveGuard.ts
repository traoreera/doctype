import { useConfirm } from 'primevue/useconfirm'
import { onBeforeUnmount, onMounted, type Ref, watch } from 'vue'
import { onBeforeRouteLeave, onBeforeRouteUpdate, type RouteLocationNormalized } from 'vue-router'
import { askToLeave } from '@/lib/questions'

interface Options {
  /** Cette navigation, qui garde la page montée, emporte-t-elle la saisie ? Par défaut : dès que le chemin change. `false` : la page parente s'en charge. */
  loses?: ((to: RouteLocationNormalized, from: RouteLocationNormalized) => boolean) | false
  /** Un envoi est en vol : changer de page ATTEND sa réponse, sans rien demander. Fermer l'onglet le couperait, on demande. */
  sending?: () => boolean
  /** Mis à vrai tant qu'une navigation attend la fin d'un envoi : l'écran sait qu'on part, et ne ramène pas l'utilisateur sur ce qu'il vient d'enregistrer. */
  leaving?: Ref<boolean>
}

/** Au-delà, un envoi qui ne répond pas ne retient plus personne : on pose la question ordinaire. */
export const SEND_PATIENCE = 8000

/**
 * LA garde d'une saisie non enregistrée : elle demande avant de la perdre. Trois façons de la perdre, et il faut les trois :
 *
 * - quitter la page ;
 * - y rester pour montrer AUTRE CHOSE : le Desk garde la même instance d'une fiche à l'autre, d'un type à l'autre. « Quitter la page » ne se
 *   déclenche alors pas, et la saisie partait sans un mot (mesuré : ouvrir une autre fiche du même type par la recherche ou « Précédent ») ;
 * - fermer ou recharger l'onglet.
 *
 * Et une quatrième, plus sournoise : partir PENDANT l'envoi. On laissait passer, puisque la saisie « partait au serveur » ; mais un envoi
 * que le serveur refuse ensuite (une valeur invalide, un conflit) ne laissait qu'un message sur une page où la saisie n'était plus. La
 * navigation attend donc la réponse : acceptée, on part ; refusée, on reste devant le refus, la saisie intacte.
 */
export function useLeaveGuard(unsaved: () => boolean, message: string, { loses = (to, from) => to.path !== from.path, sending = () => false, leaving }: Options = {}): void {
  const confirm = useConfirm()

  /** La fin de l'envoi en vol, ou la fin de notre patience. */
  const sent = (): Promise<void> =>
    new Promise((resolve) => {
      const done = (): void => {
        stop()
        clearTimeout(timer)
        resolve()
      }
      const stop = watch(sending, (still) => void (still || done()))
      const timer = setTimeout(done, SEND_PATIENCE)
    })

  async function afterSending(): Promise<boolean> {
    if (leaving) leaving.value = true
    try {
      await sent()
    } finally {
      if (leaving) leaving.value = false
    }
    if (!unsaved()) return true // enregistré : on part
    return sending() ? askToLeave(confirm, message) : false // refusé : on reste devant le refus. Toujours en vol : la question ordinaire.
  }

  const ask = (): true | Promise<boolean> => (!unsaved() ? true : sending() ? afterSending() : askToLeave(confirm, message))

  onBeforeRouteLeave(ask)
  if (loses) onBeforeRouteUpdate((to, from) => (loses(to, from) ? ask() : true))

  const beforeUnload = (e: BeforeUnloadEvent): void => {
    if (unsaved()) e.preventDefault()
  }
  onMounted(() => window.addEventListener('beforeunload', beforeUnload))
  onBeforeUnmount(() => window.removeEventListener('beforeunload', beforeUnload))
}
