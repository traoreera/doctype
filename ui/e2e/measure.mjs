/** Mesures faites DANS la page (`page.evaluate(measure)`) : contraste de chaque texte contre son fond effectif, cibles, noms, débordement. */
export const measure = () => {
  const out = { contrast: [], small: [], overflow: false, noName: [], noLabel: [] }
  const parse = (c) => { const m = c.match(/rgba?\(([^)]+)\)/); if (!m) return null; const p = m[1].split(',').map((x) => parseFloat(x)); return { r: p[0], g: p[1], b: p[2], a: p[3] ?? 1 } }
  const lum = ({ r, g, b }) => { const f = (v) => { v /= 255; return v <= 0.03928 ? v / 12.92 : ((v + 0.055) / 1.055) ** 2.4 }; return 0.2126 * f(r) + 0.7152 * f(g) + 0.0722 * f(b) }
  const bgOf = (el) => {
    let layers = []
    for (let e = el; e; e = e.parentElement) {
      const c = parse(getComputedStyle(e).backgroundColor)
      if (c && c.a > 0) { layers.push(c); if (c.a >= 1) break }
    }
    let base = { r: 255, g: 255, b: 255 }
    if (!layers.length || layers[layers.length - 1].a < 1) base = parse(getComputedStyle(document.body).backgroundColor) ?? base
    for (const c of layers.reverse()) base = { r: c.r * c.a + base.r * (1 - c.a), g: c.g * c.a + base.g * (1 - c.a), b: c.b * c.a + base.b * (1 - c.a) }
    return base
  }
  const seen = new Set()
  for (const el of document.querySelectorAll('body *')) {
    if (!el.childNodes.length) continue
    const own = [...el.childNodes].filter((n) => n.nodeType === 3 && n.textContent.trim()).map((n) => n.textContent.trim()).join(' ')
    if (!own) continue
    const r = el.getBoundingClientRect()
    const cs = getComputedStyle(el)
    if (r.width < 2 || r.height < 2 || cs.visibility === 'hidden' || cs.display === 'none' || parseFloat(cs.opacity) === 0) continue
    const fg = parse(cs.color); if (!fg) continue
    const bg = bgOf(el)
    const a = fg.a
    const mixed = { r: fg.r * a + bg.r * (1 - a), g: fg.g * a + bg.g * (1 - a), b: fg.b * a + bg.b * (1 - a) }
    const l1 = lum(mixed), l2 = lum(bg)
    const ratio = (Math.max(l1, l2) + 0.05) / (Math.min(l1, l2) + 0.05)
    const size = parseFloat(cs.fontSize); const bold = parseInt(cs.fontWeight, 10) >= 700
    const need = size >= 24 || (size >= 18.66 && bold) ? 3 : 4.5
    const key = `${el.tagName}.${el.className}|${own.slice(0, 30)}`
    if (ratio < need && !seen.has(key)) { seen.add(key); out.contrast.push({ text: own.slice(0, 40), ratio: Math.round(ratio * 100) / 100, need, size, cls: String(el.className).slice(0, 40) }) }
  }
  for (const el of document.querySelectorAll('button, a[href], [role="button"], input:not([type="hidden"]), select, [role="checkbox"], .p-checkbox')) {
    const r = el.getBoundingClientRect(); const cs = getComputedStyle(el)
    if (r.width === 0 || r.height === 0 || cs.visibility === 'hidden') continue
    if (el.classList.contains('visually-hidden') || el.classList.contains('cell-link')) continue // une case masquée n'est pas une cible ; un lien dans du texte est exempté (WCAG 2.5.8)
    const grow = el.classList.contains('p-checkbox') || el.classList.contains('p-checkbox-input') ? 8 : 0 // la zone sensible d'une case déborde de 4 px de chaque côté (::after)
    if (r.width + grow < 24 || r.height + grow < 24) out.small.push({ el: `${el.tagName.toLowerCase()}${el.className ? '.' + String(el.className).split(' ')[0] : ''}`, w: Math.round(r.width), h: Math.round(r.height), label: (el.getAttribute('aria-label') || el.textContent || '').trim().slice(0, 24) })
    const named = el.getAttribute('aria-label') || el.getAttribute('aria-labelledby') || el.getAttribute('title') || (el.textContent || '').trim() || el.getAttribute('placeholder')
    if (!named && (el.tagName === 'BUTTON' || el.tagName === 'A') ) out.noName.push(`${el.tagName.toLowerCase()}.${String(el.className).split(' ')[0]}`)
    if (el.tagName === 'INPUT' && !el.getAttribute('aria-label') && !el.getAttribute('aria-labelledby') && !(el.id && document.querySelector(`label[for="${el.id}"]`)) && !el.closest('label') && !el.getAttribute('placeholder')) out.noLabel.push(`${el.type}#${el.id || el.name || ''}`)
  }
  out.overflow = document.documentElement.scrollWidth > document.documentElement.clientWidth + 1
  return out
}
