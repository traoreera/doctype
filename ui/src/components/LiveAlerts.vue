<script setup lang="ts">
import Button from 'primevue/button'
import Toast, { type ToastMessageOptions } from 'primevue/toast'
import { useToast } from 'primevue/usetoast'
import { onBeforeUnmount, onMounted, watch } from 'vue'
import { useFollowNotification } from '@/composables/useFollowNotification'
import { t } from '@/i18n'
import type { RealtimeMessage } from '@/lib/realtime'
import { useServices } from '@/lib/services'
import type { AuthNotification } from '@/lib/xauth'
import { decodeEntities, safeTarget, useNotifications } from '@/stores/notifications'

/**
 * Ce qui ARRIVE s'affiche à l'écran, au lieu de ne changer qu'un compteur : une notification de la cloche, un message qu'un module publie
 * par xpulse sans lui donner de type (les messages typés sont aux extensions qui les écoutent).
 *
 * Un conteneur à part, sous la cloche : le compte rendu de ce que l'utilisateur vient de faire (`useNotify`, en bas) et ce que d'autres lui
 * envoient ne s'effacent pas l'un l'autre. Chaque sorte n'a qu'UNE alerte : une deuxième arrivée la remplace par un décompte.
 */
const GROUP = 'arrivals'
const EXCERPT = 180
/** Le texte d'un message xpulse n'est écrit nulle part ailleurs : plusieurs d'un coup se lisent ensemble, les derniers seulement. */
const LINES = 3

interface Alert extends ToastMessageOptions {
  kind: 'bell' | 'message'
  /** La notification seule en jeu : son lien s'ouvre d'ici. */
  one?: AuthNotification
}
interface Slot<T> {
  items: T[]
  toast: Alert | null
  /** Combien de `items` cette alerte montre : le reste est arrivé onglet caché, et attend encore. */
  shown: number
}

const toast = useToast()
const store = useNotifications()
const services = useServices()
const follow = useFollowNotification()
const bell: Slot<AuthNotification> = { items: [], toast: null, shown: 0 }
const texts: Slot<RealtimeMessage> = { items: [], toast: null, shown: 0 }

const excerpt = (text: string): string => {
  const points = [...text.trim()]
  return points.length > EXCERPT ? `${points.slice(0, EXCERPT - 1).join('').trimEnd()}…` : points.join('')
}

function show(slot: Slot<unknown>, alert: Omit<Alert, 'group' | 'severity' | 'closable'>): void {
  const before = slot.toast
  slot.toast = { ...alert, group: GROUP, severity: 'info', closable: true }
  slot.shown = slot.items.length
  if (before) toast.remove(before)
  toast.add(slot.toast)
}

function drop(slot: Slot<unknown>): void {
  const before = slot.toast
  slot.toast = null
  slot.items = []
  slot.shown = 0
  if (before) toast.remove(before)
}

/** Fermée ou expirée : ce qu'elle montrait est vu, la prochaine arrivée repart de là. (Celle qu'on vient de remplacer passe aussi par ici : elle n'est déjà plus la nôtre.) */
function gone(e: { message: ToastMessageOptions }): void {
  const id = (e.message as { id?: unknown }).id
  for (const slot of [bell, texts] as Slot<unknown>[]) {
    if (!slot.toast || (slot.toast as { id?: unknown }).id !== id) continue
    slot.toast = null
    slot.items = slot.items.slice(slot.shown)
    slot.shown = 0
  }
}

function showBell(): void {
  const n = bell.items.length
  if (!n) return
  const one = n === 1 ? bell.items[0]! : undefined
  show(bell, {
    kind: 'bell',
    one,
    summary: one ? excerpt(decodeEntities(one.title)) : t.messages.many(n),
    detail: one?.message ? excerpt(decodeEntities(one.message)) : undefined,
    life: 10_000,
  })
}

function showTexts(): void {
  const n = texts.items.length
  const last = texts.items[n - 1]
  if (!last) return
  show(texts, {
    kind: 'message',
    summary: n > 1 ? t.messages.manyTexts(n) : last.scope === 'personal' ? t.messages.personal : t.messages.organisation,
    detail: texts.items.slice(-LINES).map((m) => excerpt(m.text ?? '')).join('\n'),
    life: 15_000,
  })
}

// Un onglet caché ne montre rien, et une alerte y expirerait sans avoir été vue : elle attend qu'on y revienne.
const hidden = () => typeof document !== 'undefined' && document.visibilityState === 'hidden'
let waiting = { bell: false, texts: false }
function announce(kind: 'bell' | 'texts'): void {
  if (hidden()) waiting[kind] = true
  else if (kind === 'bell') showBell()
  else showTexts()
}
function onVisible(): void {
  if (hidden()) return
  const due = waiting
  waiting = { bell: false, texts: false }
  if (due.bell) showBell()
  if (due.texts) showTexts()
}
onMounted(() => document.addEventListener('visibilitychange', onVisible))

watch(
  () => store.arrived,
  (list) => {
    if (!list.length) return
    bell.items.push(...list)
    announce('bell')
  },
  { flush: 'sync' },
)
// La liste est ouverte : tout s'y lit, l'alerte ne ferait que la couvrir.
watch(() => store.watching, (open) => open && drop(bell))

const offMessages = services.realtime?.onMessage?.((m) => {
  if (m.type !== 'message' || !m.text?.trim()) return
  texts.items.push(m)
  announce('texts')
})
onBeforeUnmount(() => {
  document.removeEventListener('visibilitychange', onVisible)
  offMessages?.()
  drop(bell)
  drop(texts)
})

const canOpen = (a: Alert): boolean => a.kind === 'bell' && (!a.one || !!safeTarget(a.one.link))
function open(a: Alert): void {
  drop(bell)
  if (a.one) void follow(a.one)
  // Au tour suivant : ce clic-ci, encore en train de remonter, refermerait la liste (un clic en dehors).
  else setTimeout(() => document.querySelector<HTMLElement>('[data-testid="notifications-open"]')?.click())
}
/** PrimeVue ne suspend le compte à rebours sous la souris que si on l'écoute : on laisse le temps de lire. */
const pause = () => undefined
/** PrimeVue pose `autofocus` sur la croix : une alerte qu'on n'a pas demandée ne prend jamais le focus. */
const CLOSE = { autofocus: undefined }
</script>

<template>
  <Toast :group="GROUP" position="top-right" class="live-alerts" :on-mouse-enter="pause" :on-mouse-leave="pause" :close-button-props="CLOSE" @close="gone" @life-end="gone">
    <template #message="{ message }">
      <div class="live-alert" :data-testid="`alert-${(message as Alert).kind}`">
        <i :class="(message as Alert).kind === 'bell' ? 'pi pi-bell' : 'pi pi-comment'" aria-hidden="true" />
        <div class="live-alert-text">
          <strong>{{ message.summary }}</strong>
          <p v-if="message.detail">{{ message.detail }}</p>
          <Button
            v-if="canOpen(message as Alert)"
            :label="(message as Alert).one ? t.messages.open : t.messages.see"
            size="small"
            severity="secondary"
            data-testid="alert-open"
            @click="open(message as Alert)"
          />
        </div>
      </div>
    </template>
  </Toast>
</template>
