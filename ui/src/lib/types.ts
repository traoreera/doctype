/**
 * Formes des réponses de l'API de xcore-doctype (voir process/doctype.md §10 et src/xcore_doctype/document.py).
 *
 * Rangées par domaine dans `types/` ; ce module les réunit, et c'est lui qu'on importe (`@/lib/types`) : l'endroit où une forme est
 * rangée peut changer sans toucher ceux qui s'en servent.
 */
export * from './types/fields'
export * from './types/meta'
export * from './types/documents'
export * from './types/workflow'
export * from './types/overrides'
export * from './types/workspaces'
export * from './types/reports'
export * from './types/printing'
export * from './types/files'
export * from './types/collaboration'
export * from './types/organisation'
export * from './types/jobs'
export * from './types/notifications'
