import type { MenuItem } from 'primevue/menuitem'
import { computed, ref, type Ref } from 'vue'
import { useRouter } from 'vue-router'
import { useExtensions } from '@/extensions/host'
import type { ListContext } from '@/extensions/types'
import { t } from '@/i18n'
import { piIcon } from '@/lib/icons'
import { useServices } from '@/lib/services'
import type { DocTypeMeta, ViewName } from '@/lib/types'

/**
 * Ce qui se fait sur la LISTE sans rien cocher : le menu « ⋯ » de la page (et la boîte d'import qu'il ouvre), et les actions que les
 * extensions y posent (D28, `selection: 'none'`) — `primary` dans la barre, les autres dans le menu, comme sur la fiche. Celles qui portent
 * sur des documents cochés restent dans la barre groupée (`BulkActions`).
 */
export function useListMenu(
  doctype: () => string,
  meta: Readonly<Ref<DocTypeMeta | null>>,
  page: { current: Readonly<Ref<ViewName>>; reload: () => Promise<void>; toggleSidebar: () => void },
) {
  const { config: deskConfig } = useServices()
  const router = useRouter()
  const extensions = useExtensions()

  const extPageContext = computed<ListContext | null>(() => (meta.value ? { doctype: doctype(), meta: meta.value, names: [] } : null))
  const extPageActions = computed(() => (extPageContext.value ? extensions.listPageActions(extPageContext.value) : []))
  const extPrimary = computed(() => extPageActions.value.filter((a) => a.primary))
  function runExtAction(a: (typeof extPageActions.value)[number]): void {
    const ctx = extPageContext.value
    if (!ctx) return
    void extensions.run(a.extension, (tools) => a.run({ ...ctx, ...tools, reload: () => void page.reload() }))
  }

  /** Importer : le droit d'importer ET celui de créer ou modifier ; un document unique n'a pas de liste. */
  const canImport = computed(() => !!meta.value && !meta.value.single && meta.value.rights.import !== undefined && meta.value.rights.import !== 'none' && (meta.value.rights.create !== 'none' || meta.value.rights.write !== 'none'))
  const canPrint = computed(() => !!meta.value && meta.value.rights.print !== undefined && meta.value.rights.print !== 'none')
  const importing = ref(false)

  /** Une entrée qui mène à un autre écran de ce type. */
  const goTo = (name: string) => () => void router.push({ name, params: { doctype: doctype() } })

  const moreItems = computed<MenuItem[]>(() => [
    { label: t.list.refresh, icon: 'pi pi-refresh', command: () => void page.reload(), disabled: page.current.value !== 'list' },
    { label: t.sidebar.toggle, icon: 'pi pi-align-left', command: page.toggleSidebar, disabled: page.current.value !== 'list' },
    { label: t.devBuilder.menuEdit, icon: 'pi pi-wrench', testid: 'list-dev-doctype', command: goTo('dev-doctype'), visible: deskConfig.developer === true && !!meta.value && !meta.value.virtual },
    { label: t.formBuilder.menu, icon: 'pi pi-objects-column', testid: 'list-customize', command: goTo('customize'), visible: !!meta.value && meta.value.rights.write !== 'none' && !meta.value.virtual },
    { label: t.workflowBuilder.menu, icon: 'pi pi-sitemap', testid: 'list-workflow', command: goTo('workflow'), visible: !!meta.value && !meta.value.virtual },
    { label: t.trash.menu, icon: 'pi pi-trash', testid: 'list-trash', command: goTo('trash'), visible: !!meta.value && !meta.value.single && !meta.value.virtual },
    { label: t.importCsv.menu, icon: 'pi pi-upload', testid: 'import-csv', command: () => (importing.value = true), visible: canImport.value },
    { label: t.printBuilder.menu, icon: 'pi pi-file-edit', testid: 'list-print', command: goTo('print-builder'), visible: canPrint.value && !meta.value?.single && !meta.value?.virtual },
    { separator: true },
    { label: t.apiDocs.title, icon: 'pi pi-code', command: () => void router.push(`/api/${encodeURIComponent(doctype())}`) },
    // Les actions d'extension non `primary`, après un séparateur : le menu garde d'abord ce qui est au Desk.
    ...(extPageActions.value.some((a) => !a.primary) ? [{ separator: true } as MenuItem] : []),
    ...extPageActions.value
      .filter((a) => !a.primary)
      .map<MenuItem>((a) => ({
        label: a.label,
        icon: piIcon(a.icon, 'bolt'), // un nom inconnu retombe sur l'icône par défaut au lieu de laisser un trou
        testid: `ext-action-${a.extension}-${a.label}`,
        command: () => runExtAction(a),
      })),
  ])

  return { extPrimary, runExtAction, canImport, importing, moreItems }
}
