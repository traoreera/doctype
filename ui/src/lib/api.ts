import type { AggregateQuery, AggregateResult, AssignmentItem, AssignmentStatus, AttachmentItem, AvailableMappings, AvailableTransitions, BulkResult, Collab, CommentItem, Connection, DetachTarget, DocData, DocRecord, DocTypeMeta, DocTypeSummary, FieldBase, FileLibraryQuery, FileLibraryResult, FileLink, FileMeta, Filters, FormOverride, GlobalSearchItem, HistoryResult, ImportResult, Job, JobStatus, LayoutScope, ListQuery, ListResult, MappedDraft, NotificationChoices, OrgPreferences, Person, PluginReportResult, PrintedDocument, PrintOverride, PrintTemplates, RuleTryInput, RuleTryResult, SavedView, SavedViewInput, SearchItem, SharedDoc, SharesResult, TagCount, TenantTranslations, TranslationCatalog, TrashResult, TreeResult, WorkflowDef, WorkflowOverride, Workspace, WorkspaceOverride } from './types'
import type { DevDefinition } from './doctypebuilder'
import { AuthenticatedClient, filenameFromDisposition } from './api/client'

export { filenameFromDisposition, type ClientContext } from './api/client'
export { ApiError, normalizeError, type ApiErrorDetail } from './api/errors'
export { PluginClient, pluginBase } from './api/plugin'

/**
 * L'API de xcore-doctype : une méthode par route, rangées par domaine. Chacune ne fait que nommer sa route et ses paramètres : l'envoi, le
 * jeton et le renouvellement sont dans `AuthenticatedClient`. Une seule classe, longue mais plate : c'est l'inventaire des routes que le
 * Desk emploie, et le seul objet que les écrans (et les doublures des tests) connaissent.
 */
export interface InstanceBackup {
  at: string
  keep: number
  folder: string
  next: string
  last: { date: string; folder: string; size: number } | null
  copy: { to: string; ok: boolean; error?: string } | null
  failure: { date: string; error: string; tries: number } | null
  /** À qui un échec s'écrit (`alert_email`), et pourquoi l'e-mail ne partirait pas. Absent ou `null` : personne n'est prévenu. */
  alert?: { to: string[]; unavailable: string | null } | null
}

export class ApiClient extends AuthenticatedClient {
  // ── Préférences et traductions ──────────────────────────────────
  /** Nom, logo, couleur et format de date de l'organisation : lisibles par tout utilisateur identifié (les réglages, eux, par un administrateur). */
  preferences(): Promise<OrgPreferences> {
    return this.call('GET', '/preferences')
  }

  /** Choisir SA langue (`null` : suivre celle de l'organisation). Le Desk recharge ensuite la page. */
  setMyLanguage(language: string | null): Promise<{ my_language: string | null }> {
    return this.call('PUT', '/preferences/language', { body: { language } })
  }

  /** Catalogue de plugin, surcharge de l'organisation et résultat combiné pour l'éditeur de traductions. */
  tenantTranslations(language: string): Promise<TenantTranslations> {
    return this.call('GET', `/translations/${encodeURIComponent(language)}`)
  }

  saveTenantTranslations(language: string, catalog: TranslationCatalog): Promise<TenantTranslations> {
    return this.call('PUT', `/translations/${encodeURIComponent(language)}`, { body: { catalog } })
  }

  deleteTenantTranslations(language: string): Promise<void> {
    return this.call('DELETE', `/translations/${encodeURIComponent(language)}`)
  }

  // ── Métadonnées ─────────────────────────────────────────────────
  doctypes(): Promise<DocTypeSummary[]> {
    return this.call('GET', '/meta')
  }

  meta(doctype: string): Promise<DocTypeMeta> {
    return this.call('GET', `/meta/${encodeURIComponent(doctype)}`)
  }

  workspaces(): Promise<Workspace[]> {
    return this.call('GET', '/workspaces')
  }

  /** Les extensions JavaScript du Desk (D28) que l'appelant peut voir : le serveur ne garde que celles de son plugin en écriture. */
  deskExtensions(): Promise<{ items: string[] }> {
    return this.call('GET', '/extensions')
  }

  // ── Lire des documents ──────────────────────────────────────────
  list(doctype: string, q: ListQuery = {}): Promise<ListResult> {
    const params = new URLSearchParams()
    if (q.filters && Object.keys(q.filters).length) params.set('filters', JSON.stringify(q.filters))
    if (q.order_by) params.set('order_by', q.order_by)
    if (q.order) params.set('order', q.order)
    if (q.limit !== undefined) params.set('limit', String(q.limit))
    if (q.offset !== undefined) params.set('offset', String(q.offset))
    return this.call('GET', `/list/${encodeURIComponent(doctype)}`, { params })
  }

  get(doctype: string, name: string): Promise<DocRecord> {
    return this.call('GET', `/doc/${encodeURIComponent(doctype)}/${encodeURIComponent(name)}`)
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

  /** Les documents qui citent celui-ci (par type et par champ), avec leur nombre. */
  async connections(doctype: string, name: string): Promise<Connection[]> {
    return (await this.call<{ items: Connection[] }>('GET', `/connections/${encodeURIComponent(doctype)}/${encodeURIComponent(name)}`)).items
  }

  history(doctype: string, name: string, page: { limit?: number; offset?: number } = {}): Promise<HistoryResult> {
    const params = new URLSearchParams()
    if (page.limit !== undefined) params.set('limit', String(page.limit))
    if (page.offset !== undefined) params.set('offset', String(page.offset))
    return this.call('GET', `/history/${encodeURIComponent(doctype)}/${encodeURIComponent(name)}`, { params })
  }

  pluginReports(): Promise<{ items: { name: string; label: string; doctype: string; filters: string[]; page_size: number }[] }> {
    return this.call('GET', '/reports')
  }

  runPluginReport(name: string, filters: Filters = {}, limit?: number, offset = 0): Promise<PluginReportResult> {
    const query = new URLSearchParams({ filters: JSON.stringify(filters), offset: String(offset) })
    if (limit !== undefined) query.set('limit', String(limit))
    return this.call('GET', `/reports/${encodeURIComponent(name)}?${query}`)
  }

  // ── Écrire des documents ────────────────────────────────────────
  /** `name` : le nom choisi, pour un DocType dont les noms se saisissent (`naming: prompt`). */
  create(doctype: string, data: DocData, name?: string): Promise<DocRecord> {
    return this.call('POST', `/doc/${encodeURIComponent(doctype)}`, { body: name === undefined ? { data } : { data, name } })
  }

  update(doctype: string, name: string, version: number, data: DocData): Promise<DocRecord> {
    return this.call('PUT', `/doc/${encodeURIComponent(doctype)}/${encodeURIComponent(name)}`, { body: { version, data } })
  }

  /** Renomme un brouillon : les documents qui le citent suivent. */
  rename(doctype: string, name: string, newName: string): Promise<DocRecord> {
    return this.call('POST', `/doc/${encodeURIComponent(doctype)}/${encodeURIComponent(name)}/rename`, { body: { new_name: newName } })
  }

  async remove(doctype: string, name: string): Promise<void> {
    await this.call('DELETE', `/doc/${encodeURIComponent(doctype)}/${encodeURIComponent(name)}`)
  }

  /** Une même action sur plusieurs documents (`update` avec `data`, `delete`, `submit`, `cancel`) : le compte rendu dit, pour chacun, s'il est passé. */
  bulk(doctype: string, action: 'update' | 'delete' | 'submit' | 'cancel', names: readonly string[], data?: Record<string, unknown>): Promise<BulkResult> {
    return this.call('POST', `/bulk/${encodeURIComponent(doctype)}`, { body: data === undefined ? { action, names } : { action, names, data } })
  }

  /** Import CSV : un document par ligne (`insert` crée, `update` met à jour par la colonne `name`), compte rendu ligne à ligne. */
  importCsv(doctype: string, content: string, mode: 'insert' | 'update'): Promise<ImportResult> {
    return this.call('POST', `/import/${encodeURIComponent(doctype)}`, { body: { content, mode } })
  }

  // ── Cycle de vie : soumettre, annuler, faire avancer, créer depuis ───
  /** Soumettre : brouillon -> soumis. `version` : celle que le client a lue (comme une modification). */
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

  /** Ce que l'utilisateur peut faire sur CE document maintenant. Le Desk ne peut pas le deviner : le jeton ne porte pas les
   *  grants, et `not_owner` dépend du document. */
  transitions(doctype: string, name: string): Promise<AvailableTransitions> {
    return this.call('GET', `/transitions/${encodeURIComponent(doctype)}/${encodeURIComponent(name)}`)
  }

  /** Joue une transition du workflow. Remplace `submit`/`cancel` sur un type qui en a un (le serveur les y refuse). */
  transition(doctype: string, name: string, action: string, version: number): Promise<DocRecord> {
    return this.call('POST', `/doc/${encodeURIComponent(doctype)}/${encodeURIComponent(name)}/transition`, { body: { action, version } })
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

  // ── Corbeille ───────────────────────────────────────────────────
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

  // ── Fichiers ────────────────────────────────────────────────────
  /** Déposer un fichier pour un champ Image ou Attach. Retourne son identifiant, que le document citera. */
  upload(doctype: string, fieldname: string, file: File): Promise<FileMeta> {
    const body = new FormData()
    body.append('file', file, file.name)
    return this.call('POST', `/upload/${encodeURIComponent(doctype)}/${encodeURIComponent(fieldname)}`, { body })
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

  // ── Collaboration : commentaires, assignations, pièces jointes ───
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

  /** Assigne plusieurs documents à la même personne. */
  assignMany(doctype: string, names: readonly string[], body: { assignee: string; description?: string | null; due_date?: string | null }): Promise<BulkResult> {
    return this.call('POST', `/assign-many/${encodeURIComponent(doctype)}`, { body: { names, ...body } })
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

  /** Ce que l'organisation peut utiliser pour prévenir (canaux, e-mail), et si l'appelant peut écrire à un membre sans citer de document. */
  notificationChoices(): Promise<NotificationChoices> {
    return this.call('GET', '/notification-choices')
  }

  /**
   * Prévenir des membres (identifiants ou e-mails, 50 au plus) : leur cloche sonne. Avec `doctype` et `name`, il suffit de LIRE le document et le
   * message y mène ; sans document, il faut le droit d'écrire une règle de notification. L'expéditeur est écrit par le serveur.
   */
  notify(body: { users: readonly string[]; message: string; title?: string; doctype?: string; name?: string }): Promise<{ sent: number }> {
    return this.call('POST', '/notify', { body })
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

  // ── Partages et étiquettes ──────────────────────────────────────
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

  // ── Impression (process/impression.md) ──────────────────────────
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

  // ── L'éditeur de gabarits (process/impression.md §10) ───────────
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

  /** Un document d'exemple pour l'aperçu, ou `null` : le gabarit s'édite alors sans aperçu. */
  printExample(doctype: string): Promise<{ doctype: string; name: string | null }> {
    return this.call('GET', `/print-example/${encodeURIComponent(doctype)}`)
  }

  /** L'aperçu d'un gabarit en BROUILLON, non enregistré. N'écrit rien, et ne demande que de lire le document. */
  printPreview(doctype: string, name: string, template: Record<string, unknown>, letterhead?: string): Promise<PrintedDocument> {
    return this.call('POST', `/print-preview/${encodeURIComponent(doctype)}/${encodeURIComponent(name)}`, {
      body: letterhead ? { template, letterhead } : { template },
    })
  }

  /** Le PDF d'un gabarit en BROUILLON : le seul aperçu qui montre le fond PDF. N'écrit rien, demande de lire le document. */
  async printPreviewPdf(doctype: string, name: string, template: Record<string, unknown>): Promise<{ bytes: Uint8Array; filename: string }> {
    const res = await this.bytes('POST', `/print-preview/${encodeURIComponent(doctype)}/${encodeURIComponent(name)}/pdf`, { body: { template } })
    return { bytes: res.bytes, filename: filenameFromDisposition(res.disposition) ?? `${doctype} ${name}.pdf` }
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

  // ── Vues sauvegardées (phase C) ─────────────────────────────────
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

  // ── Habillages (overrides) ──────────────────────────────────────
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

  // ── Constructeur de DocTypes : mode développeur, types de l'organisation ───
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

  // ── Nœuds de l'éditeur d'automatisations ────────────────────────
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

  // ── Tâches de fond ──────────────────────────────────────────────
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

  // ── Règles de notification ──────────────────────────────────────
  /** Essayer une règle, enregistrée ou non : qui serait prévenu, de quoi, ou pourquoi rien ne partirait. `send` n'écrit qu'à l'appelant. */
  tryNotificationRule(body: RuleTryInput): Promise<RuleTryResult> {
    return this.call('POST', '/notification-rules/try', { body })
  }

  // ── Sauvegardes (process/sauvegarde.md) ─────────────────────────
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
  restoreBackup(body: { content: string; passphrase: string; allow_foreign?: boolean }): Promise<{ tenant: string; documents: number; files: number; tables: Record<string, number>; left_out?: { api_keys?: number; jobs?: number } }> {
    return this.call('POST', '/backups/restore', { body })
  }

  /** La sauvegarde de nuit de l'INSTANCE (administrateur de la plateforme) ; `null` : elle est éteinte. */
  async instanceBackup(): Promise<InstanceBackup | null> {
    return (await this.call<{ nightly: InstanceBackup | null }>('GET', '/instance/backup')).nightly
  }

  async purgeBackup(name: string): Promise<void> {
    await this.call('DELETE', `/backups/${encodeURIComponent(name)}`)
  }
}
