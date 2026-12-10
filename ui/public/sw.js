/*
 * Service worker du Desk web : il met en cache les fichiers STATIQUES du build, et rien d'autre.
 *
 * Jamais interceptés : les requêtes non GET, les autres origines, `config.json`, l'API (`…/app/…`, hors du dossier du Desk),
 * les extensions (`ext/`), les fichiers téléversés, et tout ce qui porte un jeton. Le sw ne lit ni n'écrit de données de l'organisation.
 *
 * - `assets/` (nommés d'après leur contenu) : cache d'abord, sans limite de temps — une même URL a toujours le même contenu.
 * - `shared/` (vue.js, sdk.js : noms FIXES, réécrits à chaque build) et l'index : réseau d'abord, le cache seulement hors ligne.
 *
 * Le sw n'est enregistré que par la page web (`src/main.ts`), jamais par l'application de bureau.
 */
const CACHE = 'desk-static-v1'

// À l'installation : la coquille du Desk (son index et les fichiers qu'il charge tout de suite) part dans le cache. Sans cela, la
// première visite — faite avant que le sw ne contrôle la page — ne mettrait rien en cache, et le Desk ne s'ouvrirait pas hors ligne.
// Un fichier qui manque n'empêche pas l'installation : il sera mis en cache à son premier usage.
self.addEventListener('install', (event) => {
  event.waitUntil(precache().catch(() => { }).then(() => self.skipWaiting()))
})

async function precache() {
  const cache = await caches.open(CACHE)
  const index = await fetch(SCOPE, { cache: 'no-cache' })
  if (!index.ok) return
  await cache.put(SCOPE, index.clone())
  const html = await index.text()
  // Les chemins que l'index cite : scripts, feuilles de style, modules partagés de l'import map (relatifs, `./assets/…`).
  const files = new Set([...html.matchAll(/["'(]((?:\.\/)?(?:assets|shared)\/[^"'\s)<>]+)/g)].map((m) => new URL(m[1], SCOPE).href))
  for (const href of files) {
    const response = await fetch(href)
    if (response.ok && response.type === 'basic') await cache.put(href, response)
  }
}
·
self.addEventListener('activate', (event) => {
  event.waitUntil(
    caches
      .keys()
      .then((keys) => Promise.all(keys.filter((k) => k.startsWith('desk-static-') && k !== CACHE).map((k) => caches.delete(k))))
      .then(() => self.clients.claim()),
  )
})

// Le dossier du Desk : là où le sw a été enregistré (son « scope »). Hors de ce dossier, rien n'est touché.
const SCOPE = self.registration.scope

function inside(url) {
  return url.origin === self.location.origin && url.href.startsWith(SCOPE)
}

async function cacheFirst(request) {
  const cache = await caches.open(CACHE)
  const hit = await cache.match(request)
  if (hit) return hit
  const response = await fetch(request)
  if (response.ok && response.type === 'basic') await cache.put(request, response.clone())
  return response
}

async function networkFirst(request) {
  const cache = await caches.open(CACHE)
  try {
    const response = await fetch(request)
    if (response.ok && response.type === 'basic') await cache.put(request, response.clone())
    return response
  } catch (error) {
    const hit = await cache.match(request)
    if (hit) return hit
    throw error
  }
}

self.addEventListener('fetch', (event) => {
  const { request } = event
  if (request.method !== 'GET') return
  const url = new URL(request.url)
  if (!inside(url)) return
  const rest = url.href.slice(SCOPE.length)
  if (rest.startsWith('assets/')) {
    event.respondWith(cacheFirst(request))
  } else if (rest.startsWith('shared/') || rest === '' || rest === 'index.html') {
    event.respondWith(networkFirst(request))
  }
  // Tout le reste (config.json, API, ext/, fichiers) : pas d'appel à respondWith, le navigateur répond seul.
})
