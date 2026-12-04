import { describe, expect, it } from 'vitest'
import { asDeskError } from '@/desktop/tauri'
import { ApiError } from '@/lib/api'
import { NetworkError } from '@/lib/transport'

/**
 * Un refus du PROCESSUS arrive aux écrans sous la forme qu'ils connaissent déjà (traoreera/doctype#73).
 *
 * Les commandes Rust ne rendent jamais de chaîne nue : la page perdrait le statut et devrait deviner d'après le texte.
 * Elles rendent `{status, code, message}` — la forme d'un refus du serveur —, et c'est ici que ça redevient une
 * `ApiError` ou une `NetworkError`. Conséquence : aucun écran ne sait qu'il y a un Rust ; `describeError`, le contrôle
 * de licence et la reprise après 401 se comportent pareil sur bureau et sur le web.
 */
describe('un refus du processus se lit comme un refus du serveur', () => {
  it('le refus du SERVEUR garde son statut, son code et son message', () => {
    const e = asDeskError({ status: 422, code: 'link_not_found', message: "Article introuvable : 'X'" })
    expect(e).toBeInstanceOf(ApiError)
    const api = e as ApiError
    expect([api.status, api.code, api.message]).toEqual([422, 'link_not_found', "Article introuvable : 'X'"])
  })

  it('le contrôle de licence reste reconnaissable : c’est ce qui dit quoi faire plutôt qu’« interdit »', () => {
    const e = asDeskError({ status: 402, code: 'module_not_in_plan', message: 'Le module « crm » n’est pas inclus.' }) as ApiError
    expect(e.isModuleNotLicensed).toBe(true)
    expect(e.message).toBe('Le module « crm » n’est pas inclus.')
  })

  it('statut 0 : rien n’est parti, c’est une panne de réseau et chaque écran sait déjà la dire', () => {
    const e = asDeskError({ status: 0, code: 'desktop_refused', message: 'Adresse refusée : « https://ailleurs.example »' })
    expect(e).toBeInstanceOf(NetworkError)
    expect((e as NetworkError).message).toContain('ailleurs.example')
  })

  it('ce qui n’est pas un refus du processus passe inchangé', () => {
    const boom = new TypeError('x')
    expect(asDeskError(boom)).toBe(boom)
    expect(asDeskError('une chaîne')).toBe('une chaîne')
    expect(asDeskError({ message: 'sans code ni statut' })).toEqual({ message: 'sans code ni statut' })
  })
})
