"""Le rendu HTML des gabarits d'impression : cellules, blocs, CSS, `render_html`.

Extrait de `printing.py` (découpe architecture.md §4) ; le vocabulaire est dans `template.py`.
"""

from __future__ import annotations

import re
from decimal import Decimal, InvalidOperation
from html import escape
from typing import Any, Mapping, Sequence
from xcore_doctype.features.printing import print_document, qrcodes
from xcore_doctype.core.decimals import canonical, to_decimal
from xcore_doctype.features.notifications.notification_rules import render as render_text
from xcore_doctype.core.schema import DECIMAL_TYPES, DocTypeDef

from xcore_doctype.features.printing.template import (
    FieldsBlock,
    Formats,
    Linked,
    Money,
    NUMERIC,
    PageBreakBlock,
    PageSetup,
    PrintBlock,
    PrintTemplate,
    QrBlock,
    SpacerBlock,
    TableBlock,
    TextBlock,
    TitleBlock,
    Titles,
    TotalsBlock,
)

_PAGE_COUNTER = re.compile(r"\{(page|pages)\}")


# ── Rendu ─────────────────────────────────────────────────────────────────────


def _label(field: Any, fallback: str) -> str:
    return escape(getattr(field, "label", None) or fallback)


def _number(value: float) -> str:
    """Un FLOTTANT sur du papier, sans ses artefacts binaires. `3.0 × 19.9` vaut `59.699999999999996` en
    machine, et ce nombre-là n'a rien à faire sur une facture.

    Ce n'est pas la réponse au problème de l'argent — la réponse est `Decimal`, exact et à l'échelle déclarée,
    et le moteur refuse déjà un flottant pour un montant. Mais un `Number` existe (une quantité, un poids), et
    quand il s'imprime il ne doit pas montrer le bruit de sa représentation. Jamais d'exposant non plus : une
    pièce comptable n'affiche pas `1,23e+06`.
    """
    if value != value or value in (float("inf"), float("-inf")):  # le moteur ne stocke ni NaN ni Infinity
        return ""
    text = f"{value:.6f}".rstrip("0").rstrip(".")
    return text or "0"


def _cell(value: Any, field: Any, titles: Mapping[tuple[str, str], str] | None = None, code: str | None = None, fmt: Formats | None = None) -> str:
    """La valeur d'un champ, en texte ÉCHAPPÉ. Un Decimal garde sa chaîne canonique : il ne passe pas par un float.

    Un LIEN montre le TITRE de ce qu'il désigne, jamais son identifiant : sur une facture, « Société Durand »
    et non « c99464b32801 ». C'est la convention du reste du moteur (`document.py` le dit en ces termes pour un
    refus de suppression) et sans elle un document imprimé est illisible — c'est ce que le premier PDF de bout
    en bout a montré. L'appelant résout les titres (lui seul a les droits et la base) ; ici on ne fait que les
    employer, et un titre absent laisse l'identifiant, qui vaut mieux qu'un vide.

    `fmt` : nombres et dates écrits pour un LECTEUR (`Formats`), d'après le TYPE du champ — jamais d'après l'allure de la valeur : un
    Text « 2026 » ou un code postal reste ce qu'il est. Sans `fmt`, la forme stockée.
    """
    if value is None or isinstance(value, (list, dict)):
        return ""
    kind = getattr(field, "fieldtype", None)
    if code and isinstance(value, str) and value:
        return f"{escape(fmt.number(value) if fmt else value)} {escape(code)}"  # un montant et sa devise : « 1 200,00 EUR »
    if isinstance(value, bool):
        return "Oui" if value else "Non"
    if isinstance(value, float):
        return escape(fmt.number(_number(value)) if fmt else _number(value))
    if fmt is not None:
        if isinstance(value, int) and kind in NUMERIC:
            return escape(fmt.number(str(value)))
        if isinstance(value, str) and kind in DECIMAL_TYPES:
            return escape(fmt.number(value))
        if isinstance(value, str) and kind == "Date":
            return escape(fmt.date(value))
        if isinstance(value, str) and kind == "Datetime":
            return escape(fmt.instant(value))
    if titles and field is not None and isinstance(value, str) and field.fieldtype in ("Link", "DynamicLink"):
        found = titles.get((str(field.options), value))
        if found:
            return escape(found)
    return escape(str(value))


def _sum(rows: Sequence[Mapping[str, Any]], name: str, field: Any, fmt: Formats | None = None) -> str:
    """La somme d'une colonne, EXACTE (`Decimal`), rendue à l'échelle du champ — puis écrite comme les cellules (`fmt`)."""
    shown = fmt.number if fmt else (lambda text: text)
    total = Decimal(0)
    for row in rows:
        raw = row.get(name)
        if raw is None:
            continue
        try:
            total += to_decimal(raw)
        except (ArithmeticError, InvalidOperation, ValueError, TypeError):
            continue  # une valeur illisible dans une ligne déjà écrite ne casse pas l'impression
    if field is not None and field.fieldtype in DECIMAL_TYPES:
        return escape(shown(canonical(total, int(field.decimals or 0))))
    if field is not None and field.fieldtype == "Int":
        return escape(shown(str(int(total))))
    return escape(shown(_number(float(total))))  # le même rendu qu'une cellule : un seul formatage de flottant


def render_html(
    template: PrintTemplate,
    definition: DocTypeDef,
    data: Mapping[str, Any],
    *,
    name: str,
    children: Mapping[str, Any] | None = None,
    css_extra: str = "",
    titles: Titles = None,
    images: Mapping[str, str] | None = None,
    linked: Linked | None = None,
    formats: Formats | None = None,
) -> str:
    """Le document, en HTML prêt pour le moteur PDF. Pur : rien n'est lu ni écrit.

    `formats` : comment écrire nombres et dates (langue, format de date et fuseau de l'organisation, que l'appelant connaît) ; sans
    lui, ou si le gabarit dit `raw_values`, la forme stockée.

    `images` : pour un document libre, l'URL `data:` de chaque image citée, résolue par l'appelant (une image
    absente de la table ne s'imprime pas).

    `children` : par champ Table, la définition du DocType de ses lignes (pour les libellés et les échelles).
    `css_extra` : ce qui passe APRÈS la feuille de style, donc ce qui gagne (les marges
    réservées par un fond PDF, `reserved_margins_css`). Écrit tel quel, à un refus près (`_checked_css`).
    """
    fields = definition.field_map
    values = {"doctype": definition.label or definition.name, "name": name}
    money = Money(definition, data, children or {}, linked or {})
    fmt = None if template.raw_values else formats
    body: list[str] = []
    if template.document is not None:
        # Le document libre est ENVELOPPÉ : une image « devant le texte » se place depuis le coin de la zone
        # imprimable de la première page, comme dans l'éditeur.
        def value(token: str) -> str:
            if token in ("name", "doctype"):
                return escape(values[token])
            field_name = token[4:]
            return _cell(data.get(field_name), fields.get(field_name), titles, money.code(fields.get(field_name)), fmt)

        inner = print_document.render(
            template.document.root,
            value=value,
            block=lambda b: _render_block(b, definition, data, fields, children or {}, values, titles, money, fmt),
            image=lambda fid: (images or {}).get(fid),
        )
        body.append(f'<div class="doc">{inner}</div>')
    else:
        for block in template.blocks or []:
            body.append(_render_block(block, definition, data, fields, children or {}, values, titles, money, fmt))
    return (
        "<!doctype html>\n<html><head><meta charset=\"utf-8\"><title>"
        + escape(f"{definition.label or definition.name} {name}")
        + "</title><style>"
        + _stylesheet(template.page)
        + page_bands_css(template.page, values, _readable(data, fields, fmt))
        + (print_document.STYLESHEET if template.document is not None else "")
        + _checked_css(css_extra)
        + "</style></head><body>"
        + "".join(body)
        + "</body></html>"
    )


def linked_values(
    template: PrintTemplate, definition: DocTypeDef, data: Mapping[str, Any], children: Mapping[str, Any] | None = None
) -> dict[str, set[str]]:
    """`{DocType cible: {noms cités}}` pour les LIENS que ce gabarit va imprimer. Pur : rien n'est lu.

    L'appelant s'en sert pour résoudre les titres en une lecture par type visé, et SEULEMENT ce que le gabarit
    montre : un document a cent champs, une facture en imprime dix. Un DynamicLink dit sa cible dans un champ
    voisin, lu ici sur la donnée.
    """
    wanted: dict[str, set[str]] = {}

    def note(field: Any, container: Mapping[str, Any]) -> None:
        if field is None or field.fieldtype not in ("Link", "DynamicLink"):
            return
        value = container.get(field.fieldname)
        if not isinstance(value, str) or not value:
            return
        target = str(field.options) if field.fieldtype == "Link" else container.get(str(field.options))
        if isinstance(target, str) and target:
            wanted.setdefault(target, set()).add(value)

    fields = definition.field_map
    if template.document is not None:
        for name in print_document.values_cited(template.document.root):
            note(fields.get(name), data)
    for block in template.all_blocks():
        if isinstance(block, (FieldsBlock, TotalsBlock)):
            for name in block.fields:
                note(fields.get(name), data)
        elif isinstance(block, TableBlock):
            child = (children or {}).get(block.field)
            rows = data.get(block.field)
            if child is None or not isinstance(rows, list):
                continue
            columns = [c.field for c in block.columns] + ([block.group_by] if block.group_by else [])
            for row in rows:
                if not isinstance(row, Mapping):
                    continue
                for name in columns:
                    note(child.field_map.get(name), row)
    return wanted


def content_files(template: PrintTemplate) -> list[str]:
    """Les fichiers (images) qu'un document libre cite : le service les résout en URL `data:`."""
    return list(template.document.files) if template.document is not None else []


def reserved_margins_css(page: PageSetup, *, top: int = 0, bottom: int = 0) -> str:
    """La règle `@page` qui RÉSERVE les zones qu'un fond PDF occupe : le contenu s'y interdit (process/impression.md §5).

    Elle s'ajoute aux marges du gabarit et passe après la feuille de style, donc elle gagne (cascade CSS). Vide
    quand il n'y a rien à réserver, pour que le HTML d'un aperçu ordinaire ne change pas d'un caractère.
    """
    if not top and not bottom:
        return ""
    return f"@page{{margin-top:{page.top + top}mm;margin-bottom:{page.bottom + bottom}mm}}"


def _render_block(block: PrintBlock, definition: DocTypeDef, data: Mapping[str, Any],
                  fields: Mapping[str, Any], children: Mapping[str, Any], values: Mapping[str, str],
                  titles: Titles = None, money: Money | None = None, fmt: Formats | None = None) -> str:
    money = money or Money(definition, data, children, {})
    if isinstance(block, TitleBlock):
        return f"<h1>{escape(render_text(block.text, values, _readable(data, fields, fmt)))}</h1>"
    if isinstance(block, TextBlock):
        return f"<p class=t>{escape(render_text(block.text, values, _readable(data, fields, fmt)))}</p>"
    if isinstance(block, SpacerBlock):
        return f'<div style="height:{block.size}mm"></div>'
    if isinstance(block, PageBreakBlock):
        return '<div class="pb"></div>'
    if isinstance(block, FieldsBlock):
        return _render_fields(block, data, fields, titles, money, fmt)
    if isinstance(block, TotalsBlock):
        return _render_totals(block, data, fields, titles, money, fmt)
    if isinstance(block, TableBlock):
        return _render_table(block, data, children.get(block.field), titles, money, fmt)
    if isinstance(block, QrBlock):
        return _render_qr(block, data)
    return ""


def _render_qr(block: QrBlock, data: Mapping[str, Any]) -> str:
    value = data.get(block.field)
    if not isinstance(value, str) or not value.strip():
        return ""
    try:
        src = qrcodes.data_uri(value)
    except ValueError:  # trop long pour un QR lisible : rien plutôt qu'une image fausse (la limite est dite dans `qrcodes`)
        return ""
    caption = f'<div class="qr-label">{escape(block.label)}</div>' if block.label else ""
    return (f'<div class="qr" style="text-align:{block.align}"><img src="{src}" alt="QR" '
            f'style="width:{block.size}mm;height:{block.size}mm">{caption}</div>')


def _readable(data: Mapping[str, Any], fields: Mapping[str, Any], fmt: Formats | None) -> Mapping[str, Any]:
    """Les données telles qu'un TEXTE les cite (`{{ doc.date }}` dans un titre) : nombres et dates écrits comme dans les cellules."""
    if fmt is None:
        return data
    out = dict(data)
    for name, value in data.items():
        kind = getattr(fields.get(name), "fieldtype", None)
        if isinstance(value, bool) or not isinstance(value, (str, int, float)):
            continue
        if kind in NUMERIC:
            out[name] = fmt.number(_number(value) if isinstance(value, float) else str(value))
        elif kind == "Date" and isinstance(value, str):
            out[name] = fmt.date(value)
        elif kind == "Datetime" and isinstance(value, str):
            out[name] = fmt.instant(value)
    return out


def _render_fields(block: FieldsBlock, data: Mapping[str, Any], fields: Mapping[str, Any], titles: Titles, money: Money, fmt: Formats | None = None) -> str:
    cells = [
        f"<td><span class=k>{_label(fields.get(n), n)}</span><br>{_cell(data.get(n), fields.get(n), titles, money.code(fields.get(n)), fmt)}</td>"
        for n in block.fields
    ]
    rows = [cells[i : i + block.columns] for i in range(0, len(cells), block.columns)]
    pad = lambda r: r + ["<td></td>"] * (block.columns - len(r))  # noqa: E731 — une ligne incomplète garde ses colonnes
    head = f"<h2>{escape(block.label)}</h2>" if block.label else ""
    return head + '<table class="fields">' + "".join(f"<tr>{''.join(pad(r))}</tr>" for r in rows) + "</table>"


def _render_totals(block: TotalsBlock, data: Mapping[str, Any], fields: Mapping[str, Any], titles: Titles, money: Money, fmt: Formats | None = None) -> str:
    last = len(block.fields) - 1
    rows = []
    for i, n in enumerate(block.fields):
        strong = ' class="grand"' if i == last else ""
        rows.append(f"<tr{strong}><td>{_label(fields.get(n), n)}</td><td class=r>{_cell(data.get(n), fields.get(n), titles, money.code(fields.get(n)), fmt)}</td></tr>")
    return '<table class="totaux">' + "".join(rows) + "</table>"


def _render_table(block: TableBlock, data: Mapping[str, Any], child: Any, titles: Titles, money: Money, fmt: Formats | None = None) -> str:
    rows = data.get(block.field)
    rows = [r for r in rows if isinstance(r, Mapping)] if isinstance(rows, list) else []
    child_fields = child.field_map if child is not None else {}
    head = "".join(
        f'<th class={c.align or "left"}'
        + (f' style="width:{c.width}%"' if c.width else "")
        + f">{escape(c.label) if c.label else _label(child_fields.get(c.field), c.field)}</th>"
        for c in block.columns
    )
    thead = f"<thead><tr>{head}</tr></thead>" if block.repeat_header else ""
    groups: list[tuple[Any, list[Mapping[str, Any]]]] = []
    if block.group_by is None:
        groups = [(None, rows)]
    else:
        seen: dict[Any, list[Mapping[str, Any]]] = {}
        for row in rows:  # l'ordre de PREMIÈRE apparition : celui que l'utilisateur a saisi
            seen.setdefault(row.get(block.group_by), []).append(row)
        groups = list(seen.items())
    out: list[str] = []
    for key, members in groups:
        if block.group_by is not None:
            out.append(f'<tr class="grp"><td colspan={len(block.columns)}>{_cell(key, child_fields.get(block.group_by), titles, None, fmt)}</td></tr>')
        for row in members:
            strong = ' class="em"' if block.emphasis is not None and row.get(block.emphasis) is True else ""
            out.append(f"<tr{strong}>" + "".join(
                f"<td class={c.align or 'left'}>"
                f"{_cell(row.get(c.field), child_fields.get(c.field), titles, money.code(child_fields.get(c.field), row, block.field), None if c.raw else fmt)}</td>"
                for c in block.columns) + "</tr>")
        if block.subtotal:
            cells = []
            for c in block.columns:
                if c.field in block.subtotal:
                    code = money.code(child_fields.get(c.field), members[0], block.field) if members else None
                    total = _sum(members, c.field, child_fields.get(c.field), None if c.raw else fmt) + (f" {escape(code)}" if code else "")
                    cells.append(f"<td class={c.align or 'right'}>{total}</td>")
                else:
                    cells.append(f"<td class={c.align or 'left'}></td>")
            out.append('<tr class="sub">' + "".join(cells) + "</tr>")
    label = f"<h2>{escape(block.label)}</h2>" if block.label else ""
    return f'{label}<table class="lines {block.style} {block.density}">{thead}<tbody>{"".join(out)}</tbody></table>'


def _css_string(text: str) -> str:
    """Un texte dans une chaîne CSS, TOUT caractère non alphanumérique écrit `\\HHHHHH` (six chiffres : aucun séparateur à ajouter,
    donc aucune espace avalée après l'échappement). Ni guillemet, ni `<`, ni `&` ne sort tel quel : la chaîne ne peut ni se fermer,
    ni fermer la balise <style>, ni être relue comme une entité — le nom d'une société « Durand & Fils » s'imprime tel quel."""
    return '"' + "".join(c if c.isascii() and c.isalnum() else f"\\{ord(c):06x}" for c in text) + '"'


# La SEULE suite qui termine un élément de texte brut : voir `_checked_css`. Insensible à la casse, comme le tokenizer HTML.
_CLOSES_STYLE = re.compile(r"</style", re.IGNORECASE)


def _checked_css(css: str) -> str:
    """Du CSS d'appelant (`render_html(css_extra=…)`), posé TEL QUEL dans le <style>.

    Il était échappé en HTML, et c'était une faute : <style> est un élément de TEXTE BRUT, où les entités ne sont pas
    relues. L'échappement ne protégeait donc de rien et cassait le CSS — « &amp; » imprimé pour le `&` d'un `content:`,
    « &gt; » pour un sélecteur enfant, « &lt; » pour un `@media (width < 600px)`. C'est ce qui obligeait l'appelant à
    échapper lui-même ses chaînes (traoreera/doctype#63, qui a réglé le cas des bandes de page avec `_css_string`).

    Ce qui protège, c'est de refuser la seule suite capable de fermer la balise. Aucun CSS ne contient `</style` : on le
    refuse au lieu de le nettoyer, comme le reste du moteur (`print_document` refuse un style, il ne le corrige pas)."""
    if _CLOSES_STYLE.search(css):
        raise ValueError("css_extra ne peut pas contenir `</style` : il fermerait la feuille de style")
    return css


def page_bands_css(page: PageSetup, values: Mapping[str, str], data: Mapping[str, Any]) -> str:
    """Les boîtes de marge `@page` de l'en-tête et du pied de page. `{page}` / `{pages}` deviennent les compteurs du moteur de
    rendu (`counter(page)`, `counter(pages)`) ; le reste passe par la substitution bornée des textes, puis par `_css_string`."""
    out: list[str] = []
    for edge, band in page.bands():
        for zone, text in band.zones():
            shown = render_text(text, values, data)
            pieces: list[str] = []
            at = 0
            for m in _PAGE_COUNTER.finditer(shown):
                if m.start() > at:
                    pieces.append(_css_string(shown[at : m.start()]))
                pieces.append(f"counter({m.group(1)})")
                at = m.end()
            if at < len(shown):
                pieces.append(_css_string(shown[at:]))
            if pieces:
                # `no-contextual` ICI AUSSI : une boîte de marge n'hérite pas de `body`, et sans lui le tiret entre deux chiffres
                # d'un numéro (« FA-2026-00001 ») sortait en glyphe sans correspondance Unicode — introuvable dans le PDF (mesuré).
                out.append(f"@{edge}-{zone}{{content:{' '.join(pieces)};font-family:sans-serif;font-size:8pt;color:#555;"
                           "font-variant-ligatures:no-contextual}")
    return f"@page{{{''.join(out)}}}" if out else ""


def _stylesheet(page: PageSetup) -> str:
    """La feuille de style. Flux et tableaux SEULEMENT : le moteur ne connaît pas CSS grid."""
    size = f"{page.size} {page.orientation}" if page.orientation == "landscape" else page.size
    return (
        f"@page{{size:{size};margin:{page.top}mm {page.right}mm {page.bottom}mm {page.left}mm}}"
        # `no-contextual` : une police comme Inter remplace le tiret ENTRE DEUX CHIFFRES par une variante sans
        # correspondance Unicode — « FA-2026-00001 » s'imprimait juste mais ne se retrouvait plus en cherchant dans
        # le PDF (le texte extrait portait U+E088). Un numéro de facture doit se copier et se chercher.
        "body{font-family:sans-serif;font-size:10pt;color:#000;margin:0;font-variant-ligatures:no-contextual}"
        "h1{font-size:16pt;margin:0 0 5mm}h2{font-size:11pt;margin:5mm 0 2mm}"
        "p.t{margin:2mm 0;white-space:pre-wrap}"
        "span.k{font-size:8pt;color:#555}"
        "div.qr{margin:2mm 0;break-inside:avoid}div.qr img{image-rendering:pixelated}div.qr-label{font-size:7pt;color:#555}"
        "table.fields{width:100%;border-collapse:collapse;margin-bottom:4mm}"
        "table.fields td{padding:1mm 2mm 1mm 0;vertical-align:top}"
        "table.lines{width:100%;border-collapse:collapse}"
        "table.lines thead{display:table-header-group}"  # l'en-tête se répète : mesuré sur 11 pages
        "table.lines tbody tr{page-break-inside:avoid}"
        + print_document.table_css()
        + "table.lines.normal th,table.lines.normal td{padding:1.2mm 2mm}"
        "table.lines.compact th,table.lines.compact td{padding:0.6mm 1.5mm;font-size:9pt}"
        "tr.grp td{font-weight:bold;background:#f4f4f4}"
        "tr.sub td{font-weight:bold;border-top:0.3mm solid #888}"
        "table.lines tr.em td{font-weight:bold;border-top:0.3mm solid #888}"
        "table.totaux{margin:5mm 0 0 auto;width:70mm;border-collapse:collapse}"
        "table.totaux td{padding:1mm 0}table.totaux tr.grand td{font-weight:bold;border-top:0.3mm solid #000}"
        ".left{text-align:left}.right{text-align:right}.center{text-align:center}td.r,th.r{text-align:right}"
        ".pb{page-break-before:always}"
    )


