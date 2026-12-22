/**
 * Le Form Builder (« Personnaliser le formulaire ») dans un vrai navigateur, sur le type `Customer` : un VRAI glisser-déposer (Chromium),
 * un champ ajouté par l'organisation, l'enregistrement, puis la fiche qui suit la nouvelle disposition ; téléphone, thème sombre, retour à
 * l'application. Aucune erreur de console.
 */
import { api, assert, config, launch, reporter } from './helpers.mjs'

const cfg = config()
const { browser, page, problems } = await launch()
const r = reporter(cfg.shots)
const order = (names) => page.evaluate((ns) => {
  const all = [...document.querySelectorAll('[data-field]')].map((el) => el.getAttribute('data-field'))
  return ns.map((n) => all.indexOf(n))
}, names)

console.log('Desk — Form Builder')
try {
  await r.step('connexion, puis « Personnaliser le formulaire » depuis le menu de la liste', async () => {
    await page.goto(`${cfg.desk}#/app/Customer`)
    await page.waitForURL(/#\/login/)
    await page.locator('#login-token').fill(cfg.token)
    await page.getByRole('button', { name: 'Se connecter' }).click()
    await page.waitForURL(/#\/app\/Customer$/)
    await page.getByTestId('more-actions').focus()
    await page.keyboard.press('Enter')
    await page.getByTestId('list-customize').click()
    await page.waitForURL(/#\/customize\/Customer$/)
    await page.getByRole('heading', { level: 1, name: 'Personnaliser · Client' }).waitFor()
    await page.getByTestId('fb-field-customer_name').waitFor()
    await r.shot(page, 'formbuilder-01-ouvert')
  }, page)

  await r.step('un vrai glisser-déposer : « Client depuis » passe devant « Nom »', async () => {
    await page.getByTestId('fb-field-since').dragTo(page.getByTestId('fb-field-customer_name'))
    const [since, name] = await order(['since', 'customer_name'])
    assert(since >= 0 && since < name, `ordre après le dépôt : since=${since}, customer_name=${name}`)
  }, page)

  await r.step('ajouter un champ « Segment » : il se place, ses propriétés s’ouvrent', async () => {
    await page.getByTestId('fb-new-label').fill('Segment')
    await page.getByTestId('fb-add').click()
    await page.getByTestId('fb-field-custom_segment').waitFor()
    await page.getByTestId('fb-panel-title').filter({ hasText: 'Segment' }).waitFor()
    await r.shot(page, 'formbuilder-02-ajout')
  }, page)

  await r.step('une section à quatre colonnes reste lisible, et la quatrième s’atteint à la souris', async () => {
    await page.getByTestId('fb-section-title-0').click()
    await page.getByTestId('fb-columns-4').click()
    await r.shot(page, 'formbuilder-02b-quatre-colonnes')
    const widths = await page.evaluate(() => [...document.querySelectorAll('[data-testid^="fb-column-0-"]')].map((el) => Math.round(el.getBoundingClientRect().width)))
    assert(widths.length === 4 && widths.every((w) => w >= 180), `largeur des colonnes : ${widths}`)
    const cut = await page.evaluate(() => [...document.querySelectorAll('.fb-field-label')].filter((el) => el.scrollWidth > el.clientWidth).map((el) => el.textContent))
    assert(!cut.length, `libellés coupés : ${cut}`)
    const page_ = await page.evaluate(() => [document.documentElement.scrollWidth, document.documentElement.clientWidth])
    assert(page_[0] <= page_[1], `la page entière déborde : ${page_}`)
    await page.getByTestId('fb-field-custom_segment').dragTo(page.getByTestId('fb-column-0-3'))
    await page.getByTestId('fb-column-0-3').getByTestId('fb-field-custom_segment').waitFor()
    await page.setViewportSize({ width: 1920, height: 900 })
    const tops = await page.evaluate(() => new Set([...document.querySelectorAll('[data-testid^="fb-column-0-"]')].map((el) => Math.round(el.getBoundingClientRect().top))).size)
    assert(tops === 1, `sur un grand écran, les quatre colonnes sont de front (${tops} rangées)`)
    await r.shot(page, 'formbuilder-02c-grand-ecran')
    await page.setViewportSize({ width: 1280, height: 800 })
    await page.getByTestId('fb-section-title-0').click()
    await page.getByTestId('fb-columns-1').click()
  }, page)

  await r.step('enregistrer : le serveur garde la disposition et le champ', async () => {
    await page.getByTestId('fb-save').click()
    await page.getByText('Habillage enregistré.').waitFor()
    const stored = (await api(cfg, 'GET', '/override/form/Customer')).json.config
    const placedNames = (stored.layout ?? []).flatMap((s) => s.columns.flat())
    assert(placedNames.indexOf('since') < placedNames.indexOf('customer_name'), `disposition : ${JSON.stringify(stored.layout)}`)
    assert(placedNames.includes('custom_segment'), 'le champ ajouté est placé')
    assert((stored.added ?? []).some((a) => a.fieldname === 'custom_segment'), `ajoutés : ${JSON.stringify(stored.added)}`)
  }, page)

  await r.step('la fiche suit : « Client depuis » avant « Nom », et le champ « Segment » s’y saisit', async () => {
    await page.goto(`${cfg.desk}#/app/Customer/new`)
    await page.locator('[data-field="custom_segment"]').waitFor()
    const [since, name] = await order(['since', 'customer_name'])
    assert(since >= 0 && since < name, `ordre sur la fiche : since=${since}, customer_name=${name}`)
    await r.shot(page, 'formbuilder-03-fiche')
  }, page)

  await r.step('une fiche à quatre colonnes garde des champs où l’on peut écrire', async () => {
    const stored = (await api(cfg, 'GET', '/override/form/Customer')).json.config
    const [first, ...others] = stored.layout
    const names = first.columns.flat()
    const four = [names.slice(0, 1), names.slice(1, 2), names.slice(2, 3), names.slice(3)]
    const put = await api(cfg, 'PUT', '/override/form/Customer', { config: { ...stored, layout: [{ ...first, columns: four }, ...others] } })
    assert(put.status === 200, `habillage refusé : ${JSON.stringify(put.json)}`)
    const cells = () => page.evaluate(() => [...document.querySelector('.form-columns').children].map((el) => el.getBoundingClientRect()).map((b) => [Math.round(b.width), Math.round(b.top)]))
    for (const width of [1280, 1920]) {
      await page.setViewportSize({ width, height: 900 })
      await page.reload()
      await page.locator('[data-field="custom_segment"]').waitFor()
      const got = await cells()
      assert(got.length === 4 && got.every(([w]) => w >= 180), `à ${width} px, colonnes : ${JSON.stringify(got)}`)
      if (width === 1920) assert(new Set(got.map(([, top]) => top)).size === 1, `à ${width} px, les quatre colonnes sont de front : ${JSON.stringify(got)}`)
      await r.shot(page, `formbuilder-03b-fiche-quatre-colonnes-${width}`)
    }
    await page.setViewportSize({ width: 1280, height: 800 })
  }, page)

  await r.step('téléphone : tout s’empile, rien ne déborde', async () => {
    await page.goto(`${cfg.desk}#/customize/Customer`)
    await page.getByTestId('fb-field-customer_name').waitFor() // chargée : recharger plus tôt annulerait sa lecture en vol
    await page.setViewportSize({ width: 390, height: 844 })
    await page.reload()
    await page.getByTestId('fb-field-customer_name').waitFor()
    const over = await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth)
    assert(over <= 1, `la page déborde de ${over} px`)
    await r.shot(page, 'formbuilder-04-telephone')
    await page.setViewportSize({ width: 1280, height: 800 })
  }, page)

  await r.step('thème sombre : cartes et colonnes lisibles', async () => {
    await page.evaluate(() => document.documentElement.classList.add('app-dark'))
    const bg = await page.getByTestId('fb-field-customer_name').evaluate((el) => getComputedStyle(el).backgroundColor)
    const fg = await page.getByTestId('fb-field-customer_name').evaluate((el) => getComputedStyle(el).color)
    assert(bg !== fg, `carte illisible : fond ${bg}, texte ${fg}`)
    await r.shot(page, 'formbuilder-05-sombre')
    await page.evaluate(() => document.documentElement.classList.remove('app-dark'))
  }, page)

  await r.step('« Revenir à l’application » : l’habillage est retiré', async () => {
    await page.getByTestId('fb-reset').click()
    await page.getByText('Habillage retiré').waitFor()
    const stored = (await api(cfg, 'GET', '/override/form/Customer')).json.config
    assert(!stored.layout && !stored.added, `habillage restant : ${JSON.stringify(stored)}`)
  }, page)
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
