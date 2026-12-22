/** L'impression (process/impression.md) : les gabarits proposés, celui que l'éditeur ouvre, le document rendu. */
import type { DocData } from './documents'
import type { FieldMeta } from './fields'
import type { ChildMeta } from './meta'

/** Un gabarit d'impression proposé pour un type. `source` dit d'où il vient : seul « organisation » s'édite. */
export interface PrintTemplateChoice {
  name: string
  label: string
  source: 'organisation' | 'plugin' | 'fabriqué'
}

/** Ce que le menu « Imprimer » propose. `pdf` : le moteur est installé côté serveur (sinon, l'aperçu seul). */
export interface PrintTemplates {
  doctype: string
  default: string
  pdf: boolean
  templates: PrintTemplateChoice[]
}

/** Ce que l'éditeur de gabarits ouvre (§10). `editable` : l'appelant peut ENREGISTRER (périmètre d'écriture total). */
export interface PrintOverride {
  doctype: string
  template: Record<string, unknown>
  source: 'organisation' | 'plugin' | 'fabriqué'
  editable: boolean
  templates: PrintTemplateChoice[]
  /**
   * Un ÉTAT (`<plugin>.<état>` : une balance, un livre de paie — des données calculées, pas un document) n'a pas de `/meta` :
   * le serveur joint ici ses champs, dans la forme d'un méta réduite à ce que l'éditeur lit, et ses données d'exemple.
   */
  data_source?: { name: string; label: string; fields: FieldMeta[]; children: Record<string, ChildMeta> }
  example?: DocData
}

/** Le document rendu en HTML. `background` : un fond PDF complète ce rendu, mais seulement dans le PDF. */
export interface PrintedDocument {
  doctype: string
  name: string
  template: string
  html: string
  background: boolean
}
