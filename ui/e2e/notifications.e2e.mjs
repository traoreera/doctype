/**
 * Les notifications dans un vrai navigateur, face au VRAI xauth et au vrai xpulse, avec DEUX membres connectés chacun dans son navigateur :
 *
 * 1. l'administrateur crée une règle comme quelqu'un qui n'a jamais vu un nom technique : le type par son libellé, l'événement, une
 *    condition en lignes, un membre pris dans la liste ; « Essayer la règle » dit qui serait prévenu, de quoi, et sinon pourquoi rien ne part ;
 * 2. un document créé fait apparaître l'alerte chez l'autre membre, sans recharger, et « Ouvrir » y mène ; celui qui a agi reçoit la sienne
 *    s'il est nommé ; un document que la condition écarte ne dit rien à personne ;
 * 3. « Écrire à quelqu'un » (la cloche) et « Prévenir quelqu'un » (la fiche) arrivent de même, signés par le serveur ;
 * 4. recharger la page ne redit pas ce qui a déjà été montré ;
 * 5. téléphone (390 px) et thème sombre : rien ne déborde, rien n'est recouvert ;
 * 6. une ligne de condition sans valeur n'est ni enregistrée ni essayée ; l'alerte laisse libres les boutons de la fiche ; la page ne
 *    s'étire pas sous la règle ; les bandeaux se lisent (4,5:1) dans les deux thèmes.
 *
 * Variables : DESK_URL, ADMIN_EMAIL, ADMIN_PASSWORD, MEMBER_EMAIL, MEMBER_PASSWORD ; SHOTS_DIR (facultatif).
 */
import { assert, launch, reporter } from './helpers.mjs'
import { measure } from './measure.mjs'

const need = (k) => {
  if (!process.env[k]) throw new Error(`variable d'environnement ${k} requise`)
  return process.env[k]
}
const desk = need('DESK_URL')
const ADMIN = { email: need('ADMIN_EMAIL'), password: need('ADMIN_PASSWORD') }
const MEMBER = { email: need('MEMBER_EMAIL'), password: need('MEMBER_PASSWORD') }

const { browser, page: admin, problems } = await launch()
const r = reporter(process.env.SHOTS_DIR ?? '')
const watch = (page, who) => {
  page.on('pageerror', (e) => problems.push(`${who} pageerror: ${e.message}`))
  page.on('console', (m) => ['error', 'warning'].includes(m.type()) && problems.push(`${who} console.${m.type()}: ${m.text()}`))
}
const newMember = async (options) => {
  const page = await (await browser.newContext({ locale: 'fr-FR', timezoneId: 'Pacific/Auckland', ...options })).newPage()
  watch(page, 'membre')
  return page
}
const member = await newMember({ viewport: { width: 1280, height: 800 } })

async function login(page, { email, password }) {
  await page.goto(desk)
  await page.locator('#login-email').fill(email)
  await page.locator('#login-password').fill(password)
  // Le flux temps réel ouvert, l'attente d'une alerte ne tient plus à la relecture de la minute.
  const live = page.waitForResponse((res) => res.url().includes('/xpulse/stream') && res.status() === 200)
  await page.getByRole('button', { name: 'Se connecter' }).click()
  await page.getByTestId('user-menu').waitFor()
  await live
}
const field = (page, name) => page.locator(`[data-field="${name}"]`)
const option = (page, name) => page.getByRole('option', { name, exact: true })
const alert = (page, text) => page.getByTestId('alert-bell').filter({ hasText: text })
/** Fermer l'alerte affichée (la croix, comme un utilisateur) et attendre qu'elle ait quitté l'écran. */
const closeAlert = async (page) => {
  await page.locator('.live-alerts .p-toast-close-button').click()
  await page.getByTestId('alert-bell').waitFor({ state: 'detached' })
}
/** Un membre proposé pendant qu'on tape son nom, pris à la souris. */
async function pickPerson(page, typed) {
  await page.locator('#message-people').pressSequentially(typed, { delay: 40 })
  await page.locator('.p-autocomplete-overlay .p-autocomplete-option', { hasText: typed }).click()
  await page.locator('.message-form .p-chip', { hasText: typed }).waitFor()
}

/** Crée une commande par son écran (« + » de l'accueil) et rend son numéro. */
async function createOrder(page, client, priority) {
  await page.getByTestId('brand').click()
  await page.getByRole('link', { name: 'Commande', exact: true }).or(page.getByRole('button', { name: 'Commande', exact: true })).first().click()
  await page.waitForURL(/Sales%20Order\/new/)
  await field(page, 'client').locator('input').fill(client)
  if (priority) {
    await field(page, 'priority').locator('.p-select').click()
    await option(page, priority).click()
  }
  await page.getByTestId('save').click()
  await page.waitForURL(/Sales%20Order\/CMD-/)
  return decodeURIComponent(page.url().split('/').at(-1))
}

/** Ce qui dépasse de l'écran, et ce qui recouvre ce qu'on doit toucher : deux défauts que jsdom ne voit pas. */
async function fits(page, where, selectors) {
  const found = await page.evaluate((list) => {
    const out = []
    const { clientWidth: width, clientHeight: height, scrollWidth } = document.documentElement
    if (scrollWidth > width + 1) out.push(`la page déborde (${scrollWidth} > ${width})`)
    for (const selector of list) {
      const all = [...document.querySelectorAll(selector)].filter((e) => e.getClientRects().length)
      if (!all.length) out.push(`${selector} : absent`)
      for (const el of all) {
        el.scrollIntoView({ block: 'nearest' })
        const b = el.getBoundingClientRect()
        if (b.left < -1 || b.right > width + 1) out.push(`${selector} : sort de l'écran (${Math.round(b.left)}..${Math.round(b.right)} sur ${width})`)
        const x = Math.min(Math.max(b.left + b.width / 2, 0), width - 1)
        const y = Math.min(Math.max(b.top + b.height / 2, 0), height - 1)
        const top = document.elementFromPoint(x, y)
        if (!top || !(el.contains(top) || top.contains(el))) out.push(`${selector} : recouvert par ${top?.tagName}.${top?.className}`)
      }
    }
    return out
  }, selectors)
  assert(!found.length, `${where} : ${found.join(' ; ')}`)
}

/** Le Desk tient dans la fenêtre : seul son contenu défile, jamais la page (la barre du haut et la cloche sortiraient de l'écran). */
async function staysPut(page, where) {
  const { scroll, client } = await page.evaluate(() => ({ scroll: document.documentElement.scrollHeight, client: document.documentElement.clientHeight }))
  assert(scroll <= client, `${where} : la page fait ${scroll} px pour un écran de ${client}`)
}
/** Pendant une alerte, ces boutons restent libres sur TOUTE leur largeur (la croix de l'alerte en couvrait un bout). */
async function free(page, where, ids) {
  const found = await page.evaluate((list) => list.flatMap((id) => {
    const el = document.querySelector(`[data-testid="${id}"]`)
    if (!el) return [`${id} : absent`]
    const b = el.getBoundingClientRect()
    return [0.05, 0.3, 0.5, 0.7, 0.95].filter((at) => !el.contains(document.elementFromPoint(b.left + b.width * at, b.top + b.height / 2))).map((at) => `${id} : recouvert à ${at * 100} %`)
  }), ids)
  assert(!found.length, `${where} : ${found.join(' ; ')}`)
}
/** Attend la fin des transitions et des animations : une durée fixe ne suffit pas sur une machine chargée, on mesurait une couleur intermédiaire. */
async function still(page) {
  await page.waitForTimeout(50)
  await page.waitForFunction(() => document.getAnimations().every((a) => a.playState !== 'running' || a.effect?.getComputedTiming().iterations === Infinity))
}
/** Les textes sous 4,5:1 parmi ceux des bandeaux (`Message`) et des alertes, dans les DEUX thèmes ; la page garde le sien. */
async function legible(page, where) {
  const dark = await page.evaluate(() => document.documentElement.classList.contains('app-dark'))
  const faint = []
  for (const on of [!dark, dark]) {
    await page.evaluate((v) => document.documentElement.classList.toggle('app-dark', v), on)
    await still(page) // les couleurs changent en transition
    const { contrast } = await page.evaluate(measure)
    const texts = await page.evaluate(() => [...document.querySelectorAll('.p-message, .p-toast-message')].map((e) => e.textContent))
    assert(texts.length, `${where} : aucun bandeau à mesurer`)
    faint.push(...contrast.filter((c) => texts.some((x) => x.includes(c.text))).map((c) => `${on ? 'sombre' : 'clair'} « ${c.text} » ${c.ratio}`))
  }
  assert(!faint.length, `${where} : ${faint.join(' ; ')}`)
}

console.log('Desk — notifications : la règle sans rien de technique, l’alerte chez l’autre, écrire à quelqu’un')
let first = ''
try {
  await r.step('les deux membres se connectent par l’écran de connexion', async () => {
    await login(admin, ADMIN)
    await login(member, MEMBER)
    await r.shot(admin, '01-accueil')
  }, admin)

  await r.step('une commande existe déjà : la règle s’essaiera dessus', async () => {
    await createOrder(admin, 'Boulangerie Diallo', 'Haute')
  }, admin)

  await r.step('la règle se compose en choisissant : type par son libellé, événement, membre, condition', async () => {
    await admin.getByTestId('brand').click()
    await admin.getByRole('link', { name: 'Règle de notification', exact: true }).or(admin.getByRole('button', { name: 'Règle de notification', exact: true })).first().click()
    await field(admin, 'document_type').locator('.p-select').click()
    await r.shot(admin, '02-regle-type')
    await admin.getByRole('option', { name: /^Commande/ }).click()
    await field(admin, 'event').locator('.p-select').click()
    await option(admin, 'Création').click()

    await admin.getByTestId('add-row-recipients').click()
    await field(admin, 'recipients').locator('input').first().click()
    await r.shot(admin, '03-regle-membre')
    await admin.getByRole('option', { name: MEMBER.email }).click()

    await admin.getByTestId('condition-add').click()
    const line = admin.getByTestId('condition-line-0')
    await line.locator('[data-part="field"]').click()
    await option(admin, 'Priorité').click()
    // La valeur oubliée : ni enregistrée ni essayée, et c'est dit sous le champ.
    const sent = []
    const spy = (req) => req.method() === 'POST' && /\/doc\/|\/notification-rules\/try/.test(req.url()) && sent.push(req.url())
    admin.on('request', spy)
    await admin.getByTestId('rule-try-run').click()
    await admin.getByTestId('rule-try-problem').waitFor()
    await admin.getByTestId('error-condition').waitFor()
    await admin.getByTestId('save').click()
    await admin.waitForTimeout(500)
    await r.shot(admin, '04a-condition-incomplete')
    admin.off('request', spy)
    assert(!sent.length, `une condition sans valeur est partie : ${sent}`)
    assert(await admin.getByTestId('error-condition').isVisible(), 'rien ne dit pourquoi la règle ne s’enregistre pas')
    await legible(admin, 'refus')
    assert((await admin.getByTestId('condition-amounts').innerText()).includes('montants'), 'l’absence du champ « Montant » n’est pas dite')

    await line.locator('[data-part="value"] .p-select').click()
    await option(admin, 'Haute').click()
    await admin.getByTestId('error-condition').waitFor({ state: 'detached' })
    await r.shot(admin, '04-regle-condition')
    // Rien de ce qui se lit n'est un nom technique, et rien n'a été tapé.
    const read = await admin.locator('#desk-main').innerText()
    for (const word of ['Sales Order', 'priority', '==', '{{']) assert(!read.includes(word), `« ${word} » se lit sur le formulaire de la règle`)
  }, admin)

  await r.step('« Essayer la règle » dit qui serait prévenu, et de quoi ; une condition fausse dit pourquoi rien ne part', async () => {
    const box = admin.getByTestId('rule-try')
    await box.getByTestId('rule-try-run').click()
    await box.getByTestId('rule-try-who').waitFor()
    await box.scrollIntoViewIfNeeded()
    await r.shot(admin, '05-essai')
    const text = await box.innerText()
    assert(text.includes('1 personne serait prévenue') && (await box.getByTestId('rule-try-who').innerText()).includes('rita'), `essai : ${text}`)
    assert(/^Commande CMD-\d{4}-00001 /.test(await box.getByTestId('rule-try-subject').innerText()), `objet : ${text}`)

    await admin.getByTestId('condition-line-0').locator('[data-part="value"] .p-select').click()
    await option(admin, 'Normale').click()
    await box.getByTestId('rule-try-run').click()
    await box.getByTestId('rule-try-reason').waitFor()
    await r.shot(admin, '06-essai-condition-fausse')
    try {
      await legible(admin, 'essai')
    } finally { // sinon la règle s'enregistre avec la condition fausse, et toutes les étapes suivantes attendent une alerte qui ne viendra pas
      await admin.getByTestId('condition-line-0').locator('[data-part="value"] .p-select').click()
      await option(admin, 'Haute').click()
    }
  }, admin)

  await r.step('l’essai envoyé n’arrive qu’à soi, à l’écran', async () => {
    await admin.getByTestId('rule-try-send').click()
    await admin.getByTestId('rule-try-sent').waitFor()
    await admin.getByTestId('alert-bell').waitFor()
    await r.shot(admin, '07-essai-envoye')
    await legible(admin, 'essai envoyé')
    await closeAlert(admin)
    assert((await member.getByTestId('alert-bell').count()) === 0, 'l’essai est arrivé chez l’autre membre')
  }, admin)

  await r.step('l’administrateur se nomme aussi (« Moi »), et la règle enregistrée prend un nom lisible', async () => {
    await admin.getByTestId('add-row-recipients').click()
    await admin.getByTestId('member-me').last().click()
    await admin.getByTestId('save').click()
    await admin.waitForURL((u) => /Notification%20Rule\/(?!new)/.test(u.href))
    const title = await admin.getByTestId('form-title').innerText()
    assert(title.includes('Commande') && title.includes('Création'), `titre de la règle : ${title}`)
    await admin.getByTestId('condition-line-0').waitFor()
    await staysPut(admin, 'la règle à 1280')
    await r.shot(admin, '08-regle-enregistree')
  }, admin)

  await r.step('une commande urgente : l’alerte apparaît chez l’autre membre sans recharger, et chez son auteur, qui s’est nommé', async () => {
    await member.evaluate(() => (window.__same = true))
    first = await createOrder(admin, 'Garage Moreau', 'Haute')
    await Promise.all([admin, member].map((page) => alert(page, first).waitFor({ timeout: 15_000 })))
    await admin.waitForTimeout(400) // la fin de l'animation d'entrée
    await r.shot(member, '09-alerte-membre')
    await r.shot(admin, '10-alerte-auteur')
    await free(admin, 'alerte à 1280', ['save', 'more-actions', 'notifications-open'])
    assert((await member.getByTestId('notifications-count').innerText()) === '1', 'la cloche du membre ne compte pas 1')
    assert(await member.evaluate(() => window.__same), 'la page du membre a été rechargée')
  }, member)

  await r.step('« Ouvrir » mène à la commande, et la notification est lue', async () => {
    await alert(member, first).getByTestId('alert-open').click()
    await member.waitForURL((u) => u.href.endsWith(`Sales%20Order/${first}`))
    await member.getByTestId('form-title').waitFor()
    await member.getByTestId('notifications-count').waitFor({ state: 'detached' })
    await r.shot(member, '11-document-ouvert')
    await closeAlert(admin)
  }, member)

  await r.step('« Prévenir quelqu’un » depuis « ⋯ » : un simple lecteur prévient l’administrateur, le document est cité', async () => {
    await member.getByTestId('more-actions').click()
    await r.shot(member, '12-menu-fiche')
    await member.getByTestId('notify-someone').click()
    await pickPerson(member, 'admin')
    await member.locator('#message-text').fill('Peut-on livrer avant vendredi ?')
    await r.shot(member, '13-prevenir')
    await member.getByTestId('message-send').click()
    await member.getByTestId('message-dialog').waitFor({ state: 'detached' })
    await alert(admin, 'Peut-on livrer avant vendredi ?').waitFor({ timeout: 15_000 })
    await r.shot(admin, '14-alerte-message')
    assert((await alert(admin, 'Peut-on livrer').innerText()).includes('rita'), 'le message ne dit pas de qui il vient')
    await alert(admin, 'Peut-on livrer').getByTestId('alert-open').click()
    await admin.waitForURL((u) => u.href.endsWith(`Sales%20Order/${first}`))
  }, member)

  await r.step('« Écrire à quelqu’un » depuis la cloche : offert à qui en a le droit, arrive chez l’autre', async () => {
    await member.getByTestId('notifications-open').click()
    await member.getByTestId('notifications-panel').waitFor()
    await member.waitForTimeout(500) // la réponse qui déciderait du bouton
    assert((await member.getByTestId('notifications-write').count()) === 0, 'un membre sans ce droit se voit offrir « Écrire à quelqu’un »')
    await member.keyboard.press('Escape')

    await admin.getByTestId('notifications-open').click()
    await admin.getByTestId('notifications-write').waitFor()
    await r.shot(admin, '15-cloche')
    await admin.getByTestId('notifications-write').click()
    await pickPerson(admin, 'rita')
    await admin.locator('#message-title').fill('Réunion')
    await admin.locator('#message-text').fill('À 14 h, salle du fond.')
    await r.shot(admin, '16-ecrire')
    await admin.getByTestId('message-send').click()
    await admin.getByTestId('message-dialog').waitFor({ state: 'detached' })
    await alert(member, 'Réunion').waitFor({ timeout: 15_000 })
    await r.shot(member, '17-alerte-ecrite')
    assert((await alert(member, 'Réunion').innerText()).includes('admin'), 'le message ne dit pas de qui il vient')
  }, admin)

  await r.step('recharger la page ne redit rien : la cloche garde, l’écran se tait', async () => {
    await member.reload()
    await member.getByTestId('notifications-count').waitFor()
    await member.waitForTimeout(1500)
    assert((await member.getByTestId('alert-bell').count()) === 0, 'une alerte déjà vue est redite après un rechargement')
    assert((await member.getByTestId('notifications-count').innerText()) === '1', 'la cloche a perdu le message non lu')
  }, member)

  await r.step('une commande que la condition écarte ne prévient personne', async () => {
    const quiet = await createOrder(admin, 'Fleuriste Petit')
    const loud = await createOrder(admin, 'Clinique du Parc', 'Haute') // le témoin : quand elle arrive, l'autre aurait dû arriver
    await alert(member, loud).waitFor({ timeout: 15_000 })
    await member.getByTestId('notifications-open').click()
    const list = await member.getByTestId('notifications-panel').innerText()
    assert(list.includes(loud) && !list.includes(quiet), `la cloche du membre : ${list}`)
    await member.keyboard.press('Escape')
    await closeAlert(admin)
  }, member)

  const phone = await newMember({ viewport: { width: 390, height: 844 }, isMobile: true, hasTouch: true, colorScheme: 'dark' })
  await r.step('téléphone et thème sombre : la règle, la cloche, l’alerte et le message tiennent dans l’écran', async () => {
    await login(phone, ADMIN)
    assert(await phone.evaluate(() => document.documentElement.classList.contains('app-dark')), 'le thème sombre ne suit pas le système')
    await phone.goto(`${desk}#/app/Notification%20Rule`)
    await phone.getByText('Commande — Création').first().click()
    await phone.getByTestId('condition-line-0').waitFor()
    await phone.getByTestId('rule-try-run').click()
    await phone.getByTestId('rule-try-who').waitFor()
    await r.shot(phone, '20-tel-essai')
    await staysPut(phone, 'la règle à 390')
    await fits(phone, 'règle', ['[data-field="document_type"] .p-select', '[data-testid="condition-line-0"] .p-select', '[data-testid="condition-line-0"] .condition-remove', '[data-testid="rule-try-run"]', '[data-testid="rule-try-send"]', '[data-testid="save"]'])
    await phone.getByTestId('condition-line-0').scrollIntoViewIfNeeded()
    await r.shot(phone, '21-tel-condition')

    await phone.getByTestId('rule-try-send').click()
    await phone.getByTestId('alert-bell').waitFor()
    await phone.getByTestId('rule-try-sent').waitFor()
    await r.shot(phone, '22-tel-alerte')
    await legible(phone, 'essai envoyé, au téléphone')
    await fits(phone, 'alerte', ['[data-testid="alert-open"]', '.live-alerts .p-toast-close-button', '[data-testid="notifications-open"]'])
    await closeAlert(phone)

    await phone.getByTestId('notifications-open').click()
    await phone.getByTestId('notifications-write').waitFor()
    await r.shot(phone, '23-tel-cloche')
    await fits(phone, 'cloche', ['[data-testid="notifications-write"]', '[data-testid="notifications-read-all"]'])
    await phone.getByTestId('notifications-write').click()
    await phone.locator('#message-text').waitFor()
    await r.shot(phone, '24-tel-ecrire')
    await fits(phone, 'écrire', ['#message-people', '#message-title', '#message-text', '[data-testid="message-send"]'])
    await phone.keyboard.press('Escape')
    await phone.getByTestId('message-dialog').waitFor({ state: 'detached' })

    // L'alerte tombe sur la fiche qu'on vient d'enregistrer : ses boutons restent libres.
    const mine = await createOrder(phone, 'Traiteur Sarr', 'Haute')
    await alert(phone, mine).waitFor({ timeout: 15_000 })
    await phone.waitForTimeout(400) // la fin de l'animation d'entrée
    await r.shot(phone, '25-tel-alerte-fiche')
    await free(phone, 'alerte à 390', ['save', 'more-actions', 'notifications-open'])
  }, phone)
} finally {
  await browser.close()
}

const unexpected = problems.filter((p) => !/requestfailed: .*(ERR_ABORTED)/.test(p)) // le flux et les lectures coupés par une navigation
if (unexpected.length) console.log(`\n  Problèmes de console :\n   - ${unexpected.join('\n   - ')}`)
if (r.failures.length || unexpected.length) {
  console.log(`\n${r.failures.length} étape(s) en échec, ${unexpected.length} problème(s) de console`)
  process.exit(1)
}
console.log('\nScénario complet : OK')
