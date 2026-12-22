import { defineStore } from 'pinia'
import { computed, ref, shallowRef } from 'vue'
import { useServices } from '@/lib/services'
import type { AuthNotification } from '@/lib/xauth'

/**
 * Les notifications d'xauth (la cloche de la barre du haut). Une commodité : sans xauth (jeton collé) il n'y a pas de cloche, et une panne laisse la
 * liste telle qu'elle est. Le serveur échappe le HTML de `title`/`message` : on le défait pour l'AFFICHER (Vue échappe à son tour, jamais de `v-html`).
 */
export { decodeEntities } from '@/lib/entities'

/**
 * Où mène une notification : une adresse du Desk (`#/…`) ou une adresse https. Tout le reste (`javascript:`, `data:`, chemin quelconque) ne mène nulle part :
 * n'importe quel membre peut en écrire une, son lien est une donnée d'autrui.
 */
export function safeTarget(link: string | null): { kind: 'desk'; path: string } | { kind: 'external'; url: string } | null {
  if (!link) return null
  if (/^#\/[^\s]*$/.test(link)) return { kind: 'desk', path: link.slice(1) }
  try {
    const url = new URL(link)
    return url.protocol === 'https:' ? { kind: 'external', url: url.href } : null
  } catch {
    return null
  }
}

/** Ce qu'une lecture rapporte : la cloche ne montre que les plus récentes. */
const PAGE = 30

export const useNotifications = defineStore('notifications', () => {
  const { auth } = useServices()
  const items = ref<AuthNotification[]>([])
  const failed = ref(false)
  const unread = computed(() => items.value.filter((n) => !n.is_read).length)
  /** La liste de la cloche est sous les yeux : ce qui arrive s'y voit déjà, pas d'alerte par-dessus. */
  const watching = ref(false)
  /** Ce que la dernière lecture a rapporté de NOUVEAU et de non lu (`components/LiveAlerts.vue` l'affiche). Un tableau neuf à chaque arrivée. */
  const arrived = shallowRef<AuthNotification[]>([])
  let loading: Promise<void> | null = null
  let again = false
  /** La session que sert ce magasin : une réponse d'avant `reset` ne vaut plus rien. */
  let epoch = 0
  /** Tout ce qu'on a déjà vu passer, ou `null` avant la première lecture : ce qui est là à l'ouverture n'« arrive » pas. */
  let known: Set<string> | null = null
  /** Date de la plus ancienne de la dernière page PLEINE : en supprimer une fait remonter une vieille notification, qui n'arrive pas non plus. */
  let floor: number | null = null

  function receive(list: AuthNotification[]): void {
    const before = known
    const limit = floor
    const fresh = before === null ? [] : list.filter((n) => !n.is_read && !before.has(n.id) && (limit === null || Date.parse(n.created_at) > limit))
    known = new Set([...(before ?? []), ...list.map((n) => n.id)])
    floor = list.length >= PAGE ? Math.min(...list.map((n) => Date.parse(n.created_at))) : null
    items.value = list
    failed.value = false
    if (fresh.length && !watching.value) arrived.value = fresh
  }

  async function read(mine: number): Promise<void> {
    do {
      again = false
      try {
        const list = await auth!.notifications({ limit: PAGE })
        if (mine === epoch) receive(list)
      } catch {
        if (mine === epoch) failed.value = true
      }
    } while (again && mine === epoch)
  }

  function refresh(): Promise<void> {
    if (!auth) return Promise.resolve()
    if (loading) {
      again = true // le signal parle peut-être d'une notification que la lecture en cours a manquée : on relit une fois après elle
      return loading
    }
    const mine = epoch
    const run: Promise<void> = read(mine).finally(() => {
      if (loading === run) loading = null
    })
    loading = run
    return run
  }

  async function markRead(id: string): Promise<void> {
    const n = items.value.find((x) => x.id === id)
    if (!auth || !n || n.is_read) return
    n.is_read = true // l'écran suit tout de suite ; un échec le remet
    try {
      await auth.markNotificationRead(id)
    } catch {
      n.is_read = false
    }
  }

  async function markAll(): Promise<void> {
    if (!auth || !unread.value) return
    const before = items.value.map((n) => n.is_read)
    items.value.forEach((n) => (n.is_read = true))
    try {
      await auth.markAllNotificationsRead()
    } catch {
      items.value.forEach((n, i) => (n.is_read = before[i] ?? false))
    }
  }

  async function dismiss(id: string): Promise<void> {
    if (!auth) return
    const kept = items.value
    items.value = kept.filter((n) => n.id !== id)
    try {
      await auth.deleteNotification(id)
    } catch {
      items.value = kept
    }
  }

  /** La session se ferme : les notifications du suivant ne sont pas des « nouvelles » de celui-ci. */
  function reset(): void {
    epoch += 1
    items.value = []
    arrived.value = []
    failed.value = false
    watching.value = false
    known = null
    floor = null
    loading = null
    again = false
  }

  return { items, failed, unread, watching, arrived, refresh, markRead, markAll, dismiss, reset }
})
