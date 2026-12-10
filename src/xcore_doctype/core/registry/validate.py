"""La validation croisée des définitions : liens, mappings, fetch, nommage, unités, compute."""


import asyncio
import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Awaitable, Callable, Mapping, Sequence

import yaml

from xcore_doctype.core.builder import SYSTEM_FILTERS, CompiledDocType
from xcore_doctype.features.dashboards import MAX_BLOCKS, MAX_COMPOSED_BLOCKS, check_measured
from xcore_doctype.features.desk_extensions import DeskExtensions
from xcore_doctype.core.errors import InvalidDefinition, NotFound, ValidationFailed
from xcore_doctype.core.expr import ExprError
from xcore_doctype.features.extensions import Extension, merge, parse_extension, target_problem
from xcore_doctype.core.mapping import mappable_types, same_number_kind
from xcore_doctype.core.compute import compute_order, compute_problems, parse_compute
from xcore_doctype.features.printing.print_data import PrintSource, compile_source
from xcore_doctype.features.printing.template import parse_template, template_fields_problems
from xcore_doctype.core.schema import LINK_FILTER_REF, NAMING_FIELD_TYPES, PARENT_PREFIX, DocTypeDef, NamingTemplate, parse_definition
from xcore_doctype.features.translations import Translations
from xcore_doctype.features.workspaces import WorkspaceContribution, WorkspaceDef, parse_contribution, parse_workspace, with_contributions

from .base import *  # noqa: F401,F403
from .base import _SUFFIXES, _filter_incompatible  # noqa: F401


class _Validate:
    def validate_links(self, only: list[str] | None = None, *, allow_missing: bool = False) -> None:
        """Toute cible de champ Link doit être un DocType chargé : sinon aucun document ne pourrait jamais la satisfaire.

        À appeler une fois TOUS les dossiers de l'opérateur chargés (une définition peut viser un DocType défini plus loin).
        `only` limite le contrôle à ces DocTypes : un plugin qui arrive ne répond pas des défauts des autres. `allow_missing` (modules frères) :
        une cible pas encore chargée n'est pas une faute — le type reste incomplet (`incomplete`) jusqu'à son arrivée, où tout se refait.
        """
        problems: list[str] = []
        self._link_problems(only, problems, allow_missing=allow_missing)
        if problems:
            raise InvalidDefinition("champs Link invalides :\n" + "\n".join(f"  - {p}" for p in problems))
    def link_problems(self, name: str) -> list[str]:
        """Les mêmes contrôles, pour UN DocType, rendus au lieu d'être levés (cibles absentes tolérées) : ce qu'on refait à l'arrivée d'un frère."""
        problems: list[str] = []
        self._link_problems([name], problems, allow_missing=True)
        return problems
    def _link_problems(self, only: list[str] | None, problems: list[str], *, allow_missing: bool) -> None:
        for name in (self.names() if only is None else sorted(only)):
            self._check_units(name, problems)
            self._check_currencies(name, problems)
            self._check_naming_template(name, problems)
            self._check_compute(name, problems)
            self._check_fetch(name, problems)
            self._check_link_filters(name, problems)
            self._check_dynamic(name, problems, allow_missing=allow_missing)
            self._check_mappings(name, problems, allow_missing=allow_missing)
            self._check_cancel_ignores(name, problems, allow_missing=allow_missing)
            for f in self._items[name].definition.fields:
                if f.fieldtype != "Link":
                    continue
                target = self._items.get(str(f.options))
                if target is None and allow_missing:
                    continue
                if target is None:
                    problems.append(f"{name}.{f.fieldname}: DocType cible inconnu {f.options!r}")
                elif target.definition.istable:
                    problems.append(f"{name}.{f.fieldname}: {f.options!r} est un DocType enfant, on ne peut pas le citer par un Link")
                elif (allowed := f.allowed_docstatus) is not None and 0 not in allowed and not target.definition.submittable:
                    problems.append(
                        f"{name}.{f.fieldname}: `target_status` vise {f.options!r}, qui n'est jamais soumettable : aucun document ne satisfera jamais cette contrainte"
                    )
    def _check_cancel_ignores(self, name: str, problems: list[str], *, allow_missing: bool = False) -> None:
        """`cancel_ignores` ne nomme que ce qui pourrait VRAIMENT bloquer l'annulation : un type connu, soumettable (un brouillon ou un
        type sans état ne bloque jamais), qui cite celui-ci par un Link ou un DynamicLink. Un nom de trop dirait « ignoré » d'une chose
        qui n'existe pas — et une faute de frappe laisserait la vraie écriture bloquer sans que personne comprenne pourquoi."""
        citing = {r.doctype for r in self.referrers(name)}
        for other in self._items[name].definition.cancel_ignores:
            target = self._items.get(other)
            if target is None:
                if not allow_missing:
                    problems.append(f"{name}.cancel_ignores: DocType inconnu {other!r}")
                continue
            if not target.definition.submittable:
                problems.append(f"{name}.cancel_ignores: {other!r} n'est pas soumettable, il ne bloque jamais une annulation")
            elif other not in citing:
                problems.append(f"{name}.cancel_ignores: {other!r} ne cite pas {name} (ni Link ni DynamicLink)")

    # Les deux prédicats de type vivent dans `mapping.py`, avec la logique qu'ils gouvernent (import local : `mapping`
    # Les deux prédicats de type vivent dans `mapping.py`, avec la logique qu'ils gouvernent (import local : `mapping`
    # importe `schema`, et le registre n'a besoin d'eux qu'ici).
    def _check_mappings(self, name: str, problems: list[str], *, allow_missing: bool = False) -> None:
        """`created_from` (process/mapper.md §6) : tout ce qui rendrait un préremplissage impossible échoue ICI, au chargement.

        Rien n'est vérifié à la première saisie : une source inconnue, un champ absent d'un côté, deux quantités de genres
        différents sont des fautes de DÉFINITION, et le moteur refuse de charger plutôt que de servir un brouillon faux.
        """
        d = self._items[name].definition
        for m in d.created_from or []:
            where = f"{name}.created_from[{m.source}]"
            src = self._items.get(m.source)
            if src is None and allow_missing:
                continue  # un module frère pas encore chargé : contrôlé à son arrivée
            if src is None:
                problems.append(f"{where}: source inconnue {m.source!r} (chargez-la avant, ou nommez-la dans `requires`)")
                continue
            s = src.definition
            if s.istable:
                problems.append(f"{where}: {m.source!r} est un DocType enfant, il n'a pas de documents à copier")
                continue
            if s.single or s.source is not None:
                problems.append(f"{where}: {m.source!r} est {'un document unique' if s.single else 'un DocType virtuel'}, il ne peut pas être une source")
                continue
            if m.source_status == "submitted" and not s.submittable:
                problems.append(
                    f"{where}: `source_status: submitted` mais {m.source!r} n'est jamais soumettable : aucun document ne serait jamais mappable"
                )
            self._check_mapped_fields(where, d, s, m.fields, m.exclude, problems)
            for target_table, lines in m.lines.items():
                self._check_mapped_lines(where, d, s, target_table, lines, problems)
    def _check_mapped_fields(self, where: str, d: Any, s: Any, mapped: Mapping[str, str], exclude: Sequence[str], problems: list[str]) -> None:
        """Les exceptions de recopie : les deux champs existent, et la valeur de l'un sera acceptée par l'autre."""
        for target_field, source_field in mapped.items():
            tf, sf = d.field_map.get(target_field), s.field_map.get(source_field)
            if tf is None:
                problems.append(f"{where}: fields: {target_field!r} n'est pas un champ de {d.name}")
            if sf is None:
                problems.append(f"{where}: fields: {source_field!r} n'est pas un champ de {s.name}")
            if tf is not None and sf is not None and not mappable_types(sf, tf):
                problems.append(
                    f"{where}: fields: {source_field!r} ({sf.fieldtype}) ne peut pas remplir {target_field!r} ({tf.fieldtype})"
                )
        for field in exclude:
            if field not in d.field_map:
                problems.append(f"{where}: exclude: {field!r} n'est pas un champ de {d.name}")
    def _check_mapped_lines(self, where: str, d: Any, s: Any, target_table: str, lines: Any, problems: list[str]) -> None:
        """Une table se remplit depuis une table, et les champs de trace sont du bon genre sur la LIGNE cible."""
        at = f"{where}.lines.{target_table}"
        tfield, sfield = d.field_map.get(target_table), s.field_map.get(lines.from_)
        if tfield is None or tfield.fieldtype != "Table":
            problems.append(f"{at}: {target_table!r} n'est pas un champ Table de {d.name}")
            return
        if sfield is None or sfield.fieldtype != "Table":
            problems.append(f"{at}: from: {lines.from_!r} n'est pas un champ Table de {s.name}")
            return
        target_child, source_child = self._items.get(str(tfield.options)), self._items.get(str(sfield.options))
        if target_child is None or source_child is None:
            return  # le DocType de lignes manquant est déjà signalé par la compilation
        tc, sc = target_child.definition, source_child.definition
        self._check_mapped_fields(at, tc, sc, lines.fields, lines.exclude, problems)
        if lines.reference is not None:
            ref = tc.field_map.get(lines.reference)
            if ref is None or ref.fieldtype != "Text":
                problems.append(f"{at}: reference: {lines.reference!r} doit être un champ Text de {tc.name} (il porte l'indice de la ligne source)")
        if lines.document is not None:
            doc = tc.field_map.get(lines.document)
            if doc is None or doc.fieldtype != "Link":
                problems.append(f"{at}: document: {lines.document!r} doit être un champ Link de {tc.name}")
            elif str(doc.options) != s.name:
                problems.append(f"{at}: document: {lines.document!r} vise {doc.options!r}, pas la source {s.name!r}")
        if lines.quantity is not None:
            sq, tq = sc.field_map.get(lines.quantity.source), tc.field_map.get(lines.quantity.target)
            if sq is None:
                problems.append(f"{at}: quantity.source: {lines.quantity.source!r} n'est pas un champ de {sc.name}")
            if tq is None:
                problems.append(f"{at}: quantity.target: {lines.quantity.target!r} n'est pas un champ de {tc.name}")
            if sq is not None and tq is not None and not same_number_kind(sq, tq):
                problems.append(
                    f"{at}: quantity: {lines.quantity.source!r} ({sq.fieldtype}) et {lines.quantity.target!r} ({tq.fieldtype}) ne sont pas "
                    "des nombres du même genre : la soustraction du reste à faire doit rester exacte"
                )
    def _check_fetch(self, name: str, problems: list[str]) -> None:
        """`fetch_from: lien.champ` : le Link vise un DocType chargé qui a ce champ, et la valeur copiée sera acceptée par le champ qui la reçoit."""
        d = self._items[name].definition
        for f in d.fields:
            if f.fetch_from is None:
                continue
            link_name, _, source_name = f.fetch_from.partition(".")
            link = d.field_map[link_name]  # la présence et le type du Link sont vérifiés par le schéma
            target = self._items.get(str(link.options))
            where = f"{name}.{f.fieldname}: fetch_from {f.fetch_from!r}"
            if target is None:
                continue  # la cible inconnue est signalée plus bas, avec les autres Link
            source = target.definition.field_map.get(source_name)
            if source is None:
                problems.append(f"{where} : le DocType {link.options!r} n'a pas de champ {source_name!r}")
                continue
            if (why := fetch_incompatible(f, source)) is not None:
                problems.append(f"{where} : {why}")
            elif not f.covers(source):
                # Droits par champ : la copie est faite par le serveur, pour tous. Moins réservée que sa source, elle la publierait.
                problems.append(
                    f"{where} : {link.options}.{source_name} est réservé en lecture ; {f.fieldname!r} doit l'être au moins autant "
                    f"(`permissions.read` parmi : {', '.join(sorted(source.read_grants or []))})"
                )
    def _check_link_filters(self, name: str, problems: list[str]) -> None:
        """`link_filters` (D29) : les champs filtrés existent chez la CIBLE, s'y filtrent, et la valeur donnée leur convient.

        Une valeur littérale passe par le `coerce_filter` de la cible : exactement le contrôle qu'un filtre de liste subirait, donc
        une faute de définition échoue au chargement et jamais à la première saisie. Une valeur `$champ` est comparée en TYPE au
        champ filtré (un Link se filtre par un Link vers le même DocType, un Select par les mêmes valeurs).
        """
        d = self._items[name].definition
        for f in d.fields:
            if not f.link_filters:
                continue
            target = self._items.get(str(f.options))
            if target is None:
                continue  # cible inconnue : signalée avec les autres Link
            for key, value in f.link_filters.items():
                where = f"{name}.{f.fieldname}: link_filters.{key}"
                filtered = target.definition.field_map.get(key)
                if filtered is None and key not in SYSTEM_FILTERS:
                    problems.append(f"{where} : le DocType {f.options!r} n'a pas de champ {key!r}")
                    continue
                if filtered is not None and filtered.read_grants is not None:
                    # Le contrôle à l'écriture (`link_filtered`) dirait à qui choisit le lien si la cible vérifie le filtre : une lecture du champ réservé.
                    problems.append(f"{where} : {f.options}.{key} est réservé en lecture (`permissions.read`), un filtre de lien le révélerait")
                    continue
                if isinstance(value, str) and value.startswith(LINK_FILTER_REF):
                    source = d.field_map[value[len(LINK_FILTER_REF):]]  # présence vérifiée par le schéma
                    if (why := _filter_incompatible(filtered, source, key)) is not None:
                        problems.append(f"{where} : {why}")
                    continue
                try:
                    target.coerce_filter(key, value)
                except ValidationFailed as e:
                    problems.append(f"{where} : {e.message or 'valeur refusée par le champ filtré'}")
    def _check_dynamic(self, name: str, problems: list[str], *, allow_missing: bool = False) -> None:
        """Un DynamicLink dont le champ de type est un Select ne peut désigner que des DocTypes chargés (les options le disent d'avance)."""
        d = self._items[name].definition
        for f in d.fields:
            if f.fieldtype != "DynamicLink":
                continue
            holder = d.field_map[str(f.options)]
            for option in (holder.options if holder.fieldtype == "Select" else None) or []:
                target = self._items.get(option)
                if target is None and allow_missing:
                    continue
                if target is None:
                    problems.append(f"{name}.{f.fieldname}: DynamicLink : l'option {option!r} de {holder.fieldname!r} n'est pas un DocType chargé")
                elif target.definition.istable:
                    problems.append(f"{name}.{f.fieldname}: DynamicLink : {option!r} est un DocType enfant, on ne peut pas le citer")
                elif (allowed := f.allowed_docstatus) is not None and 0 not in allowed and not target.definition.submittable:
                    problems.append(
                        f"{name}.{f.fieldname}: `target_status` peut viser {option!r}, qui n'est jamais soumettable : aucun document ne satisfera jamais cette contrainte"
                    )
    def _check_naming_template(self, name: str, problems: list[str]) -> None:
        """`naming: {template}` : un jeton `{lien.champ}` doit désigner un champ simple d'une cible STOCKÉE (le serveur la relit pour
        composer le nom). Cible pas encore chargée : tolérée (pairs), le contrôle se refait à son arrivée."""
        d = self._items[name].definition
        if not isinstance(d.naming, NamingTemplate):
            return
        for first, rest in d.naming.tokens:
            if rest is None:
                continue
            target = self._items.get(str(d.field_map[first].options))
            if target is None:
                continue
            where = f"{name}: naming.template {{{first}.{rest}}}"
            cited = target.definition.field_map.get(rest)
            if target.definition.source is not None:
                problems.append(f"{where} : {target.definition.name} est un DocType virtuel, le serveur ne peut pas y lire le nom")
            elif cited is None:
                problems.append(f"{where} : le DocType {target.definition.name!r} n'a pas de champ {rest!r}")
            elif cited.fieldtype not in NAMING_FIELD_TYPES:
                problems.append(f"{where} : {target.definition.name}.{rest} doit être de type {', '.join(NAMING_FIELD_TYPES)} (c'est un {cited.fieldtype})")
            elif cited.read_grants is not None:
                problems.append(f"{where} : {target.definition.name}.{rest} est réservé en lecture (`permissions.read`), le nom du document le publierait")
    def _check_units(self, name: str, problems: list[str]) -> None:
        """`unit_from` doit désigner un champ qui existe : `uom` (même document ou même ligne) ou `item.uom` (champ Link, puis champ de la cible)."""
        d = self._items[name].definition
        for f in d.fields:
            if f.unit_from is None:
                continue
            first, _, rest = f.unit_from.partition(".")
            holder = d.field_map.get(first)
            where = f"{name}.{f.fieldname}: unit_from {f.unit_from!r}"
            if holder is None or holder.fieldtype == "Table":
                problems.append(f"{where} : champ inconnu {first!r}")
            elif not rest:
                if holder.fieldtype not in ("Text", "Select"):
                    problems.append(f"{where} : {first!r} doit être un texte (Text ou Select), pas un {holder.fieldtype}")
            elif holder.fieldtype != "Link":
                problems.append(f"{where} : {first!r} n'est pas un champ Link")
            else:
                target = self._items.get(str(holder.options))
                unit = target.definition.field_map.get(rest) if target is not None else None
                if target is not None and unit is None:
                    problems.append(f"{where} : le DocType {holder.options!r} n'a pas de champ {rest!r}")
                elif unit is not None and unit.fieldtype not in ("Text", "Select"):
                    problems.append(f"{where} : {holder.options}.{rest} doit être un texte (Text ou Select), pas un {unit.fieldtype}")

    # Ce qui porte un code de devise : un texte, ou un Link vers des devises (nommées par leur code, `naming: {field: …}`).
    CURRENCY_HOLDERS = ("Text", "Select", "Link")
    def _currency_problem(self, defn: DocTypeDef, source: str) -> str | None:
        """Le défaut de `source` (`currency` ou `company.default_currency`) lu dans `defn`, ou None. Cible absente : tolérée (pairs)."""
        first, _, rest = source.partition(".")
        holder = defn.field_map.get(first)
        if holder is None or holder.fieldtype == "Table":
            return f"champ inconnu {first!r}"
        if not rest:
            if holder.fieldtype not in self.CURRENCY_HOLDERS:
                return f"{first!r} doit porter un code de devise (Text, Select ou Link), pas un {holder.fieldtype}"
            return None
        if holder.fieldtype != "Link":
            return f"{first!r} n'est pas un champ Link"
        target = self._items.get(str(holder.options))
        code = target.definition.field_map.get(rest) if target is not None else None
        if target is not None and code is None:
            return f"le DocType {holder.options!r} n'a pas de champ {rest!r}"
        if code is not None and code.fieldtype not in self.CURRENCY_HOLDERS:
            return f"{holder.options}.{rest} doit porter un code de devise (Text, Select ou Link), pas un {code.fieldtype}"
        return None
    def _check_currencies(self, name: str, problems: list[str]) -> None:
        """`currency_from` doit désigner un champ qui porte un code de devise. Une ligne qui lit `parent_…` est jugée sur CHAQUE
        parent qui l'emploie (un enfant peut servir plusieurs parents) : c'est donc ici, au parent, qu'elle l'est."""
        d = self._items[name].definition
        for f in d.fields:
            if f.currency_from is None:
                continue
            if d.istable and f.currency_from.startswith(PARENT_PREFIX):
                continue  # jugé au(x) parent(s), ci-dessous
            if (problem := self._currency_problem(d, f.currency_from)) is not None:
                problems.append(f"{name}.{f.fieldname}: currency_from {f.currency_from!r} : {problem}")
        for table in d.fields:
            if table.fieldtype != "Table":
                continue
            child = self._items.get(str(table.options))
            if child is None:
                continue
            for f in child.definition.fields:
                if f.currency_from is not None and f.currency_from.startswith(PARENT_PREFIX):
                    problem = self._currency_problem(d, f.currency_from[len(PARENT_PREFIX):])
                    if problem is not None:
                        problems.append(f"{name}.{table.fieldname}.{f.fieldname}: currency_from {f.currency_from!r} : sur le parent {name!r}, {problem}")
    def _check_compute(self, name: str, problems: list[str]) -> None:
        """`compute:` doit nommer des champs qui existent, du même genre numérique, sans perdre de précision (compute.py).

        Vérifié au CHARGEMENT comme tout le reste : un calcul qui cite un champ disparu doit échouer là, et pas
        à la première facture. Ne dépend d'aucun autre DocType — les lignes d'une table sont enregistrées avant
        leur parent — mais vit ici avec les autres contrôles structurels, par cohérence.
        """
        compiled = self._items[name]
        for f in compiled.definition.fields:
            if f.compute is None:
                continue
            try:
                parsed = parse_compute(f.compute)
            except ValueError as e:  # la forme est déjà vérifiée par le schéma : ceci est une ceinture
                problems.append(f"{name}.{f.fieldname}: {e}")
                continue
            problems += [f"{name}.{p}" for p in compute_problems(f, parsed, compiled.definition, compiled.children_by_field.get)]
        # La BOUCLE est une propriété de l'ENSEMBLE des champs calculés, pas d'un champ : vérifiée une fois par
        # conteneur (le document, puis chaque DocType de lignes est lui-même vérifié quand son tour vient).
        problems += [f"{name}: {p}" for p in compute_order(compiled.definition.fields)[1]]
