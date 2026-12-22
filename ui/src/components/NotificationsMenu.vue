<script setup lang="ts">
import Button from 'primevue/button'
import Popover from 'primevue/popover'
import { nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { useFollowNotification } from '@/composables/useFollowNotification'
import { lazyView } from '@/lib/lazyview'
import { useServices } from '@/lib/services'
import { t } from '@/i18n'
import { asUtc, relativeTime } from '@/lib/format'
import type { AuthNotification } from '@/lib/xauth'
import { decodeEntities, safeTarget, useNotifications } from '@/stores/notifications'

/** La cloche : les notifications d'xauth, relues dès qu'xpulse signale une nouvelle (temps réel), et toutes les minutes tant que l'onglet est visible.
 *  Ce qui arrive s'affiche aussi à l'écran (`LiveAlerts`) ; qui peut écrire à un membre sans citer de document le fait d'ici. */
const MessageDialog = lazyView(() => import('@/components/MessageDialog.vue')) // rarement ouverte : elle ne pèse pas sur le démarrage
const store = useNotifications()
const { api, realtime } = useServices()
const offBell = realtime?.onBell(() => void store.refresh())
const openTarget = useFollowNotification()
const pop = ref()
const bell = ref<HTMLButtonElement | null>(null)
/** La liste n'existe dans la page que le temps où elle est ouverte, quelle que soit la façon dont elle se ferme. */
const panel = ref<HTMLElement | null>(null)
watch(panel, (el) => (store.watching = !!el))
const POLL_MS = 60_000
let timer: ReturnType<typeof setInterval> | undefined

onMounted(() => {
  void store.refresh()
  timer = setInterval(() => {
    if (typeof document === 'undefined' || document.visibilityState !== 'hidden') void store.refresh()
  }, POLL_MS)
})
onBeforeUnmount(() => {
  clearInterval(timer)
  offBell?.()
  store.watching = false
})

/** Peut-il écrire à un membre sans citer de document ? Demandé à la première ouverture de la cloche, pas à chaque page. */
const canWrite = ref(false)
let asked = false
async function askChoices(): Promise<void> {
  if (asked) return
  asked = true
  try {
    canWrite.value = (await api.notificationChoices()).can_message === true
  } catch {
    asked = false // pas de réponse (réseau, serveur plus ancien) : pas de bouton, on redemandera
  }
}
const writing = ref(false)
/** La fenêtre a été demandée au moins une fois : elle reste montée ensuite, et garde ce qui n'a pas été envoyé. */
const everWrote = ref(false)
function write(): void {
  pop.value.hide()
  everWrote.value = true
  writing.value = true
}
/** Le bouton qui l'a ouverte a disparu avec la liste : le focus revient à la cloche. */
function setWriting(open: boolean): void {
  writing.value = open
  if (!open) void nextTick(() => bell.value?.focus())
}

function toggle(e: Event): void {
  pop.value.toggle(e)
  void store.refresh()
  void askChoices()
}

async function follow(n: AuthNotification): Promise<void> {
  if (safeTarget(n.link)) pop.value.hide()
  await openTarget(n)
}
</script>

<template>
  <button ref="bell" type="button" class="desk-bell" data-testid="notifications-open" :aria-label="t.notifications.open(store.unread)" :title="t.notifications.title" @click="toggle">
    <i class="pi pi-bell" />
    <span v-if="store.unread" class="desk-bell-count" data-testid="notifications-count">{{ store.unread > 9 ? '9+' : store.unread }}</span>
  </button>
  <Popover ref="pop" class="notif-pop">
    <div ref="panel" class="notif-panel" data-testid="notifications-panel">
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
            <time class="desk-muted">{{ relativeTime(asUtc(n.created_at) ?? '') }}</time>
          </button>
          <Button icon="pi pi-times" text rounded size="small" severity="secondary" :aria-label="t.notifications.dismiss" data-testid="notification-dismiss" @click="store.dismiss(n.id)" />
        </li>
      </ul>
      <footer v-if="canWrite" class="notif-foot">
        <Button :label="t.messages.write" icon="pi pi-pencil" text size="small" data-testid="notifications-write" @click="write" />
      </footer>
    </div>
  </Popover>
  <MessageDialog v-if="everWrote" :visible="writing" @update:visible="setWriting" />
</template>
