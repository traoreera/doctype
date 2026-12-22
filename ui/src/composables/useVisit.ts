import { onBeforeUnmount } from 'vue'

/**
 * La VISITE d'une page. Le Desk garde la même instance quand on passe d'un document (ou d'un type) à l'autre, et une réponse du serveur peut
 * arriver après : comparer des noms ne suffit pas (A → B → A porte le même nom, une page démontée aussi). On compte donc les visites.
 */
export function useVisit() {
  let current = 0
  onBeforeUnmount(() => current++)

  /** À prendre AVANT d'attendre : `here()` reste vrai tant que c'est la même visite, faux dès qu'une autre commence ou que la page est quittée. */
  function anchor(): () => boolean {
    const mine = current
    return () => mine === current
  }
  /** La page montre autre chose : ce qui est encore en vol appartient à la visite d'avant. */
  function restart(): () => boolean {
    current++
    return anchor()
  }

  return { anchor, restart }
}

export type Visit = ReturnType<typeof useVisit>
