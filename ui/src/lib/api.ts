import type { AggregateQuery, AggregateResult, AssignmentItem, AssignmentStatus, AttachmentItem, AvailableMappings, AvailableTransitions, BulkResult, Collab, CommentItem, Connection, DetachTarget, DocData, DocRecord, DocTypeMeta, DocTypeSummary, FieldBase, FileLibraryQuery, FileLibraryResult, FileLink, FileMeta, Filters, FormOverride, GlobalSearchItem, HistoryResult, ImportResult, Job, JobStatus, LayoutScope, ListQuery, ListResult, MappedDraft, OrgPreferences, Person, PluginReportResult, PrintedDocument, PrintOverride, PrintTemplates, SavedView, SavedViewInput, SearchItem, SharedDoc, SharesResult, TagCount, TrashResult, TreeResult, WorkflowDef, WorkflowOverride, Workspace, WorkspaceOverride } from './types'
import { language } from '@/i18n'
import type { HttpMethod, HttpResponse, Transport } from './transport'
import type { DevDefinition } from './doctypebuilder'

/** Une réponse d'erreur du serveur, normalisée : le Desk ne voit jamais les quatre formes que xcore peut renvoyer. */
export class ApiError extends Error {
  constructor(
    readonly status: number,
    readonly code: string,
    message: string,
    readonly details: ApiErrorDetail[] = [],
  ) {
    super(message)
    this.name = 'ApiError'
  }

  get isConflict(): boolean {
    return this.status === 409 && this.code === 'version_conflict'
  }

  /** Le document a changé d'état entre-temps (soumis ailleurs, déjà annulé…) : ce que l'écran montre est périmé. */
  get isStale(): boolean {
    return this.status === 409 && (this.code === 'invalid_docstatus' || this.code === 'document_locked')
  }

  /**
   * Il manque un paiement, pas un droit. Deux provenances, et c'est pour cela que le statut seul ne suffit pas :
   *  - 402 du gate de licence (xlicense) ou de sa route d'achat : la licence ou le module n'est pas réglé ;
   *  - 422 `payment_required` quand on essaie de prendre un module payant comme s'il était gratuit — la source
   *    de xlicense refuse et nomme la raison.
   * Un 403 reste un refus de droit : on ne le confond jamais avec un défaut de paiement (« réservé » n'est pas
   * « à payer »), et c'est exactement ce que cette distinction protège.
   */
  get isPaymentRequired(): boolean {
    return this.status === 402 || this.code === 'payment_required'
  }

  /** Le module existe mais n'est pas dans l'abonnement de l'organisation (gate par module de xlicense). */
  get isModuleNotLicensed(): boolean {
    return this.code === 'module_not_in_plan'
  }
}

export interface ApiErrorDetail {
  field?: string
  msg?: string
  type?: string
  [key: string]: unknown
}

/**
 * Formes d'erreur rencontrées :
 *  - xcore-doctype : `{"detail": {"code", "msg", "details"}}`
 *  - authentification d'xcore/xauth : `{"detail": "Token manquant"}`
 *  - TenantMiddleware d'xcore : `{"error": "invalid_tenant", "detail": "..."}`
 *  - contrôle de licence d'xlicense : `{"error": "license_required", "message": "..."}`
 *  - validation FastAPI : `{"detail": [{"loc", "msg", "type"}, ...]}`
 */
export function normalizeError(status: number, body: unknown): ApiError {
  const b = (body && typeof body === 'object' ? body : {}) as Record<string, unknown>
  const detail = b.detail
  if (detail && typeof detail === 'object' && !Array.isArray(detail)) {
    const d = detail as Record<string, unknown>
    const details = Array.isArray(d.details) ? (d.details as ApiErrorDetail[]) : d.details && typeof d.details === 'object' ? [d.details as ApiErrorDetail] : []
    return new ApiError(status, String(d.code ?? `http_${status}`), String(d.msg ?? d.message ?? d.code ?? `Erreur ${status}`), details)
  }
  if (typeof detail === 'string') {
    return new ApiError(status, typeof b.error === 'string' ? b.error : `http_${status}`, detail)
  }
  // Le contrôle de licence d'xlicense (middleware) : `{"error": "license_required" | "module_not_in_plan", "message": "…"}`, sans `detail`.
  if (detail === undefined && typeof b.error === 'string' && typeof b.message === 'string') {
    return new ApiError(status, b.error, b.message)
  }
  if (Array.isArray(detail)) {
    const details = detail.map((e: Record<string, unknown>) => ({
      field: Array.isArray(e.loc) ? e.loc.filter((p) => p !== 'body').join('.') : undefined,
      msg: String(e.msg ?? ''),
      type: String(e.type ?? ''),
    }))
    return new ApiError(status, 'validation_failed', 'Requête invalide', details)
  }
  return new ApiError(status, `http_${status}`, `Erreur ${status}`)
}

export interface ClientContext {
  /** Racine de l'API de xcore-doctype, sans barre finale (ex. `/app/xcore-doctype`). */
  baseUrl: string
  token: string | null
  tenant: string | null
}

export class ApiClient {
  constructor(
    private readonly transport: Transport,
    private readonly context: () => ClientContext,
    /** Appelé sur un 401. Vrai : la session s'est renouvelée, la requête est rejouée UNE fois avec le nouveau jeton. */
    private readonly onUnauthorized: () => boolean | Promise<boolean> | void = () => false,
  ) {}

  // ── Préférences de l'organisation ───────────────────────
  /** Nom, logo, couleur et format de date de l'organisation : lisibles par tout utilisateur identifié (les réglages, eux, par un administrateur). */
  /** Choisir SA langue (`null` : suivre celle de l'organisation). Le Desk recharge ensuite la page. */
  setMyLanguage(language: string | null): Promise<{ my_language: string | null }> {
    return this.call('PUT', '/preferences/language', { body: { language } })
  }

  preferences(): Promise<OrgPreferences> {
    return this.call('GET', '/preferences')
  }

  // ── Métadonnées ─────────────────────────────────────────
  doctypes(): Promise<DocTypeSummary[]> {
    return this.call('GET', '/meta')
  }

  workspaces(): Promise<Workspace[]> {
    return this.call('GET', '/workspaces')
  }

  /** Les extensions JavaScript du Desk (D28) que l'appelant peut voir : le serveur ne garde que celles de son plugin en écriture. */
  deskExtensions(): Promise<{ items: string[] }> {
    return this.call('GET', '/extensions')
  }

  meta(doctype: string): Promise<DocTypeMeta> {
    return this.call('GET', `/meta/${encodeURIComponent(doctype)}`)
  }

  /** Les nœuds et les événements que les plugins ouvrent à l'éditeur d'automatisations (la section `xflow:` de leur manifeste). */
  flowCatalog(): Promise<unknown> {
    return this.call('GET', '/flow-catalog')
  }

  /** Les nœuds que l'organisation a décrits à l'écran (`flow_nodes_service.py`), et si l'appelant peut les modifier. */
  flowNodes(): Promise<{ nodes: unknown[]; can_edit: boolean }> {
    return this.call('GET', '/flow-nodes')
  }

  /** Créer ou remplacer un nœud de l'organisation ; `replacing` : sa clé d'avant, quand on change son plugin ou son action. */
  saveFlowNode(node: Record<string, unknown>, replacing?: { plugin: string; action: string }): Promise<Record<string, unknown>> {
    return this.call('PUT', '/flow-nodes', { body: { node, ...(replacing ? { replacing } : {}) } })
  }

  async deleteFlowNode(plugin: string, action: string): Promise<void> {
    await this.call('DELETE', `/flow-nodes/${encodeURIComponent(plugin)}/${encodeURIComponent(action)}`)
  }

  // ── Documents ───────────────────────────────────────────
  list(doctype: string, q: ListQuery = {}): Promise<ListResult> {
    const params = new URLSearchParams()
    if (q.filters && Object.keys(q.filters).length) params.set('filters', JSON.stringify(q.filters))
    if (q.order_by) params.set('order_by', q.order_by)
    if (q.order) params.set('order', q.order)
    if (q.limit !== undefined) params.set('limit', String(q.limit))
    if (q.offset !== undefined) params.set('offset', String(q.offset))
    return this.call('GET', `/list/${encodeURIComponent(doctype)}`, { params })
  }

  /** Compter, additionner, regrouper (cartes de nombres, graphiques, rapport) : ce que l'utilisateur pourrait lire, rien de plus. */
  aggregate(doctype: string, q: AggregateQuery = {}): Promise<AggregateResult> {
    const params = new URLSearchParams()
    if (q.group_by) params.set('group_by', q.group_by)
    if (q.group_by2) params.set('group_by2', q.group_by2)
    if (q.bucket) params.set('bucket', q.bucket)
    if (q.metrics?.length) params.set('metrics', q.metrics.join(','))
    if (q.filters && Object.keys(q.filters).length) params.set('filters', JSON.stringify(q.filters))
    if (q.periods !== undefined) params.set('periods', String(q.periods))
    if (q.limit !== undefined) params.set('limit', String(q.limit))
    return this.call('GET', `/aggregate/${encodeURIComponent(doctype)}`, { params })
  }

  /** Déposer un fichier pour un champ Image ou Attach. Retourne son identifiant, que le document citera. */
  upload(doctype: string, fieldname: string, file: File): Promise<FileMeta> {
    const body = new FormData()
    body.append('file', file, file.name)
    return this.call('POST', `/upload/${encodeURIComponent(doctype)}/${encodeURIComponent(fieldname)}`, { body })
  }

  // ── Collaboration : commentaires, assignations, pièces jointes ───────────────────────
  private doc(doctype: string, name: string): string {
    return `${encodeURIComponent(doctype)}/${encodeURIComponent(name)}`
  }

  collab(doctype: string, name: string): Promise<Collab> {
    return this.call('GET', `/collab/${this.doc(doctype, name)}`)
  }

  addComment(doctype: string, name: string, content: string): Promise<CommentItem> {
    return this.call('POST', `/comments/${this.doc(doctype, name)}`, { body: { content } })
  }

  editComment(id: string, content: string): Promise<CommentItem> {
    return this.call('PUT', `/comments/${encodeURIComponent(id)}`, { body: { content } })
  }

  async deleteComment(id: string): Promise<void> {
    await this.call('DELETE', `/comments/${encodeURIComponent(id)}`)
  }

  assign(doctype: string, name: string, body: { assignee: string; description?: string | null; due_date?: string | null }): Promise<AssignmentItem> {
    return this.call('POST', `/assignments/${this.doc(doctype, name)}`, { body })
  }

  updateAssignment(id: string, patch: { status?: AssignmentStatus; description?: string | null; due_date?: string | null }): Promise<AssignmentItem> {
    return this.call('PUT', `/assignments/${encodeURIComponent(id)}`, { body: patch })
  }

  /** Ce qui m'est confié (`status` : `open`, `done`, `cancelled`, ou `all`). */
  async myAssignments(status: AssignmentStatus | 'all' = 'open'): Promise<AssignmentItem[]> {
    return (await this.call<{ items: AssignmentItem[] }>('GET', '/my-assignments', { params: new URLSearchParams({ status }) })).items
  }

  /** Des personnes à qui assigner un document de ce type : les membres de l'organisation (xauth), sinon des identités déjà vues. */
  async people(doctype: string, q = ''): Promise<Person[]> {
    return (await this.call<{ items: Person[] }>('GET', `/people/${encodeURIComponent(doctype)}`, { params: new URLSearchParams({ q }) })).items
  }

  /** Des membres à citer (`@adresse`) dans un commentaire de ce document : il suffit de pouvoir le lire. `directory: false` : pas d'annuaire, personne à proposer. */
  async mentionable(doctype: string, name: string, q = ''): Promise<{ items: Person[]; directory: boolean }> {
    return this.call('GET', `/mentionable/${this.doc(doctype, name)}`, { params: new URLSearchParams({ q }) })
  }

  /** De quoi afficher des identifiants (UUID) : `{ id: Person }`, les membres de l'organisation seulement. */
  async users(ids: readonly string[]): Promise<Record<string, Person>> {
    const params = new URLSearchParams()
    for (const id of ids) params.append('ids', id)
    return (await this.call<{ items: Record<string, Person> }>('GET', '/users', { params })).items
  }

  attach(doctype: string, name: string, file: File): Promise<AttachmentItem> {
    const body = new FormData()
    body.append('file', file, file.name)
    return this.call('POST', `/attachments/${this.doc(doctype, name)}`, { body })
  }

  async detach(id: string): Promise<void> {
    await this.call('DELETE', `/attachments/${encodeURIComponent(id)}`)
  }

  /** Des liens signés (courte durée) pour afficher ou télécharger des fichiers. Un fichier qu'on ne peut pas lire est absent de la réponse. */
  fileLinks(ids: string[]): Promise<Record<string, FileLink>> {
    return this.call('POST', '/file-links', { body: { ids } })
  }

  /** L'écran « Fichiers » : les fichiers que des documents lisibles citent, une ligne par document citant. */
  fileLibrary(q: FileLibraryQuery = {}): Promise<FileLibraryResult> {
    const params = new URLSearchParams()
    if (q.doctype) params.set('doctype', q.doctype)
    if (q.q) params.set('q', q.q)
    if (q.order_by) params.set('order_by', q.order_by)
    if (q.order) params.set('order', q.order)
    if (q.limit !== undefined) params.set('limit', String(q.limit))
    if (q.offset !== undefined) params.set('offset', String(q.offset))
    return this.call('GET', '/file-library', { params })
  }

  /** Retirer un fichier de ce qui le cite, par l'écriture ordinaire (le document est modifié, ou la pièce jointe retirée) : ses refus sont ceux de cette écriture. */
  detachFile(target: DetachTarget): Promise<{ detached: 'field' | 'attachment'; version: number | null }> {
    return this.call('POST', '/file-library/detach', { body: target })
  }

  history(doctype: string, name: string, page: { limit?: number; offset?: number } = {}): Promise<HistoryResult> {
    const params = new URLSearchParams()
    if (page.limit !== undefined) params.set('limit', String(page.limit))
    if (page.offset !== undefined) params.set('offset', String(page.offset))
    return this.call('GET', `/history/${encodeURIComponent(doctype)}/${encodeURIComponent(name)}`, { params })
  }

  /** La corbeille du type : ce que l'appelant pouvait lire, plus récent d'abord. */
  trash(doctype: string, page: { limit?: number; offset?: number } = {}): Promise<TrashResult> {
    const params = new URLSearchParams()
    if (page.limit !== undefined) params.set('limit', String(page.limit))
    if (page.offset !== undefined) params.set('offset', String(page.offset))
    return this.call('GET', `/trash/${encodeURIComponent(doctype)}`, { params })
  }

  /** Remet le document à sa place (sous son nom, à son propriétaire) : une création ordinaire, refusée si le monde a changé. */
  restoreTrashed(doctype: string, id: string): Promise<DocRecord> {
    return this.call('POST', `/trash/${encodeURIComponent(doctype)}/${encodeURIComponent(id)}/restore`)
  }

  /** Supprime définitivement (fichiers des champs compris). */
  purgeTrashed(doctype: string, id: string): Promise<void> {
    return this.call('DELETE', `/trash/${encodeURIComponent(doctype)}/${encodeURIComponent(id)}`)
  }

  get(doctype: string, name: string): Promise<DocRecord> {
    return this.call('GET', `/doc/${encodeURIComponent(doctype)}/${encodeURIComponent(name)}`)
  }

  /** `name` : le nom choisi, pour un DocType dont les noms se saisissent (`naming: prompt`). */
  create(doctype: string, data: DocData, name?: string): Promise<DocRecord> {
    return this.call('POST', `/doc/${encodeURIComponent(doctype)}`, { body: name === undefined ? { data } : { data, name } })
  }

  /** Mode développeur : la définition D'ORIGINE d'un type (son YAML), pour la modifier dans le constructeur. */
  devDefinition(doctype: string): Promise<{ doctype: string; owner: string | null; definition: DevDefinition; yaml: string }> {
    return this.call('GET', `/devtools/doctype/${encodeURIComponent(doctype)}`)
  }

  /** Mode développeur : juger une définition comme au chargement d'un plugin (rien n'est enregistré) ; rend son YAML et les grants qu'elle cite. */
  devCheck(definition: DevDefinition): Promise<{ doctype: string; yaml: string; grants: string[] }> {
    return this.call('POST', '/devtools/check', { body: { definition } })
  }

  /** Les DocTypes que l'organisation a définis dans le Desk. */
  customDocTypes(): Promise<{ items: { name: string; definition: DevDefinition }[] }> {
    return this.call('GET', '/doctype-definitions')
  }

  /** Vérifie un DocType d'organisation et ses liens sans l'enregistrer. */
  checkCustomDocType(definition: DevDefinition): Promise<{ name: string; views: string[]; grants: string[] }> {
    return this.call('POST', '/doctype-definitions/check', { body: { definition } })
  }

  /** Enregistre un DocType pour cette organisation. */
  saveCustomDocType(definition: DevDefinition): Promise<{ name: string; definition: DevDefinition; views: string[]; grants: string[] }> {
    return this.call('PUT', '/doctype-definitions', { body: { definition } })
  }

  /** Supprime une définition organisationnelle encore inutilisée. */
  deleteCustomDocType(doctype: string): Promise<void> {
    return this.call('DELETE', `/doctype-definitions/${encodeURIComponent(doctype)}`)
  }

  /** Catalogue de plugin, surcharge de l'organisation et résultat combiné pour l'éditeur de traductions. */
  tenantTranslations(language: string): Promise<{
    language: string
    inherited: { messages: Record<string, string>; context: Record<string, string> }
    organization: { messages: Record<string, string>; context: Record<string, string> }
    catalog: { messages: Record<string, string>; context: Record<string, string> }
  }> {
    return this.call('GET', `/translations/${encodeURIComponent(language)}`)
  }

  saveTenantTranslations(language: string, catalog: { messages: Record<string, string>; context: Record<string, string> }): Promise<{
    language: string
    inherited: { messages: Record<string, string>; context: Record<string, string> }
    organization: { messages: Record<string, string>; context: Record<string, string> }
    catalog: { messages: Record<string, string>; context: Record<string, string> }
  }> {
    return this.call('PUT', `/translations/${encodeURIComponent(language)}`, { body: { catalog } })
  }

  deleteTenantTranslations(language: string): Promise<void> {
    return this.call('DELETE', `/translations/${encodeURIComponent(language)}`)
  }

  pluginReports(): Promise<{ items: { name: string; label: string; doctype: string; filters: string[]; page_size: number }[] }> {
    return this.call('GET', '/reports')
  }

  runPluginReport(name: string, filters: Filters = {}, limit?: number, offset = 0): Promise<PluginReportResult> {
    const query = new URLSearchParams({ filters: JSON.stringify(filters), offset: String(offset) })
    if (limit !== undefined) query.set('limit', String(limit))
    return this.call('GET', `/reports/${encodeURIComponent(name)}?${query}`)
  }

  /** Import CSV : un document par ligne (`insert` crée, `update` met à jour par la colonne `name`), compte rendu ligne à ligne. */
  importCsv(doctype: string, content: string, mode: 'insert' | 'update'): Promise<ImportResult> {
    return this.call('POST', `/import/${encodeURIComponent(doctype)}`, { body: { content, mode } })
  }

  /** Une même action sur plusieurs documents (`update` avec `data`, `delete`, `submit`, `cancel`) : le compte rendu dit, pour chacun, s'il est passé. */
  bulk(doctype: string, action: 'update' | 'delete' | 'submit' | 'cancel', names: readonly string[], data?: Record<string, unknown>): Promise<BulkResult> {
    return this.call('POST', `/bulk/${encodeURIComponent(doctype)}`, { body: data === undefined ? { action, names } : { action, names, data } })
  }

  /** Assigne plusieurs documents à la même personne. */
  assignMany(doctype: string, names: readonly string[], body: { assignee: string; description?: string | null; due_date?: string | null }): Promise<BulkResult> {
    return this.call('POST', `/assign-many/${encodeURIComponent(doctype)}`, { body: { names, ...body } })
  }

  /** Avec qui ce document est partagé (la liste complète pour qui peut l'écrire, son propre partage sinon). */
  shares(doctype: string, name: string): Promise<SharesResult> {
    return this.call('GET', `/shares/${this.doc(doctype, name)}`)
  }

  /** Partager avec un membre (e-mail ou identifiant), en lecture ou en écriture. Partager à nouveau change le niveau. */
  share(doctype: string, name: string, member: string, write: boolean): Promise<{ member: string; write: boolean }> {
    return this.call('POST', `/shares/${this.doc(doctype, name)}`, { body: { member, write } })
  }

  async unshare(doctype: string, name: string, member: string): Promise<void> {
    await this.call('DELETE', `/shares/${this.doc(doctype, name)}`, { params: new URLSearchParams({ member }) })
  }

  /** Les documents qu'on a partagés avec moi, les plus récents d'abord. */
  async sharedWithMe(): Promise<SharedDoc[]> {
    return (await this.call<{ items: SharedDoc[] }>('GET', '/shared-with-me')).items
  }

  /** Les étiquettes d'un document (il faut le lire) ; `can_tag` : l'appelant peut-il en poser ou en retirer (l'écrire). */
  tags(doctype: string, name: string): Promise<{ tags: string[]; can_tag: boolean }> {
    return this.call('GET', `/tags/${this.doc(doctype, name)}`)
  }

  /** Pose et/ou retire des étiquettes en une fois ; répond les étiquettes du document après. */
  async changeTags(doctype: string, name: string, change: { add?: string[]; remove?: string[] }): Promise<string[]> {
    return (await this.call<{ tags: string[] }>('POST', `/tags/${this.doc(doctype, name)}`, { body: change })).tags
  }

  /** Les étiquettes d'une page de liste : un document illisible est absent de la réponse. */
  async tagsOf(doctype: string, names: readonly string[]): Promise<Record<string, string[]>> {
    return (await this.call<{ items: Record<string, string[]> }>('POST', `/tags-of/${encodeURIComponent(doctype)}`, { body: { names } })).items
  }

  /** Les étiquettes en usage et leur nombre de documents, dans les filtres donnés (barre latérale) ou contenant `q` (propositions de saisie). */
  async tagCounts(doctype: string, query: { q?: string; filters?: Filters; limit?: number } = {}): Promise<TagCount[]> {
    const params = new URLSearchParams()
    if (query.q) params.set('q', query.q)
    if (query.filters && Object.keys(query.filters).length) params.set('filters', JSON.stringify(query.filters))
    if (query.limit !== undefined) params.set('limit', String(query.limit))
    return (await this.call<{ items: TagCount[] }>('GET', `/tag-counts/${encodeURIComponent(doctype)}`, { params })).items
  }

  /** Une étiquette existe-t-elle sur un document lisible de ce type ? (Sans elle, la liste n'a pas de groupe « Étiquettes ».) */
  async tagsUsed(doctype: string): Promise<boolean> {
    return (await this.call<{ used: boolean }>('GET', `/tags-used/${encodeURIComponent(doctype)}`)).used
  }

  /** Étiqueter une sélection : chaque document est jugé seul. */
  tagMany(doctype: string, names: readonly string[], change: { add?: string[]; remove?: string[] }): Promise<BulkResult> {
    return this.call('POST', `/tag-many/${encodeURIComponent(doctype)}`, { body: { names, ...change } })
  }

  /** Les documents qui citent celui-ci (par type et par champ), avec leur nombre. */
  async connections(doctype: string, name: string): Promise<Connection[]> {
    return (await this.call<{ items: Connection[] }>('GET', `/connections/${encodeURIComponent(doctype)}/${encodeURIComponent(name)}`)).items
  }

  /** Renomme un brouillon : les documents qui le citent suivent. */
  rename(doctype: string, name: string, newName: string): Promise<DocRecord> {
    return this.call('POST', `/doc/${encodeURIComponent(doctype)}/${encodeURIComponent(name)}/rename`, { body: { new_name: newName } })
  }

  update(doctype: string, name: string, version: number, data: DocData): Promise<DocRecord> {
    return this.call('PUT', `/doc/${encodeURIComponent(doctype)}/${encodeURIComponent(name)}`, { body: { version, data } })
  }

  /** Soumettre : brouillon -> soumis. `version` : celle que le client a lue (comme une modification). */
  /** Ce que l'utilisateur peut faire sur CE document maintenant. Le Desk ne peut pas le deviner : le jeton ne porte pas les
   *  grants, et `not_owner` dépend du document. */
  transitions(doctype: string, name: string): Promise<AvailableTransitions> {
    return this.call('GET', `/transitions/${encodeURIComponent(doctype)}/${encodeURIComponent(name)}`)
  }

  /** Ce que l'utilisateur peut CRÉER depuis ce document (le menu « Créer > »). Le Desk ne juge rien : une source
   *  entièrement servie, ou une cible qu'il ne peut pas créer, n'est pas dans la réponse. */
  mappings(doctype: string, name: string): Promise<AvailableMappings> {
    return this.call('GET', `/mappings/${encodeURIComponent(doctype)}/${encodeURIComponent(name)}`)
  }

  /** Les valeurs d'un brouillon de `doctype` prérempli depuis `source`/`name`. N'écrit RIEN : la fiche s'ouvre non enregistrée. */
  mapped(doctype: string, source: string, name: string): Promise<MappedDraft> {
    return this.call('GET', `/map/${encodeURIComponent(doctype)}/${encodeURIComponent(source)}/${encodeURIComponent(name)}`)
  }

  // ── Impression (process/impression.md) ──────────────────
  /** Les gabarits proposés pour ce type, et si le moteur PDF est là. Le Desk ne choisit rien : le serveur a déjà filtré par les droits. */
  printTemplates(doctype: string): Promise<PrintTemplates> {
    return this.call('GET', `/print-templates/${encodeURIComponent(doctype)}`)
  }

  /** Le document en HTML. Imprimer, c'est LIRE : aucun droit de plus que l'ouverture de la fiche. */
  print(doctype: string, name: string, opts: { template?: string; letterhead?: string } = {}): Promise<PrintedDocument> {
    const params = new URLSearchParams()
    if (opts.template) params.set('template', opts.template)
    if (opts.letterhead) params.set('letterhead', opts.letterhead)
    return this.call('GET', `/print/${encodeURIComponent(doctype)}/${encodeURIComponent(name)}`, { params })
  }

  // ── L'éditeur de gabarits (process/impression.md §10) ───
  /** Ce que l'éditeur ouvre : le gabarit, d'où il vient, et si l'appelant peut l'enregistrer. */
  printOverride(doctype: string, template?: string): Promise<PrintOverride> {
    const params = new URLSearchParams()
    if (template) params.set('template', template)
    return this.call('GET', `/override/print/${encodeURIComponent(doctype)}`, { params })
  }

  /** Enregistre le gabarit de l'organisation. Exige un périmètre d'écriture TOTAL sur le type. */
  savePrintOverride(doctype: string, template: Record<string, unknown>): Promise<{ doctype: string; template: Record<string, unknown> }> {
    return this.call('POST', `/override/print/${encodeURIComponent(doctype)}`, { body: { template } })
  }

  /** Retire le gabarit de l'organisation : celui du plugin, ou le fabriqué, reprend la main. */
  removePrintOverride(doctype: string, template?: string): Promise<{ doctype: string; template: string }> {
    const params = new URLSearchParams()
    if (template) params.set('template', template)
    return this.call('DELETE', `/override/print/${encodeURIComponent(doctype)}`, { params })
  }

  /** L'aperçu d'un gabarit en BROUILLON, non enregistré. N'écrit rien, et ne demande que de lire le document. */
  printPreview(doctype: string, name: string, template: Record<string, unknown>, letterhead?: string): Promise<PrintedDocument> {
    return this.call('POST', `/print-preview/${encodeURIComponent(doctype)}/${encodeURIComponent(name)}`, {
      body: letterhead ? { template, letterhead } : { template },
    })
  }

  /** Dépose une image pour un gabarit de ce type (logo, tampon, signature). Réservé à qui peut enregistrer le gabarit. */
  printImage(doctype: string, file: File): Promise<FileMeta> {
    const body = new FormData()
    body.append('file', file, file.name)
    return this.call('POST', `/print-image/${encodeURIComponent(doctype)}`, { body })
  }

  /** Dépose le FOND PDF d'un gabarit de ce type (le papier préimprimé, imprimé sous le contenu). Même verrou que l'image. */
  printBackground(doctype: string, file: File): Promise<FileMeta> {
    const body = new FormData()
    body.append('file', file, file.name)
    return this.call('POST', `/print-background/${encodeURIComponent(doctype)}`, { body })
  }

  /** Le PDF d'un gabarit en BROUILLON : le seul aperçu qui montre le fond PDF. N'écrit rien, demande de lire le document. */
  async printPreviewPdf(doctype: string, name: string, template: Record<string, unknown>): Promise<{ bytes: Uint8Array; filename: string }> {
    const res = await this.bytes('POST', `/print-preview/${encodeURIComponent(doctype)}/${encodeURIComponent(name)}/pdf`, { body: { template } })
    return { bytes: res.bytes, filename: filenameFromDisposition(res.disposition) ?? `${doctype} ${name}.pdf` }
  }

  /** Les tâches de fond que je peux voir (les miennes, et celles dont je porte le grant), les plus récentes d'abord. */
  async jobs(query: { name?: string; key?: string; status?: JobStatus; limit?: number } = {}): Promise<Job[]> {
    const params = new URLSearchParams()
    if (query.name) params.set('name', query.name)
    if (query.key) params.set('key', query.key)
    if (query.status) params.set('status', query.status)
    if (query.limit) params.set('limit', String(query.limit))
    return (await this.call<{ items: Job[] }>('GET', '/jobs', { params })).items
  }

  /** L'état d'une tâche de fond. */
  job(id: string): Promise<Job> {
    return this.call('GET', `/jobs/${encodeURIComponent(id)}`)
  }

  /** Relance une tâche ÉCHOUÉE. Réservé à qui porte le grant de la tâche. */
  retryJob(id: string): Promise<Job> {
    return this.call('POST', `/jobs/${encodeURIComponent(id)}/retry`)
  }

  // ── Sauvegardes (process/sauvegarde.md) ─────────────────
  /** DÉPOSE une sauvegarde et rend la TÂCHE : une archive dure des secondes, la requête ne l'attend pas. Suivre par `job(id)`.
   *
   * Scellée par `passphrase`, ou par la phrase de la politique (scellée au repos). Une sauvegarde déjà en cours est RENDUE
   * telle quelle (`created: false`) au lieu d'en lancer une seconde.
   */
  runBackup(body: { policy?: string | null; passphrase?: string | null }): Promise<Job & { created?: boolean }> {
    return this.call('POST', '/backups/run', { body })
  }

  /** L'archive chiffrée d'une sauvegarde réussie. N'existe qu'ici : le serveur la relit dans son stockage. */
  async backupArchive(name: string): Promise<{ bytes: Uint8Array; filename: string }> {
    const res = await this.bytes('GET', `/backups/download/${encodeURIComponent(name)}`)
    return { bytes: res.bytes, filename: filenameFromDisposition(res.disposition) ?? `${name}.xdtbk` }
  }

  /** Restaure une archive dans l'organisation COURANTE, qui doit être vierge. Le contenu est envoyé en base64.
   *
   * `allow_foreign` : reprendre l'archive d'une AUTRE organisation. Sans lui le serveur refuse (`backup_foreign_tenant`) —
   * se tromper d'archive pendant une reprise peuplait l'organisation en silence avec les documents d'une autre.
   */
  restoreBackup(body: { content: string; passphrase: string; allow_foreign?: boolean }): Promise<{ tenant: string; documents: number; files: number; tables: Record<string, number> }> {
    return this.call('POST', '/backups/restore', { body })
  }

  async purgeBackup(name: string): Promise<void> {
    await this.call('DELETE', `/backups/${encodeURIComponent(name)}`)
  }

  /** Un document d'exemple pour l'aperçu, ou `null` : le gabarit s'édite alors sans aperçu. */
  printExample(doctype: string): Promise<{ doctype: string; name: string | null }> {
    return this.call('GET', `/print-example/${encodeURIComponent(doctype)}`)
  }

  /**
   * Le PDF du document, en octets.
   *
   * Pourquoi le PDF du SERVEUR et non l'impression du navigateur (qui sait aussi faire un PDF) : une facture est
   * une pièce qui sort de l'entreprise, et deux utilisateurs sur deux navigateurs produiraient deux fichiers
   * différents. Celui du serveur est la référence, le même que celui qu'un traitement joindrait à un e-mail.
   */
  async printPdf(doctype: string, name: string, opts: { template?: string; letterhead?: string } = {}): Promise<{ bytes: Uint8Array; filename: string }> {
    const params = new URLSearchParams()
    if (opts.template) params.set('template', opts.template)
    if (opts.letterhead) params.set('letterhead', opts.letterhead)
    const res = await this.bytes('GET', `/print/${encodeURIComponent(doctype)}/${encodeURIComponent(name)}/pdf`, { params })
    return { bytes: res.bytes, filename: filenameFromDisposition(res.disposition) ?? `${doctype} ${name}.pdf` }
  }

  /** Joue une transition du workflow. Remplace `submit`/`cancel` sur un type qui en a un (le serveur les y refuse). */
  transition(doctype: string, name: string, action: string, version: number): Promise<DocRecord> {
    return this.call('POST', `/doc/${encodeURIComponent(doctype)}/${encodeURIComponent(name)}/transition`, { body: { action, version } })
  }

  submit(doctype: string, name: string, version: number): Promise<DocRecord> {
    return this.call('POST', `/doc/${encodeURIComponent(doctype)}/${encodeURIComponent(name)}/submit`, { body: { version } })
  }

  cancel(doctype: string, name: string, version: number): Promise<DocRecord> {
    return this.call('POST', `/doc/${encodeURIComponent(doctype)}/${encodeURIComponent(name)}/cancel`, { body: { version } })
  }

  /** Une copie en brouillon d'un document annulé. */
  amend(doctype: string, name: string): Promise<DocRecord> {
    return this.call('POST', `/doc/${encodeURIComponent(doctype)}/${encodeURIComponent(name)}/amend`)
  }

  async remove(doctype: string, name: string): Promise<void> {
    await this.call('DELETE', `/doc/${encodeURIComponent(doctype)}/${encodeURIComponent(name)}`)
  }

  /** `docstatus` : les seuls états proposés (ceux qu'admet le lien, voir `allowedDocstatus`) ; absent ou `null` : tous. */
  async search(doctype: string, q: string, limit = 10, docstatus: readonly number[] | null = null, filters?: Record<string, unknown> | null): Promise<SearchItem[]> {
    const params = new URLSearchParams({ q, limit: String(limit) })
    if (docstatus?.length) params.set('docstatus', docstatus.join(','))
    // Les filtres du champ (`link_filters`) : ne proposer que ce que l'écriture acceptera. Le serveur les revérifie de toute façon.
    if (filters && Object.keys(filters).length) params.set('filters', JSON.stringify(filters))
    const res = await this.call<{ items: SearchItem[] }>('GET', `/search/${encodeURIComponent(doctype)}`, { params })
    return res.items
  }

  /** Recherche globale (Awesomebar) : les documents lisibles contenant `q`, tous types confondus. */
  async globalSearch(q: string, limit = 10): Promise<GlobalSearchItem[]> {
    const params = new URLSearchParams({ q, limit: String(limit) })
    const res = await this.call<{ items: GlobalSearchItem[] }>('GET', '/search', { params })
    return res.items
  }

  /** La forêt d'un type arborescent : chaque document lisible rattaché à son parent. */
  async tree(doctype: string): Promise<TreeResult> {
    return this.call('GET', `/tree/${encodeURIComponent(doctype)}`)
  }

  // ── Vues sauvegardées (phase C) ─────────────────────────────
  /** Les vues de liste privées de l'appelant pour ce type. */
  async listViews(doctype: string): Promise<SavedView[]> {
    const res = await this.call<{ items: SavedView[] }>('GET', `/views/${encodeURIComponent(doctype)}`)
    return res.items
  }

  /** Crée ou remplace une vue (`previous` : ancien nom, en cas de renommage). */
  saveView(doctype: string, name: string, body: SavedViewInput): Promise<SavedView> {
    return this.call('POST', `/views/${encodeURIComponent(doctype)}/${encodeURIComponent(name)}`, { body })
  }

  async removeView(doctype: string, name: string): Promise<void> {
    await this.call('DELETE', `/views/${encodeURIComponent(doctype)}/${encodeURIComponent(name)}`)
  }

  // ── Habillages (overrides) ─────────────────────────────────
  /** L'habillage de formulaire du tenant pour ce type (vide s'il n'y en a pas). */
  /** `definition` : ce que le YAML impose à chaque champ (l'éditeur grise d'après lui ce qu'un habillage ne desserre pas). */
  /** `labels` : le libellé de chaque champ selon l'application, que `/meta` ne sert plus quand l'organisation en a donné un. */
  formOverride(doctype: string): Promise<{ doctype: string; config: FormOverride; definition?: Record<string, FieldBase>; labels?: Record<string, string> }> {
    return this.call('GET', `/override/form/${encodeURIComponent(doctype)}`)
  }

  saveFormOverride(doctype: string, config: FormOverride): Promise<{ doctype: string; config: FormOverride }> {
    return this.call('PUT', `/override/form/${encodeURIComponent(doctype)}`, { body: { config } })
  }

  async removeFormOverride(doctype: string): Promise<void> {
    await this.call('DELETE', `/override/form/${encodeURIComponent(doctype)}`)
  }

  /** L'habillage d'automate du tenant pour ce type. `definition` : l'automate du YAML — `/meta` ne montre que celui RESSERRÉ, donc une
   * transition fermée n'y figure plus : l'éditeur a besoin de l'original pour pouvoir la rouvrir (process/programme.md §3.6). */
  /** `grants` : le droit qui ouvre chaque transition (celui du YAML, sinon la convention), pour que l'éditeur dise qui peut la faire. */
  workflowOverride(doctype: string): Promise<{
    doctype: string
    config: WorkflowOverride
    definition: WorkflowDef
    grants?: Record<string, string | null>
    /** Les droits qui peuvent ouvrir une transition ajoutée (ceux que le type déclare), avec leur libellé. */
    grant_choices?: Record<string, string>
    submittable?: boolean
  }> {
    return this.call('GET', `/override/workflow/${encodeURIComponent(doctype)}`)
  }

  saveWorkflowOverride(doctype: string, config: WorkflowOverride): Promise<{ doctype: string; config: WorkflowOverride }> {
    return this.call('PUT', `/override/workflow/${encodeURIComponent(doctype)}`, { body: { config } })
  }

  async removeWorkflowOverride(doctype: string): Promise<void> {
    await this.call('DELETE', `/override/workflow/${encodeURIComponent(doctype)}`)
  }

  /** Le tableau de bord personnalisé d'un type (ses blocs, sans `doctype` : c'est implicite). */
  saveDashboardOverride(doctype: string, config: { blocks: unknown[] }, scope: LayoutScope = 'org'): Promise<{ doctype: string; config: { blocks: unknown[] } }> {
    return this.call('PUT', `/override/dashboard/${encodeURIComponent(doctype)}`, { body: { config }, params: new URLSearchParams({ scope }) })
  }

  async removeDashboardOverride(doctype: string, scope: LayoutScope = 'org'): Promise<void> {
    await this.call('DELETE', `/override/dashboard/${encodeURIComponent(doctype)}`, { params: new URLSearchParams({ scope }) })
  }

  /** `scope` : `user` = ma disposition (il suffit de lire ce qu'elle montre), `org` = celle de toute l'organisation (il faut l'écrire). */
  saveWorkspaceOverride(name: string, config: WorkspaceOverride, scope: LayoutScope = 'org'): Promise<{ name: string; config: WorkspaceOverride }> {
    return this.call('PUT', `/override/workspace/${encodeURIComponent(name)}`, { body: { config }, params: new URLSearchParams({ scope }) })
  }

  async removeWorkspaceOverride(name: string, scope: LayoutScope = 'org'): Promise<void> {
    await this.call('DELETE', `/override/workspace/${encodeURIComponent(name)}`, { params: new URLSearchParams({ scope }) })
  }

  // ── Interne ─────────────────────────────────────────────
  protected async call<T>(method: HttpMethod, path: string, opts: { params?: URLSearchParams; body?: unknown; retried?: boolean } = {}): Promise<T> {
    const { baseUrl, token, tenant } = this.context()
    const query = opts.params && [...opts.params.keys()].length ? `?${opts.params.toString()}` : ''
    const headers: Record<string, string> = { Accept: 'application/json' }
    if (token) headers.Authorization = `Bearer ${token}`
    if (tenant) headers['X-Tenant-ID'] = tenant
    headers['Accept-Language'] = language // les libellés des types (`/meta`, espaces) dans la langue de la page
    if (opts.body !== undefined && !(typeof FormData !== 'undefined' && opts.body instanceof FormData)) headers['Content-Type'] = 'application/json'
    const res: HttpResponse = await this.transport.request({
      method,
      url: `${baseUrl}${path}${query}`,
      headers,
      ...(opts.body !== undefined ? { body: opts.body } : {}),
    })
    if (res.status >= 200 && res.status < 300) return res.json as T
    const err = normalizeError(res.status, res.json)
    if (res.status === 401) {
      // Jeton périmé : on tente de le renouveler (une seule fois, sinon une session révoquée bouclerait) avant d'abandonner.
      if ((await this.onUnauthorized()) === true && !opts.retried) return this.call(method, path, { ...opts, retried: true })
    }
    throw err
  }

  /** Comme `call`, mais la réponse est un FICHIER (le PDF d'un document). Un échec reste une erreur JSON ordinaire. */
  protected async bytes(
    method: HttpMethod,
    path: string,
    opts: { params?: URLSearchParams; body?: unknown; retried?: boolean } = {},
  ): Promise<{ bytes: Uint8Array; contentType: string; disposition: string }> {
    const { baseUrl, token, tenant } = this.context()
    const query = opts.params && [...opts.params.keys()].length ? `?${opts.params.toString()}` : ''
    const headers: Record<string, string> = { Accept: '*/*' }
    if (opts.body !== undefined) headers['Content-Type'] = 'application/json'
    if (token) headers.Authorization = `Bearer ${token}`
    if (tenant) headers['X-Tenant-ID'] = tenant
    headers['Accept-Language'] = language // les libellés des types (`/meta`, espaces) dans la langue de la page
    const res = await this.transport.request({ method, url: `${baseUrl}${path}${query}`, headers, binary: true, ...(opts.body !== undefined ? { body: opts.body } : {}) })
    if (res.status >= 200 && res.status < 300 && res.bytes) {
      return { bytes: res.bytes, contentType: res.contentType ?? '', disposition: res.disposition ?? '' }
    }
    const err = normalizeError(res.status, res.json)
    if (res.status === 401 && (await this.onUnauthorized()) === true && !opts.retried) {
      return this.bytes(method, path, { ...opts, retried: true })
    }
    throw err
  }
}

/**
 * Le nom de fichier que le serveur propose (`Content-Disposition`). On lit `filename*` (RFC 5987, encodé en
 * pourcents) avant `filename`, qui est la version ASCII dégradée : un nom accentué doit arriver intact.
 */
export function filenameFromDisposition(disposition: string): string | null {
  const utf8 = /filename\*\s*=\s*UTF-8''([^;]+)/i.exec(disposition)
  if (utf8) {
    try {
      return decodeURIComponent(utf8[1]!.trim()) || null
    } catch {
      /* un encodage abîmé : on retombe sur le nom ASCII */
    }
  }
  const ascii = /filename\s*=\s*"([^"]*)"/i.exec(disposition) ?? /filename\s*=\s*([^;]+)/i.exec(disposition)
  return ascii ? ascii[1]!.trim() || null : null
}

/**
 * Les routes HTTP d'un PLUGIN (pas celles de xcore-doctype), avec la même session : jeton, organisation, renouvellement sur un 401.
 * C'est le `plugin` qu'une extension du Desk reçoit (D28) : `desk.plugin.get('/pipeline')` appelle `<préfixe>/<plugin>/pipeline`.
 */
export class PluginClient {
  private readonly raw: RawClient

  constructor(transport: Transport, context: () => ClientContext, onUnauthorized?: () => boolean | Promise<boolean> | void) {
    this.raw = new RawClient(transport, context, onUnauthorized)
  }

  get<T = unknown>(path: string, query?: Record<string, string | number | boolean>): Promise<T> {
    const params = new URLSearchParams()
    for (const [k, v] of Object.entries(query ?? {})) params.set(k, String(v))
    return this.raw.request('GET', pluginPath(path), { params })
  }

  post<T = unknown>(path: string, body?: unknown): Promise<T> {
    return this.raw.request('POST', pluginPath(path), body === undefined ? {} : { body })
  }

  put<T = unknown>(path: string, body?: unknown): Promise<T> {
    return this.raw.request('PUT', pluginPath(path), body === undefined ? {} : { body })
  }

  patch<T = unknown>(path: string, body?: unknown): Promise<T> {
    return this.raw.request('PATCH', pluginPath(path), body === undefined ? {} : { body })
  }

  delete<T = unknown>(path: string): Promise<T> {
    return this.raw.request('DELETE', pluginPath(path))
  }
}

/** Le transport authentifié d'`ApiClient` (jeton, organisation, renouvellement), sans ses méthodes de documents. */
class RawClient extends ApiClient {
  request<T>(method: HttpMethod, path: string, opts: { params?: URLSearchParams; body?: unknown } = {}): Promise<T> {
    return this.call(method, path, opts)
  }
}

/**
 * Un chemin RELATIF au plugin : jamais une URL, jamais une remontée vers les routes d'un autre plugin. Jugé comme le lira le parseur
 * d'URL du navigateur (WHATWG) : il retire tabulations et sauts de ligne, lit `%2e%2e` comme `..`, et un `..` suivi de `?` remonte aussi.
 */
function pluginPath(path: string): string {
  const p = path.startsWith('/') ? path : `/${path}`
  const bad = () => new TypeError(`chemin de plugin invalide : ${path}`)
  if (/[\u0000-\u001f\u007f\\#]/.test(p) || p.startsWith('//') || /^\/[a-z][a-z0-9+.-]*:/i.test(p)) throw bad()
  const pathname = p.split('?', 1)[0]!
  for (const segment of pathname.split('/')) {
    let decoded: string
    try {
      decoded = decodeURIComponent(segment)
    } catch {
      throw bad()
    }
    if (decoded === '.' || decoded === '..' || decoded.includes('/') || decoded.includes('\\')) throw bad()
  }
  return p
}

/** La racine des routes d'un plugin : celle de xcore-doctype (`/app/xcore-doctype`) donne le préfixe d'xcore (`/app`). */
export function pluginBase(apiBase: string, plugin: string): string {
  const i = apiBase.lastIndexOf('/')
  return `${i >= 0 ? apiBase.slice(0, i) : ''}/${plugin}`
}

