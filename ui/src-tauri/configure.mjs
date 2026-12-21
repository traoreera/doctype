#!/usr/bin/env node
/**
 * Régler le SERVEUR d'une construction de l'application de bureau — ses fichiers de configuration, écrits ensemble :
 *
 *   pnpm desktop:configure https://erp.exemple.fr/app/xcore-doctype/desk/ [--extensions] [--no-realtime] [--login=<url du service de connexion>]
 *
 * - `desk.json` : ce que la page lit au démarrage (`ui/src/desktop/config.ts`, mêmes règles : https, ou http vers la machine elle-même) ;
 * - `capabilities/server.json` : la portée réseau du processus (`http:default`), seule origine que le transport natif peut joindre ;
 * - `tauri.conf.json` : l'origine permise par `script-src` si les extensions distantes sont activées.
 *
 * Les tenir d'accord à la main est possible ; les écrire d'un geste évite l'application qui démarre sur « serveur injoignable » parce
 * que la portée nomme encore l'ancien. Sans argument : affiche le réglage courant et vérifie qu'ils s'accordent (code 1 sinon).
 */
import { readFileSync, writeFileSync } from 'node:fs'
import { fileURLToPath } from 'node:url'

const at = (name) => fileURLToPath(new URL(name, import.meta.url))
const LOOPBACK = new Set(['localhost', '127.0.0.1', '[::1]'])
const fail = (message) => {
  console.error(`✗ ${message}`)
  process.exit(1)
}
const scriptSources = (config) => {
  const directive = config.app.security.csp.split(';').map((part) => part.trim()).find((part) => part.startsWith('script-src '))
  return directive ? directive.split(/\s+/).slice(1) : null
}
const setScriptOrigin = (config, previous, next) => {
  const directives = config.app.security.csp.split(';').map((part) => part.trim())
  const index = directives.findIndex((part) => part.startsWith('script-src '))
  if (index < 0) fail('tauri.conf.json : directive script-src absente')
  const sources = directives[index].split(/\s+/).slice(1).filter((source) => source !== previous)
  if (next && !sources.includes(next)) sources.push(next)
  directives[index] = ['script-src', ...sources].join(' ')
  config.app.security.csp = directives.join('; ')
}

const args = process.argv.slice(2)
const flags = new Set(args.filter((a) => a.startsWith('--') && !a.startsWith('--login=')))
const loginFlag = args.find((a) => a.startsWith('--login='))?.slice('--login='.length)
const [address, ...rest] = args.filter((a) => !a.startsWith('--'))
for (const flag of flags) if (!['--extensions', '--no-realtime'].includes(flag)) fail(`option inconnue : ${flag} (attendues : --extensions, --no-realtime, --login=<url>)`)
if (rest.length) fail(`une seule adresse attendue, reçu aussi : ${rest.join(' ')}`)

if (!address) {
  const desk = JSON.parse(readFileSync(at('desk.json'), 'utf8'))
  const scope = JSON.parse(readFileSync(at('capabilities/server.json'), 'utf8')).permissions.flatMap((p) => p.allow ?? []).map((a) => a.url)
  const tauri = JSON.parse(readFileSync(at('tauri.conf.json'), 'utf8'))
  const origin = new URL(desk.server).origin
  const sources = scriptSources(tauri)
  console.log(`serveur : ${desk.server}\nextensions : ${desk.extensions === true}   temps réel : ${desk.realtime !== false}\nportée réseau : ${scope.join(', ')}\nscript-src : ${sources?.join(' ') ?? 'absent'}`)
  if (!scope.includes(`${origin}/*`)) fail(`la portée réseau ne nomme pas ${origin}/* : l'application ne joindra pas son serveur (relancer avec l'adresse)`)
  if (desk.extensions === true && !sources?.includes(origin)) fail(`la CSP script-src ne nomme pas ${origin} : relancer avec l'adresse et --extensions`)
  process.exit(0)
}

let url
try {
  url = new URL(address)
} catch {
  fail(`« ${address} » n'est pas une adresse absolue`)
}
if (url.protocol !== 'https:' && !(url.protocol === 'http:' && LOOPBACK.has(url.hostname))) fail(`${url.protocol}//${url.host} refusé : https obligatoire (http n'est admis que vers localhost, 127.0.0.1 ou [::1])`)
if (url.username || url.password || url.search || url.hash) fail("l'adresse du Desk ne porte ni identifiants, ni « ? », ni « # »")
if (!url.pathname.endsWith('/')) url.pathname += '/'

// `login` : le service de connexion, quand xauth ne vit pas sur le serveur du Desk — mêmes règles que `server`.
// Sans lui, le processus ne connaît pas l'adresse de renouvellement et la session expire sans se renouveler.
let login = null
if (loginFlag !== undefined) {
  try {
    login = new URL(loginFlag)
  } catch {
    fail(`« ${loginFlag} » n'est pas une adresse absolue`)
  }
  if (login.protocol !== 'https:' && !(login.protocol === 'http:' && LOOPBACK.has(login.hostname))) fail(`${login.protocol}//${login.host} refusé pour login : https obligatoire (http n'est admis que vers localhost, 127.0.0.1 ou [::1])`)
  if (login.username || login.password || login.search || login.hash) fail("login ne porte ni identifiants, ni « ? », ni « # »")
}

const desk = JSON.parse(readFileSync(at('desk.json'), 'utf8'))
const previousOrigin = new URL(desk.server).origin
const tauri = JSON.parse(readFileSync(at('tauri.conf.json'), 'utf8'))
setScriptOrigin(tauri, previousOrigin, flags.has('--extensions') ? url.origin : null)
// `--login=` fixe l'adresse ; sans l'option, une éventuelle `login` déjà réglée est conservée.
const nextLogin = loginFlag !== undefined ? login?.toString() : desk.login
const nextDesk = { server: url.toString(), extensions: flags.has('--extensions'), realtime: !flags.has('--no-realtime') }
if (nextLogin) nextDesk.login = nextLogin
writeFileSync(at('desk.json'), `${JSON.stringify(nextDesk, null, 2)}\n`)
const capability = JSON.parse(readFileSync(at('capabilities/server.json'), 'utf8'))
capability.permissions = [{ identifier: 'http:default', allow: [{ url: `${url.origin}/*` }] }]
writeFileSync(at('capabilities/server.json'), `${JSON.stringify(capability, null, 2)}\n`)
writeFileSync(at('tauri.conf.json'), `${JSON.stringify(tauri, null, 2)}\n`)
console.log(`✓ desk.json, capabilities/server.json et tauri.conf.json : ${url.toString()} (portée ${url.origin}/*)`)
if (url.protocol === 'http:') console.log('  http : développement seulement — les images du serveur passent par la CSP de tauri.conf.json (img-src http://127.0.0.1:* http://localhost:*)')
if (flags.has('--extensions')) console.log(`  extensions : ${url.origin} est autorisée dans script-src ; le serveur doit servir les modules avec CORS (docs/desktop.md)`)
