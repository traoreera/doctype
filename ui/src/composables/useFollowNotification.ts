import { useRouter } from 'vue-router'
import { useHost } from '@/lib/host'
import type { AuthNotification } from '@/lib/xauth'
import { safeTarget, useNotifications } from '@/stores/notifications'

/** Ouvrir une notification, depuis la cloche ou depuis l'alerte qui l'annonce : elle est lue, et son lien est suivi s'il mène quelque part de sûr. */
export function useFollowNotification() {
  const store = useNotifications()
  const host = useHost()
  const router = useRouter()

  return async function follow(n: AuthNotification): Promise<void> {
    void store.markRead(n.id)
    const target = safeTarget(n.link)
    if (!target) return
    if (target.kind === 'desk') await router.push(target.path)
    // Un lien externe s'ouvre À CÔTÉ du Desk (nouvel onglet ; en bureau, le navigateur du système). Un hôte qui refuse le dit dans la console.
    else await host.openExternal(target.url).catch((e) => console.error('[notifications] lien non ouvert', e))
  }
}
