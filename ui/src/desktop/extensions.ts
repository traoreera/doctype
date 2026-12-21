/**
 * L'importeur d'extensions (D28) de l'application de bureau.
 *
 * Pourquoi pas `import(url)` comme le navigateur : la CSP de la WebView (`tauri.conf.json`) n'autorise des scripts que
 * depuis `'self'`, `http://127.0.0.1:8080` et `blob:` — jamais depuis l'origine https d'un serveur de production.
 * L'import direct fonctionne donc en développement local et est REFUSÉ partout ailleurs : les extensions d'un ERP
 * déployé n'auraient jamais démarré dans l'application de bureau.
 *
 * La source, elle, passe par le `Transport` — donc par `api_request`, qui revérifie l'origine côté Rust et pose le
 * jeton du coffre. Le module entre ensuite par une URL `blob:` : aucun script distant n'est jamais chargé par la
 * WebView, la CSP reste étroite, et les imports nus (`vue`, `@xcore-doctype/desk`) se résolvent par l'import map du
 * document comme avant. Les extensions sont des fichiers uniques sans import relatif ; un module qui en ferait un
 * verrait son import échouer — le repli `import(url)` ci-dessous couvre ce cas tant que la CSP l'autorise (développement).
 */
import type { Transport } from '@/lib/transport'
import type { Importer } from '@/extensions/loader'

export function nativeImporter(transport: Transport): Importer {
  return async (url) => {
    const r = await transport.request({ method: 'GET', url, headers: { Accept: '*/*' }, binary: true })
    if (r.status < 200 || r.status >= 300) throw new Error(`extension injoignable : HTTP ${r.status} (${url})`)
    if (!r.bytes?.length) throw new Error(`extension vide ou illisible (${url})`)
    const objectUrl = URL.createObjectURL(new Blob([r.bytes as BlobPart], { type: 'text/javascript' }))
    try {
      return await import(/* @vite-ignore */ objectUrl)
    } catch (e) {
      // Repli pour un WebView qui refuserait les modules blob: ou une extension au-delà du fichier unique :
      // l'import direct reste possible quand la CSP l'autorise (serveur local de développement).
      try {
        return await import(/* @vite-ignore */ url)
      } catch {
        throw e
      }
    } finally {
      URL.revokeObjectURL(objectUrl)
    }
  }
}
