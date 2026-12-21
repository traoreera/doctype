/**
 * La mise à jour de l'application de bureau. Le processus interroge les releases GitHub
 * (`plugins.updater` de `tauri.conf.json`), la page propose à l'utilisateur, le plugin télécharge, installe
 * et relance. `desktop/main.ts` est le seul appelant, et seulement hors développement et hors test de fumée.
 *
 * Ce module ne connaît pas `@tauri-apps/*` (règle de `tests/desktop-isolation.spec.ts`) : les deux gestes
 * natifs — chercher, relancer — lui arrivent par `UpdaterBridge`, branché par `main.ts` sur `desktop/tauri.ts`.
 */
import type { App as VueApp } from 'vue'
import { useConfirm } from 'primevue/useconfirm'
import { useToast } from 'primevue/usetoast'
import { t } from '@/i18n'

export interface UpdateOffer {
  version: string
  /** Télécharge et installe : à n'appeler qu'après l'accord de l'utilisateur. */
  install(): Promise<void>
}

export interface UpdaterBridge {
  /** `null` : à jour, ou releases injoignables (la vérification est une commodité, on ne distingue pas). */
  check(): Promise<UpdateOffer | null>
  restart(): Promise<void>
}

export async function maybeUpdate(app: VueApp, bridge: UpdaterBridge): Promise<void> {
  let offer: UpdateOffer | null
  try {
    offer = await bridge.check()
  } catch (e) {
    console.info('[bureau] recherche de mise à jour impossible', e)
    return
  }
  if (!offer) return
  const go = await new Promise<boolean>((resolve) => {
    app.runWithContext(() =>
      useConfirm().require({
        header: t.updater.title,
        message: t.updater.available(offer.version),
        icon: 'pi pi-arrow-circle-up',
        acceptLabel: t.updater.install,
        rejectLabel: t.updater.later,
        accept: () => resolve(true),
        reject: () => resolve(false),
      }),
    )
  })
  if (!go) return
  const toast = app.runWithContext(() => useToast())
  toast.add({ severity: 'info', summary: t.updater.downloading, group: 'updater', life: 0, closable: false })
  try {
    await offer.install()
    await bridge.restart()
  } catch (e) {
    toast.removeGroup('updater')
    console.warn('[bureau] mise à jour refusée', e)
    app.runWithContext(() => useToast()).add({ severity: 'error', summary: t.updater.failed, life: 8000 })
  }
}
