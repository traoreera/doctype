import { defineAsyncComponent, type Component } from 'vue'
import LazyFailed from '@/components/LazyFailed.vue'

/**
 * Un morceau de page chargé à l'ouverture. Son fichier peut manquer : le Desk a été mis à jour depuis l'ouverture de l'onglet (les fichiers
 * portent l'empreinte de leur contenu), ou le réseau est coupé. On le DIT, avec de quoi recharger, au lieu de laisser un vide ; jamais de
 * rechargement d'office, qui perdrait une saisie.
 */
export function lazyView<T extends Component>(loader: () => Promise<{ default: T }>): T {
  return defineAsyncComponent({ loader: loader as () => Promise<{ default: Component }>, errorComponent: LazyFailed }) as T
}
