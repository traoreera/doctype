import { useConfirm } from 'primevue/useconfirm'
import { onBeforeUnmount, onMounted } from 'vue'
import { onBeforeRouteLeave, onBeforeRouteUpdate, type RouteLocationNormalized } from 'vue-router'
import { askToLeave } from '@/lib/questions'

interface Options {
  /** Cette navigation, qui garde la page montée, emporte-t-elle la saisie ? Par défaut : dès que le chemin change. `false` : la page parente s'en charge. */
  loses?: ((to: RouteLocationNormalized, from: RouteLocationNormalized) => boolean) | false
  /** Un envoi est en vol : changer de page le laisse finir, on ne demande rien. Fermer l'onglet le couperait, on demande. */
  sending?: () => boolean
}

/**
 * LA garde d'une saisie non enregistrée : elle demande avant de la perdre. Trois façons de la perdre, et il faut les trois :
 *
 * - quitter la page ;
 * - y rester pour montrer AUTRE CHOSE : le Desk garde la même instance d'une fiche à l'autre, d'un type à l'autre. « Quitter la page » ne se
 *   déclenche alors pas, et la saisie partait sans un mot (mesuré : ouvrir une autre fiche du même type par la recherche ou « Précédent ») ;
 * - fermer ou recharger l'onglet.
 */
export function useLeaveGuard(unsaved: () => boolean, message: string, { loses = (to, from) => to.path !== from.path, sending = () => false }: Options = {}): void {
  const confirm = useConfirm()
  const ask = (): true | Promise<boolean> => (unsaved() && !sending() ? askToLeave(confirm, message) : true)

  onBeforeRouteLeave(ask)
  if (loses) onBeforeRouteUpdate((to, from) => (loses(to, from) ? ask() : true))

  const beforeUnload = (e: BeforeUnloadEvent): void => {
    if (unsaved()) e.preventDefault()
  }
  onMounted(() => window.addEventListener('beforeunload', beforeUnload))
  onBeforeUnmount(() => window.removeEventListener('beforeunload', beforeUnload))
}
