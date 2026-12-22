// Audit d'expérience utilisateur : les écrans principaux en clair / sombre, ordinateur / téléphone, avec des mesures (contraste, cibles tactiles, débordement, focus visible).
// Variables : DESK_URL, ADMIN_EMAIL, ADMIN_PASSWORD, SHOTS_DIR ; LOGIN (facultatif).
import { chromium } from 'playwright-core'
import { measure } from './measure.mjs'

const shots = process.env.SHOTS_DIR
const browser = await chromium.launch(process.env.CHROME ? { executablePath: process.env.CHROME } : {})
const problems = []

async function session(viewport, scheme) {
  const context = await browser.newContext({ locale: 'fr-FR', timezoneId: 'Europe/Paris', viewport, colorScheme: scheme })
  const page = await context.newPage()
  page.on('pageerror', (e) => problems.push(`pageerror: ${e.message}`))
  page.on('console', (m) => (m.type() === 'error' ? problems.push(`console.error: ${m.text().slice(0, 160)}`) : null))
  return { context, page }
}

async function login(page) {
  await page.goto(process.env.DESK_URL)
  await page.fill('#login-email', process.env.LOGIN ?? process.env.ADMIN_EMAIL)
  await page.fill('#login-password', process.env.ADMIN_PASSWORD)
  await page.click('button[type="submit"]')
  await page.waitForSelector('.desk-sidebar, #login-tenant, .desk-topbar, header', { timeout: 15000 })
  if (await page.$('#login-tenant')) {
    await page.click('#login-tenant')
    await page.click('[role="option"]:has-text("Default")')
    await page.click('button[type="submit"]')
  }
  await page.waitForSelector('[data-testid="search"], .desk-page, .desk-sidebar, main', { timeout: 15000 })
}

async function snap(page, name, { wait = 600 } = {}) {
  await page.waitForTimeout(wait)
  await page.screenshot({ path: `${shots}/${name}.png`, fullPage: false })
  const m = await page.evaluate(measure)
  const bad = m.contrast.length + m.small.length + (m.overflow ? 1 : 0) + m.noName.length + m.noLabel.length
  console.log(`${bad ? '△' : '✓'} ${name}${m.overflow ? '  [débordement horizontal]' : ''}`)
  for (const c of m.contrast.slice(0, 6)) console.log(`    contraste ${c.ratio} < ${c.need} : « ${c.text} » (${c.size}px, .${c.cls})`)
  for (const s of m.small.slice(0, 5)) console.log(`    cible ${s.w}×${s.h} : ${s.el} « ${s.label} »`)
  for (const n of m.noName.slice(0, 4)) console.log(`    sans nom accessible : ${n}`)
  for (const n of m.noLabel.slice(0, 4)) console.log(`    champ sans étiquette : ${n}`)
}

const first = await session({ width: 1280, height: 800 }, 'light')
await login(first.page)
const token = await first.page.evaluate(() => sessionStorage.getItem('xdt.desk.token'))
const tenant = JSON.parse(Buffer.from(token.split('.')[1], 'base64url').toString()).tenant_id
const api = (method, path, body) => first.page.evaluate(async ([m, p, b, tok, ten]) => {
  const r = await fetch(`/app/xcore-doctype${p}`, { method: m, headers: { 'content-type': 'application/json', authorization: `Bearer ${tok}`, 'x-tenant-id': ten }, body: b ? JSON.stringify(b) : undefined })
  return { status: r.status, body: r.status === 204 ? null : await r.json() }
}, [method, path, body, token, tenant])

// Des données pour que les écrans ne soient pas vides.
const stamp = Date.now().toString(36)
const made = []
const mk = async (dt, data, name) => { const r = await api('POST', `/doc/${dt}`, name ? { data, name } : { data }); if (r.status === 201) made.push([dt, r.body.name]); return r.body }
const places = []
for (const [label, city, country] of [['Siège', 'Paris', 'France'], ['Entrepôt Nord', 'Lille', 'France'], ['Agence', 'Genève', 'Suisse'], ['Dépôt', 'Bruxelles', 'Belgique'], ['Atelier', 'Lyon', 'France']]) places.push(await mk('Place', { label: `${label} ${stamp}`, city, country }))
for (let i = 0; i < 6; i++) await mk('Visit', { subject: `Visite de contrôle n°${i + 1}`, place: places[i % places.length].name, contact: `v${i}-${stamp}@exemple.fr` })
const voucher = await mk('Voucher', { title: `Bon d'achat ${stamp}`, amount: '1250.50' })

const pages = (target) => ({
  login: null,
  home: '#/',
  workspace: '#/w/lab',
  list: '#/app/Visit',
  form: `#/app/Place/${encodeURIComponent(places[0].name)}`,
  newform: '#/app/Visit/new',
  voucher: `#/app/Voucher/${encodeURIComponent(voucher.name)}`,
  tasks: '#/tasks',
  settings: '#/settings',
  api: '#/api/Visit',
})

async function tour(page, tag) {
  const urls = pages()
  for (const [name, hash] of Object.entries(urls)) {
    if (!hash) continue
    await page.goto(process.env.DESK_URL + hash)
    const leave = await page.waitForSelector('.p-confirmdialog-accept-button', { timeout: 500 }).catch(() => null)
    if (leave) await leave.click()
    await snap(page, `${tag}-${name}`, { wait: 1200 })
  }
}

console.log('── Ordinateur, clair')
await tour(first.page, 'd-clair')
await first.page.goto(process.env.DESK_URL + '#/')
await first.page.keyboard.press('Control+g')
await snap(first.page, 'd-clair-palette')
await first.page.keyboard.press('Escape')
await first.page.goto(process.env.DESK_URL + '#/app/Visit')
await first.page.waitForSelector('tbody tr')
await first.page.locator('tbody tr').nth(0).locator('.p-checkbox').click()
await first.page.locator('tbody tr').nth(1).locator('.p-checkbox').click()
await snap(first.page, 'd-clair-list-selection')
await first.page.click('[data-testid="toggle-filters"]').catch(() => {})
await snap(first.page, 'd-clair-list-filtres')

console.log('── Ordinateur, sombre')
await first.page.emulateMedia({ colorScheme: 'dark' })
await first.page.evaluate(() => localStorage.setItem('xdt.desk.theme', 'dark')).catch(() => {})
await first.page.reload()
await first.page.waitForTimeout(800)
const darkPages = pages()
for (const name of ['home', 'list', 'form', 'newform', 'voucher']) {
  await first.page.goto(process.env.DESK_URL + darkPages[name])
  const leave = await first.page.waitForSelector('.p-confirmdialog-accept-button', { timeout: 500 }).catch(() => null)
  if (leave) await leave.click()
  await snap(first.page, `d-sombre-${name}`, { wait: 1200 })
}
await first.page.evaluate(() => localStorage.removeItem('xdt.desk.theme')).catch(() => {})

console.log('── Téléphone, clair')
const phone = await session({ width: 390, height: 844 }, 'light')
await login(phone.page)
const mobile = pages()
for (const name of ['home', 'list', 'form', 'newform', 'voucher', 'settings']) {
  await phone.page.goto(process.env.DESK_URL + mobile[name])
  const leave = await phone.page.waitForSelector('.p-confirmdialog-accept-button', { timeout: 500 }).catch(() => null)
  if (leave) await leave.click()
  await snap(phone.page, `t-clair-${name}`, { wait: 1200 })
}
await phone.page.goto(process.env.DESK_URL + '#/')
await phone.page.click('[aria-label*="enu"], .desk-menu-button, button[aria-label]').catch(() => {})
await snap(phone.page, 't-clair-tiroir')

// ── Login (déconnecté) ────────────────────────────────────────────────────────────
const anon = await session({ width: 1280, height: 800 }, 'light')
await anon.page.goto(process.env.DESK_URL)
await anon.page.waitForSelector('#login-email')
console.log('── Connexion')
await snap(anon.page, 'd-clair-login')

// ── Ménage ───────────────────────────────────────────────────────────────────────
for (const [dt, name] of made.reverse()) {
  const d = await api('GET', `/doc/${encodeURIComponent(dt)}/${encodeURIComponent(name)}`)
  if (d.status !== 200) continue
  if (d.body.docstatus === 1) { await api('POST', `/doc/${encodeURIComponent(dt)}/${encodeURIComponent(name)}/cancel`, { version: d.body.version }); continue }
  await api('DELETE', `/doc/${encodeURIComponent(dt)}/${encodeURIComponent(name)}`)
}
console.log(problems.length ? `console : ${[...new Set(problems)].slice(0, 6).join(' | ')}` : '✓ console propre')
await browser.close()
