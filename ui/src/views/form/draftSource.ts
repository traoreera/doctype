import type { LocationQuery } from 'vue-router'
import type { ApiClient } from '@/lib/api'
import { duplicateValues, type Values } from '@/lib/form'
import type { DocTypeMeta } from '@/lib/types'

/** Le document dont un formulaire NEUF tire ses valeurs, nommé par l'adresse : « Créer depuis » (`?from=<Type>/<nom>`) ou « Dupliquer » (`?copy=<nom>`). */
export type DraftSource = { kind: 'map'; doctype: string; name: string } | { kind: 'copy'; name: string }

/** `null` : un formulaire vierge (rien de demandé, ou une source mal écrite). */
export function draftSource(query: LocationQuery): DraftSource | null {
  // « Créer depuis » (process/mapper.md) : les valeurs viennent du SERVEUR (il seul connaît le reste à faire), pas de l'URL : un
  // rechargement les retrouve.
  const from = typeof query.from === 'string' ? query.from : ''
  if (from) {
    const cut = from.indexOf('/')
    const [doctype, name] = cut < 0 ? ['', ''] : [from.slice(0, cut), from.slice(cut + 1)]
    return doctype && name ? { kind: 'map', doctype, name } : null
  }
  const copy = typeof query.copy === 'string' ? query.copy : ''
  return copy ? { kind: 'copy', name: copy } : null
}

/** Ce que la source a donné. Sans `values`, le formulaire s'ouvre vierge ; `error` est à dire à l'utilisateur. */
export interface Draft {
  values?: Values
  copiedFrom?: string
  mappedFrom?: { doctype: string; name: string }
  error?: unknown
}

export async function readDraft(api: ApiClient, m: DocTypeMeta, doctype: string, source: DraftSource): Promise<Draft> {
  if (source.kind === 'map') {
    try {
      const draft = await api.mapped(doctype, source.doctype, source.name)
      return { values: draft.values as Values, mappedFrom: { doctype: source.doctype, name: source.name } }
    } catch (error) {
      return { error }
    }
  }
  try {
    const original = await api.get(doctype, source.name)
    return { values: duplicateValues(m, original), copiedFrom: original.name }
  } catch {
    return {} // la source a disparu : un formulaire vierge vaut mieux qu'une erreur
  }
}
