/** Les refus du serveur, ramenés à UNE forme (`ApiError`) que tout le Desk sait lire. */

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
