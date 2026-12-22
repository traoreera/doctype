import type { MenuItem } from 'primevue/menuitem'
import { useConfirm } from 'primevue/useconfirm'
import { computed, ref, watch } from 'vue'
import { useRouter } from 'vue-router'
import { useNotify } from '@/composables/useNotify'
import { t } from '@/i18n'
import { piIcon } from '@/lib/icons'
import { useServices } from '@/lib/services'
import type { FormExtensions } from './useFormExtensions'
import type { FormRights } from './useFormRights'
import type { FormState } from './useFormState'

/** Une entrée des menus volants de la fiche (`FormMenus`). */
export type FormMenuItem = MenuItem & { testid: string; danger?: boolean }

/** Le menu « ⋯ » : ce qu'on fait rarement (renommer, dupliquer, habiller, supprimer) ne prend pas la place de ce qu'on fait toujours. */
export function useMoreMenu(page: FormState, rights: FormRights, { extActions, runExtension }: FormExtensions, openRename: () => void) {
  const { props, meta, record, values, saved, init, anchor } = page
  const { canPrint, canRename, canDuplicate, canDelete, writable } = rights
  const { api } = useServices()
  const router = useRouter()
  const confirm = useConfirm()
  const notify = useNotify()

  /** Le dialogue d'impression est ouvert. */
  const printing = ref(false)

  /** Prévenir quelqu'un de CE document : la fenêtre est ouverte. Elle se referme quand la fiche en montre un autre. */
  const notifying = ref(false)
  watch([() => props.doctype, () => record.value?.name], () => (notifying.value = false)) // deux sources : un tableau rendu par UNE source serait neuf à chaque relecture
  /** Un document enregistré, qu'un membre peut ouvrir : ni un réglage (aucune fiche à citer), ni un document qui n'existe pas encore. */
  const canNotify = computed(() => !!record.value && record.value.version > 0 && !props.embedded && !!meta.value && !meta.value.single)

  function duplicate(): void {
    const current = record.value
    if (current) void router.push({ name: 'new', params: { doctype: props.doctype }, query: { copy: current.name } })
  }

  /** Le document à supprimer se retient en posant la question, jamais au moment de la réponse. */
  function remove(): void {
    const m = meta.value
    const current = record.value
    if (!m || !current) return
    const { target, here } = anchor()
    confirm.require({
      header: t.delete,
      message: t.form.confirmDelete,
      icon: 'pi pi-exclamation-triangle',
      acceptLabel: t.delete,
      rejectLabel: t.cancel,
      acceptProps: { severity: 'danger' },
      rejectProps: { severity: 'secondary', text: true },
      accept: async () => {
        try {
          await api.remove(target.doctype, current.name)
        } catch (e) {
          notify.error(e)
          return
        }
        notify.success(t.form.deletedToast)
        if (!here()) return // déjà ailleurs
        init(m, current, undefined, true) // plus rien à perdre : la garde de sortie ne doit pas se déclencher
        saved.value = { ...values.value }
        await router.replace({ name: 'list', params: { doctype: target.doctype } })
      },
    })
  }

  const moreItems = computed<FormMenuItem[]>(() => {
    const out: FormMenuItem[] = []
    if (canPrint.value) out.push({ label: t.print.menu, icon: 'pi pi-print', testid: 'print', command: () => (printing.value = true) })
    // L'éditeur de gabarits : tout lecteur l'ouvre (en lecture seule s'il n'écrit pas tout), comme celui d'automate.
    if (canPrint.value) {
      out.push({ label: t.printBuilder.menu, icon: 'pi pi-file-edit', testid: 'print-customize', command: () => void router.push({ name: 'print-builder', params: { doctype: props.doctype } }) })
    }
    if (canNotify.value) out.push({ label: t.messages.notifyMenu, icon: 'pi pi-megaphone', testid: 'notify-someone', command: () => (notifying.value = true) })
    if (canRename.value) out.push({ label: t.form.rename, icon: 'pi pi-pencil', testid: 'rename', command: openRename })
    if (canDuplicate.value) out.push({ label: t.form.duplicate, icon: 'pi pi-clone', testid: 'duplicate', command: duplicate })
    // « Personnaliser » : le Form Builder, une page (onglets, sections, champs à glisser), à la manière de Frappe.
    if (writable.value) out.push({ label: t.formBuilder.menu, icon: 'pi pi-objects-column', testid: 'form-layout-edit', command: () => void router.push({ name: 'customize', params: { doctype: props.doctype } }) })
    // Le circuit d'approbation (§3.2, §3.6) : son éditeur est une page (le graphe), que tout lecteur du type ouvre ; seul qui modifie
    // TOUS ses documents y adapte quelque chose (la page le dit et grise le reste). L’éditeur doit aussi apparaître quand le type n’a
    // pas encore de workflow : on crée le circuit à partir de zéro et on le sauve ensuite.
    if (meta.value && !meta.value.virtual) {
      out.push({ label: t.workflowBuilder.menu, icon: 'pi pi-sitemap', testid: 'flow-edit', command: () => void router.push({ name: 'workflow', params: { doctype: props.doctype } }) })
    }
    if (canDelete.value && !props.embedded) {
      if (out.length) out.push({ separator: true } as FormMenuItem)
      out.push({ label: t.delete, icon: 'pi pi-trash', testid: 'delete', danger: true, command: remove })
    }
    // Les actions des extensions passent en tête, séparées de celles du Desk.
    const ext: FormMenuItem[] = extActions.value
      .filter((a) => !a.primary)
      .map((a) => ({ label: a.label, icon: piIcon(a.icon, 'bolt'), testid: `ext-action-${a.extension}-${a.label}`, danger: a.danger, command: () => runExtension(a) }))
    return ext.length && out.length ? [...ext, { separator: true } as FormMenuItem, ...out] : [...ext, ...out]
  })

  return { moreItems, printing, canNotify, notifying }
}
