<script setup lang="ts">
import Button from 'primevue/button'
import Popover from 'primevue/popover'
import { onBeforeUnmount, onMounted, ref } from 'vue'
import { useRouter } from 'vue-router'
import { useHost } from '@/lib/host'
import { useServices } from '@/lib/services'
import { t } from '@/i18n'
import { relativeTime } from '@/lib/format'
import type { AuthNotification } from '@/lib/xauth'
import { decodeEntities, safeTarget, useNotifications } from '@/stores/notifications'

/** La cloche : les notifications d'xauth, relues dès qu'xpulse signale une nouvelle (temps réel), et toutes les minutes tant que l'onglet est visible. */
const store = useNotifications()
const host = useHost()
const offBell = useServices().realtime?.onBell(() => void refreshNotify())
const router = useRouter()
const pop = ref()
const POLL_MS = 60_000
let timer: ReturnType<typeof setInterval> | undefined

/**
 * Les notifications natives du bureau : une NOUVELLE non lue, apprise pendant que le Desk tourne, part au système —
 * jamais celles déjà là au démarrage (la première relecture les « sème » sans rien montrer), et jamais quand la
 * fenêtre a le focus (la cloche suffit sous les yeux de l'utilisateur). `host.notify` dédoublonne entre fenêtres ;
 * le navigateur n'a pas ce geste, `notify` y est absente.
 */
const seen = new Set<string>()
let primed = false
async function refreshNotify(): Promise<void> {
  await store.refresh()
  if (!primed) {
    primed = true
    store.items.forEach((n) => seen.add(n.id))
    return
  }
  const fresh = store.items.filter((n) => !n.is_read && !seen.has(n.id))
  store.items.forEach((n) => seen.add(n.id))
  if (!fresh.length || !host.notify || (typeof document !== 'undefined' && document.hasFocus())) return
  for (const n of fresh) {
    void host.notify({ title: decodeEntities(n.title), body: n.message ? decodeEntities(n.message) : undefined, key: n.id, link: n.link ?? undefined }).catch((e) => console.warn('[notifications] notification native refusée', e))
  }
}

onMounted(() => {
  void refreshNotify()
  timer = setInterval(() => {
    if (typeof document === 'undefined' || document.visibilityState !== 'hidden') void refreshNotify()
  }, POLL_MS)
})
onBeforeUnmount(() => {
  clearInterval(timer)
  offBell?.()
})

function toggle(e: Event): void {
  pop.value.toggle(e)
  void refreshNotify()
}

async function follow(n: AuthNotification): Promise<void> {
  void store.markRead(n.id)
  const target = safeTarget(n.link)
  if (!target) return
  pop.value.hide()
  if (target.kind === 'desk') await router.push(target.path)
  // Un lien externe s'ouvre À CÔTÉ du Desk (nouvel onglet ; en bureau, le navigateur du système). Un hôte qui refuse le dit dans la console.
  else await host.openExternal(target.url).catch((e) => console.error('[notifications] lien non ouvert', e))
}
</script>

<template>
  <button type="button" class="desk-bell" data-testid="notifications-open" :aria-label="t.notifications.open(store.unread)" :title="t.notifications.title" @click="toggle">
    <i class="pi pi-bell" />
    <span v-if="store.unread" class="desk-bell-count" data-testid="notifications-count">{{ store.unread > 9 ? '9+' : store.unread }}</span>
  </button>
  <Popover ref="pop" class="notif-pop">
    <div class="notif-panel" data-testid="notifications-panel">
      <header class="notif-head">
        <strong>{{ t.notifications.title }}</strong>
        <span class="desk-spacer" />
        <Button v-if="store.unread" :label="t.notifications.markAll" text size="small" data-testid="notifications-read-all" @click="store.markAll()" />
      </header>
      <p v-if="store.failed && !store.items.length" class="desk-muted" data-testid="notifications-failed">{{ t.notifications.failed }}</p>
      <p v-else-if="!store.items.length" class="desk-muted" data-testid="notifications-empty">{{ t.notifications.empty }}</p>
      <ul v-else class="notif-list">
        <li v-for="n in store.items" :key="n.id" class="notif-item" :class="{ unread: !n.is_read }" data-testid="notification">
          <button type="button" class="notif-body" :disabled="!safeTarget(n.link) && n.is_read" @click="follow(n)">
            <strong>{{ decodeEntities(n.title) }}</strong>
            <span v-if="n.message" class="notif-message">{{ decodeEntities(n.message) }}</span>
            <time class="desk-muted">{{ relativeTime(n.created_at) }}</time>
          </button>
          <Button icon="pi pi-times" text rounded size="small" severity="secondary" :aria-label="t.notifications.dismiss" data-testid="notification-dismiss" @click="store.dismiss(n.id)" />
        </li>
      </ul>
    </div>
  </Popover>
</template>
