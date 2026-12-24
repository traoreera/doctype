/**
 * Les champs réservés dans un vrai navigateur (fixture `paie`, type `Salarie`) : la MÊME fiche vue par deux personnes de la même
 * organisation. La responsable a les droits du salaire ; le commis lit et écrit la fiche, sans eux.
 *
 * Ce que ni vitest ni les tests d'API ne montrent ensemble : pour le commis le salaire et la table des primes n'existent pas à l'écran
 * (ni champ, ni colonne, ni valeur dans la page), l'échelon se lit sans se saisir, et — la promesse qui compte — quand il ENREGISTRE la
 * fiche depuis le Desk, ce qu'il ne voit pas n'est pas effacé. Une création faite par lui passe aussi. Aucune erreur de console.
 *
 * Non couvert ici : l'impression (lue par l'API dans `tests/integration/test_field_permissions_api.py`).
 */
import { api, assert, config, launch, reporter } from './helpers.mjs'

const cfg = config()
const clerkToken = process.env.DESK_TOKEN_CARL
if (!clerkToken) throw new Error("variable d'environnement DESK_TOKEN_CARL requise (le jeton du commis, même organisation)")
const { browser, page: hr, problems } = await launch()
const r = reporter(cfg.shots)

/** La page du commis : une autre session du même navigateur, surveillée comme la première. */
const clerk = await (await browser.newContext({ locale: 'fr-FR', timezoneId: 'Pacific/Auckland', viewport: { width: 1280, height: 800 } })).newPage()
if (process.env.E2E_TIMEOUT) clerk.setDefaultTimeout(Number(process.env.E2E_TIMEOUT))
clerk.on('pageerror', (e) => problems.push(`commis pageerror: ${e.message}`))
clerk.on('console', (m) => ['error', 'warning'].includes(m.type()) && problems.push(`commis console.${m.type()}: ${m.text()}`))
clerk.on('requestfailed', (q) => problems.push(`commis requestfailed: ${q.url()} ${q.failure()?.errorText}`))

// Sept chiffres : une suite qu'aucun identifiant ni aucune heure affichés ne contient par hasard.
const SALARY = '5237419.00'
const RAISED = '5310862.00'
const field = (page, name) => page.locator(`[data-field="${name}"]`)
/** Tout ce que la page montre, sans aucun blanc (« 5 310 862,00 » et « 5310862.00 » s'y cherchent de la même façon) : son texte ET le
 * contenu de ses cases de saisie — sur une fiche, une valeur est dans une case, pas dans du texte. */
const shown = async (page) =>
  (await page.evaluate(() => [document.body.innerText, ...[...document.querySelectorAll('input, textarea')].map((e) => e.value)].join(' '))).replace(/\s/g, '')
/** Le motif de la première prime, tel que la grille le montre (une case de saisie). */
const firstPrime = (page) => field(page, 'primes').locator('[data-row="0"] [data-col="label"] input').inputValue()
const digits = (amount) => amount.split('.')[0]
/** La fiche telle que le serveur la garde, lue par la responsable (elle voit tout). */
const stored = async (name) => (await api(cfg, 'GET', `/doc/Salarie/${name}`)).json
/** Attendre que ce soit vrai : un enregistrement fait à l'écran arrive au serveur un instant après le clic. */
async function until(check, what) {
  const deadline = Date.now() + 15000
  for (;;) {
    const got = await check()
    if (got) return got
    if (Date.now() > deadline) throw new Error(`pas arrivé en 15 s : ${what}`)
    await new Promise((done) => setTimeout(done, 150))
  }
}
async function login(page, token, to) {
  await page.goto(`${cfg.desk}#${to}`)
  await page.waitForURL(/#\/login/)
  await page.locator('#login-token').fill(token)
  await page.getByRole('button', { name: 'Se connecter' }).click()
  await page.waitForURL((url) => url.hash === `#${to}`)
}
/** Ouvrir une fiche et attendre qu'elle soit CHARGÉE (le nom rempli) : une absence ne se juge pas sur une page encore vide. */
async function open(page, name) {
  await page.goto(`${cfg.desk}#/app/Salarie/${name}`)
  await page.getByTestId('form-title').waitFor()
  await page.waitForFunction(() => document.querySelector('[data-field="full_name"] input')?.value)
}

console.log('Desk — champs réservés : la même fiche, deux personnes')
try {
  await r.step('préparation : la responsable embauche Ada, avec un salaire, un échelon et une prime', async () => {
    const made = await api(cfg, 'POST', '/doc/Salarie', {
      name: 'ada',
      data: { full_name: 'Ada Lovelace', service: 'Ventes', grade: 'B2', salary: SALARY, primes: [{ label: 'Ancienneté', amount: '300.00' }] },
    })
    assert(made.status < 300, `création : ${made.status} ${JSON.stringify(made.json)}`)
  })

  await r.step('la responsable voit tout : le salaire et l’échelon se saisissent, la prime est là', async () => {
    await login(hr, cfg.token, '/app/Salarie/ada')
    await hr.waitForFunction(() => document.querySelector('[data-field="full_name"] input')?.value)
    const salary = (await field(hr, 'salary').locator('input').inputValue()).replace(/\s/g, '')
    assert(salary.startsWith(digits(SALARY)), `salaire affiché : « ${salary} »`)
    assert((await field(hr, 'grade').locator('input').inputValue()) === 'B2', 'l’échelon se saisit')
    assert((await firstPrime(hr)) === 'Ancienneté', 'la prime est dans la grille')
    // Le témoin de la recherche faite plus bas sur la page du commis : chez elle, ces mêmes textes se trouvent bien.
    const text = await shown(hr)
    for (const visible of [digits(SALARY), 'Ancienneté', 'Salaire', 'Primes']) assert(text.includes(visible), `« ${visible} » devrait se lire sur sa page`)
    await r.shot(hr, 'field-access-01-responsable')
  }, hr)

  await r.step('elle augmente le salaire depuis la fiche : le serveur le garde', async () => {
    const input = field(hr, 'salary').locator('input')
    await input.click()
    await input.press('Control+a')
    await input.pressSequentially(RAISED)
    await input.press('Tab')
    await hr.getByTestId('save').click()
    await until(async () => (await stored('ada')).data.salary === RAISED, `le salaire à ${RAISED}`)
  }, hr)

  await r.step('le commis ouvre la même fiche : ni salaire ni primes, l’échelon se lit sans se saisir', async () => {
    await login(clerk, clerkToken, '/app/Salarie/ada')
    await clerk.waitForFunction(() => document.querySelector('[data-field="full_name"] input')?.value)
    assert((await field(clerk, 'full_name').locator('input').inputValue()) === 'Ada Lovelace', 'il lit la fiche')
    assert((await field(clerk, 'salary').count()) === 0, 'le champ du salaire ne doit pas exister pour lui')
    assert((await field(clerk, 'primes').count()) === 0, 'la table des primes ne doit pas exister pour lui')
    assert((await clerk.getByTestId('value-grade').innerText()).trim() === 'B2', 'l’échelon se lit')
    assert((await field(clerk, 'grade').locator('input').count()) === 0, 'l’échelon ne se saisit pas')
    const text = await shown(clerk)
    for (const secret of [digits(RAISED), digits(SALARY), 'Ancienneté', 'Salaire', 'Primes'])
      assert(!text.includes(secret), `« ${secret} » ne doit apparaître nulle part sur sa page`)
    await r.shot(clerk, 'field-access-02-commis')
  }, clerk)

  await r.step('il change le service et enregistre : ce qu’il ne voit pas n’est PAS effacé', async () => {
    await field(clerk, 'service').locator('.p-select').click()
    await clerk.getByRole('option', { name: 'Atelier' }).click()
    await clerk.getByTestId('save').click()
    const doc = await until(async () => {
      const now = await stored('ada')
      return now.data.service === 'Atelier' ? now : null
    }, 'le service à Atelier')
    assert(doc.data.salary === RAISED, `salaire après son enregistrement : ${JSON.stringify(doc.data.salary)}`)
    assert(doc.data.grade === 'B2', `échelon après son enregistrement : ${JSON.stringify(doc.data.grade)}`)
    const primes = (doc.data.primes ?? []).map((p) => [p.label, p.amount])
    assert(JSON.stringify(primes) === JSON.stringify([['Ancienneté', '300.00']]), `primes après son enregistrement : ${JSON.stringify(doc.data.primes)}`)
    assert((await field(clerk, 'salary').count()) === 0, 'la réponse de l’enregistrement ne lui rend pas le salaire')
    assert(!(await shown(clerk)).includes(digits(RAISED)), 'le salaire ne doit pas apparaître après l’enregistrement')
  }, clerk)

  await r.step('la liste : la colonne du salaire pour elle, pas pour lui', async () => {
    await hr.goto(`${cfg.desk}#/app/Salarie`)
    await hr.getByTestId('open-ada').waitFor()
    await hr.locator('th', { hasText: 'Salaire' }).first().waitFor()
    assert((await shown(hr)).includes(digits(RAISED)), 'elle lit le salaire dans la liste')
    await clerk.goto(`${cfg.desk}#/app/Salarie`)
    await clerk.getByTestId('open-ada').waitFor()
    await clerk.locator('th', { hasText: 'Échelon' }).first().waitFor()
    assert((await clerk.locator('th', { hasText: 'Salaire' }).count()) === 0, 'pas de colonne du salaire pour lui')
    assert(!(await shown(clerk)).includes(digits(RAISED)), 'le salaire ne doit pas apparaître dans sa liste')
    await r.shot(clerk, 'field-access-03-liste-commis')
  }, clerk)

  await r.step('il embauche quelqu’un depuis le Desk : la création passe, sans salaire ni échelon', async () => {
    await clerk.goto(`${cfg.desk}#/app/Salarie/new`)
    await field(clerk, 'full_name').locator('input').waitFor()
    assert((await field(clerk, 'salary').count()) === 0, 'pas de salaire à la création non plus')
    await field(clerk, 'name').locator('input').fill('bob')
    await field(clerk, 'full_name').locator('input').fill('Bob Martin')
    await clerk.getByTestId('save').click()
    await clerk.waitForURL((url) => url.hash === '#/app/Salarie/bob')
    const doc = await stored('bob')
    assert(doc.data.full_name === 'Bob Martin', `création : ${JSON.stringify(doc)}`)
    assert(doc.data.salary == null && doc.data.grade == null, `ni salaire ni échelon posés par lui : ${JSON.stringify(doc.data)}`)
  }, clerk)

  await r.step('elle rouvre la fiche d’Ada : tout y est, avec le service qu’il a changé', async () => {
    await open(hr, 'ada')
    const salary = (await field(hr, 'salary').locator('input').inputValue()).replace(/\s/g, '')
    assert(salary.startsWith(digits(RAISED)), `salaire relu : « ${salary} »`)
    assert((await firstPrime(hr)) === 'Ancienneté', 'la prime est toujours dans la grille')
    assert((await field(hr, 'service').innerText()).includes('Atelier'), 'le service changé par le commis')
  }, hr)
} finally {
  await browser.close()
}

const bad = problems.filter((p) => !/Failed to load resource.*(401|403|404|409|422)/.test(p))
if (bad.length) {
  console.log('\nProblèmes console/réseau :')
  for (const p of bad) console.log('  -', p)
  r.failures.push(`${bad.length} problème(s) console ou réseau`)
}
console.log(r.failures.length ? `\n${r.failures.length} échec(s)` : '\nTout est passé')
process.exit(r.failures.length ? 1 : 0)
