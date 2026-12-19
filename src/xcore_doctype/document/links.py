"""Les contrôles d'intégrité : liens, fichiers, citations, mappings."""

from __future__ import annotations

from __future__ import annotations

import asyncio
import json
import re
import secrets
from collections import Counter
from contextlib import asynccontextmanager
from decimal import Decimal, localcontext
from dataclasses import dataclass, field, replace
from datetime import UTC, date, datetime, tzinfo
from functools import cached_property
from types import MappingProxyType
from typing import Any, AsyncIterator, Awaitable, Callable, Mapping, Protocol, Sequence, overload

from xcore_doctype.core import compute, fieldtypes, integrity

from xcore_doctype.features import aggregation, memory
from xcore_doctype.core.builder import NO_RULES, NO_WORKFLOW_RULES, CompiledDocType, FormRules, WorkflowRules, required_defaults, same_value
from xcore_doctype.core.expr import evaluate
from xcore_doctype.core.decimals import MAX_DIGITS, canonical
from xcore_doctype.security.context import RequestContext
from xcore_doctype.store.rls import bind_tenant
from xcore_doctype.store.tables import SystemTables
from xcore_doctype.core.errors import (
    AlreadyExists,
    DoctypeError,
    DocumentCited,
    FieldNotReadable,
    FieldNotWritable,
    DocumentInUse,
    DocumentLocked,
    DocumentValidationError,
    InvalidDefinition,
    InvalidDocStatus,
    NotFound,
    PermissionDenied,
    ValidationFailed,
    VersionConflict,
)
from xcore_doctype.document.hooks import ActionHooks, HookEvent, HookRegistry, HookSettings
from xcore_doctype.features.notifications.notification_rules import DocEvent
from xcore_doctype.features.files.files import ATTACHMENT_FIELD
from xcore_doctype.security.permissions import ACTIONS, EVERY_FIELD, Action, Facts, FieldAccess, Scope, field_access, require, scope_for, stored_kind, within_restrictions
from xcore_doctype.features.notifications.presence import Presence
from xcore_doctype.store.query import CANCELLED, DRAFT, STATUS_WORDS, SUBMITTED, SYSTEM_SORTABLE, Query, StoredDoc, UniqueViolation
from xcore_doctype.core.registry import DocTypeRegistry
from xcore_doctype.core.mapping import already_done, map_document, nothing_left
from xcore_doctype.core.schema import DECIMAL_TYPES, FILE_TYPES, LINK_FILTER_REF, MAX_MAPPING_SOURCES, TODAY, DocTypeDef, FieldDef, NamingField, NamingTemplate
from xcore_doctype.security.sealing import MASK, PREFIX as SEALED_PREFIX, Sealer
from xcore_doctype.features.sources import DocumentSource, DocumentSources
from xcore_doctype.features.overrides import (
    KIND_DASHBOARD,
    KIND_DASHBOARD_USER,
    KIND_FORM,
    KIND_WORKFLOW,
    KIND_WORKSPACE,
    KIND_WORKSPACE_USER,
    apply_dashboard_override,
    apply_form_override,
    apply_workflow_override,
    effective_workflow,
    workflow_grant_choices,
    changed_rules,
    form_base,
    form_rules,
    keep_hidden,
    validate_dashboard_override,
    validate_form_override,
    user_target,
    validate_workflow_override,
    validate_workspace_override,
    workflow_rules,
    workspace_from_override,
)
from xcore_doctype.features.workspaces import (
    WorkspaceDef,
    module_label,
    parse_workspace,
    with_contributions,
    ChartBlock,
    ExtensionBlock,
    HeaderBlock,
    LinksCardBlock,
    NumberCardBlock,
    ParagraphBlock,
    QuickListBlock,
    ShortcutBlock,
    SpacerBlock,
)
from xcore_doctype.features.translations import Translations
from xcore_doctype.features.workflows.flows import NoFlows
from xcore_doctype.features.notifications.realtime import NoRealtime
from xcore_doctype.core.versions import diff, snapshot

from .common import *  # noqa: F401,F403
from .common import _link_slots  # noqa: F401


class _Links:

    async def _check_link_filters(
        self, ctx: RequestContext, q: Query, compiled: CompiledDocType, clean: Mapping[str, Any], old: Mapping[str, Any] | None
    ) -> None:
        """`link_filters` (D29) : un lien MODIFIÉ doit viser un document qui satisfait les filtres déclarés sur le champ.

        Le Desk ne propose déjà que ceux-là, mais un client d'API ne passe pas par le Desk : la contrainte est donc vérifiée ici,
        comme `target_status`. La valeur d'un filtre `$champ` est lue dans le MÊME conteneur (le document, ou la ligne pour un champ
        de table) — sans valeur, rien n'est exigé, puisque rien n'a été restreint. La cible se lit avec le périmètre de l'appelant :
        un document qu'il ne peut pas lire a déjà échoué au contrôle des liens.

        Le même interprète que les listes : les filtres passent par `coerce_filter` (typage) puis par `memory.select` (la version
        Python des filtres SQL, tenue en parité par `test_virtual_doctypes.py`). Une seule lecture par lien modifié qui en porte.
        """
        d = compiled.definition
        rows_with = {
            f.fieldname: compiled.children[str(f.options)] for f in d.fields
            if f.fieldtype == "Table" and any(cf.link_filters for cf in compiled.children[str(f.options)].fields)
        }
        if not rows_with and not any(f.link_filters for f in d.fields):
            return
        errors: list[dict[str, str]] = []

        async def check(container: Mapping[str, Any], before: Mapping[str, Any] | None, fields: Sequence[FieldDef], prefix: str) -> None:
            for f in fields:
                value = container.get(f.fieldname)
                if not f.link_filters or not isinstance(value, str) or (before is not None and before.get(f.fieldname) == value):
                    continue  # pas de filtre, pas de valeur, ou lien inchangé : rien à revérifier
                target = self._registry.get(str(f.options))
                wanted: dict[str, Any] = {}
                for key, raw in f.link_filters.items():
                    if isinstance(raw, str) and raw.startswith(LINK_FILTER_REF):
                        mine = container.get(raw[len(LINK_FILTER_REF):])
                        if mine is None:
                            continue  # le champ qui filtre est vide : il ne restreint rien
                        wanted[key] = mine
                    else:
                        wanted[key] = raw
                if not wanted:
                    continue
                scope = scope_for(target.definition, ctx, "read")
                found = await self._peek(ctx, target, q, value, scope) if scope.granted else None
                if found is None or not memory.select(target.definition, [found], {k: target.coerce_filter(k, v) for k, v in wanted.items()}):
                    label = target.definition.label or target.definition.name
                    errors.append({"field": f"{prefix}{f.fieldname}", "msg": f"{label} {value!r} ne convient pas ici", "type": "link_filtered"})

        await check(clean, old, d.fields, "")
        for fieldname, child in rows_with.items():
            previous = (old or {}).get(fieldname) or []
            for i, row in enumerate(clean.get(fieldname) or []):
                await check(row, previous[i] if i < len(previous) else None, child.fields, f"{fieldname}.{i}.")
        if errors:
            raise ValidationFailed("un lien ne satisfait pas les filtres de son champ", details=errors)

    async def _check_mapping_rows(
        self, ctx: RequestContext, q: Query, compiled: CompiledDocType, clean: Mapping[str, Any], old: Mapping[str, Any] | None
    ) -> None:
        """La provenance qu'une ligne revendique (`reference`, `document`) doit être VRAIE (process/mapper.md §4).

        C'est ce qui rend le reste à faire digne de confiance. Sans ce contrôle, n'importe quel client pourrait inventer
        une référence et faire baisser la quantité restante d'une source — `read_only` ne protège rien dans une table
        (il n'est appliqué qu'aux champs de haut niveau, et seulement contre la valeur stockée).

        Jugé comme un Link : seules les provenances CHANGÉES sont contrôlées, une source devenue illisible n'empêche donc
        pas de corriger autre chose dans le document. « Introuvable » couvre « illisible » : on ne révèle pas l'existence
        d'un document hors périmètre.

        Ce qui N'EST PAS vérifié, volontairement : que la somme servie ne dépasse pas la quantité commandée. Sur-livrer
        est une décision métier (ERPNext en fait un réglage de tolérance), pas une faute d'intégrité ; un hook la refusera
        si l'entreprise le veut.
        """
        for m in compiled.definition.created_from or []:
            source = self._registry.get(m.source) if self._registry.has(m.source) else None
            if source is None:
                continue
            seen: dict[str, Any] = {}
            for table, lines in m.lines.items():
                if lines.reference is None and lines.document is None:
                    continue
                rows = clean.get(table)
                if not isinstance(rows, list):
                    continue
                before = {self._provenance(r, lines) for r in ((old or {}).get(table) or []) if isinstance(r, Mapping)}
                for index, row in enumerate(rows):
                    if not isinstance(row, Mapping):
                        continue
                    claim = self._provenance(row, lines)
                    if claim == (None, None) or claim in before:
                        continue  # aucune provenance revendiquée, ou déjà là : rien à juger
                    await self._check_one_provenance(ctx, q, m, lines, source, table, index, claim, seen)

    @staticmethod
    def _provenance(row: Mapping[str, Any], lines: Any) -> tuple[Any, Any]:
        ref = row.get(lines.reference) if lines.reference else None
        doc = row.get(lines.document) if lines.document else None
        return (ref or None, doc or None)

    async def _check_one_provenance(
        self, ctx: RequestContext, q: Query, m: Any, lines: Any, source: CompiledDocType,
        table: str, index: int, claim: tuple[Any, Any], seen: dict[str, Any],
    ) -> None:
        ref, doc_name = claim
        at = f"{table}.{index}.{lines.reference or lines.document}"

        def refuse(msg: str) -> None:
            raise ValidationFailed(details=[{"field": at, "msg": msg, "type": "mapping_reference"}])

        # Une provenance est un COUPLE : une moitié seule ne désigne rien.
        if lines.reference and lines.document and (ref is None or doc_name is None):
            refuse(f"provenance incomplète : {lines.reference!r} et {lines.document!r} vont ensemble")
        if doc_name is not None:
            if doc_name not in seen:
                seen[doc_name] = await q.get(source.definition.name, str(doc_name), scope=self._scope(ctx, source, "read", single=True))
            stored = seen[doc_name]
            if stored is None:
                refuse(f"{source.definition.name} {doc_name!r} introuvable")
            if not self._status_allows(m, stored.docstatus):
                refuse(f"{source.definition.name} {doc_name!r} est {STATUS_WORDS[stored.docstatus]} : la provenance exige un document "
                       f"{'soumis' if m.source_status == 'submitted' else 'brouillon'}")
        if ref is None:
            return
        if not isinstance(ref, str) or not ref.isdigit():
            refuse(f"{ref!r} n'est pas un indice de ligne")
        if doc_name is not None:
            rows = (seen[doc_name].data or {}).get(lines.from_)
            if not isinstance(rows, list) or int(ref) >= len(rows):
                refuse(f"la ligne {ref} n'existe pas dans {source.definition.name} {doc_name!r}")

    async def _check_links(
        self, ctx: RequestContext, q: Query, compiled: CompiledDocType, clean: Mapping[str, Any], old: Mapping[str, Any] | None,
        *, copied: Mapping[str, Any] | None = None, constrained_only: bool = False,
    ) -> None:
        """Chaque champ Link modifié doit viser un document qui existe ET que l'utilisateur peut lire (D6, doc §7.2).

        Cela vaut aussi pour les Link des LIGNES d'un champ Table (`items.0.item`). Une valeur inchangée n'est pas
        recontrôlée : le lien est déjà là, et un document que l'utilisateur ne peut plus lire ne doit pas l'empêcher de
        corriger autre chose. « Introuvable » couvre aussi « illisible » : on ne révèle pas l'existence d'un document hors
        périmètre. Les lignes cibles sont verrouillées (`lock`) jusqu'au commit : voir `_check_not_referenced`.
        Quand un champ porte `target_status` (D23), l'état de la cible est lu dans la même requête et un état refusé
        échoue avec le type `link_status` (distinct de `link_not_found` : la cible existe, c'est son état qui gêne).

        `copied` (un amendement) : les valeurs RECOPIÉES du document annulé se jugent sur l'existence et la lisibilité, pas sur l'état
        de leur cible (elle a pu être annulée depuis : la soumission de l'amendement le dira). `constrained_only` (une soumission) : seuls
        les liens qui portent `target_status` se jugent, TOUS, comme une écriture neuve (`old` est alors `None`).

        L'état est jugé au moment de l'écriture, rien de plus : une annulation concurrente de la cible n'attend pas (`FOR KEY SHARE` ne
        retient pas un UPDATE de `docstatus` sur PostgreSQL) et l'histoire vaut alors « lien, puis annulation », qu'une annulation
        n'interdit pas (un document annulé reste cité par ceux qui le citaient).
        """
        # DocType cible -> valeur -> où elle est portée (chemin du champ : `country` ou `items.0.item`) et l'état exigé de la cible
        wanted: dict[str, dict[str, list[tuple[str, frozenset[int] | None]]]] = {}
        errors: list[dict[str, str]] = []

        def want(target: Any, value: Any, path: str, allowed: frozenset[int] | None = None) -> None:
            wanted.setdefault(str(target), {}).setdefault(value, []).append((path, allowed))

        def want_dynamic(kind: Any, value: Any, path: str, allowed: frozenset[int] | None = None) -> None:
            """Un DynamicLink vise le DocType que dit son champ de type : il doit exister et être un DocType qu'on peut citer."""
            try:
                known = isinstance(kind, str) and not self._registry.get(kind).definition.istable
            except NotFound:
                known = False
            if known:
                want(kind, value, path, allowed)
            else:
                errors.append({"field": path, "msg": "Choisissez d'abord le type de document visé", "type": "link_not_found"})

        # Une valeur déjà là n'est pas rejugée, même déplacée (une ligne réordonnée garde son lien) : on compte les occurrences par champ, et
        # chaque occurrence ancienne n'en excuse qu'UNE nouvelle (une seconde ligne qui cite la même cible est un lien nouveau). Un
        # DynamicLink se compare avec son type : le même nom visant un autre DocType est un autre lien.
        before = Counter(slot for slot, *_ in _link_slots(compiled, old)) if old is not None else Counter()
        recopied = Counter(slot for slot, *_ in _link_slots(compiled, copied)) if copied is not None else Counter()
        for slot, field, value, kind, path in _link_slots(compiled, clean):
            if before[slot]:
                before[slot] -= 1
                continue
            allowed = field.allowed_docstatus
            if recopied[slot]:
                recopied[slot] -= 1
                allowed = None  # recopiée telle quelle : son existence et sa lisibilité, pas son état
            if constrained_only and allowed is None:
                continue
            if field.fieldtype == "Link":
                want(field.options, value, path, allowed)
            else:
                want_dynamic(kind, value, path, allowed)
        for target, values in wanted.items():
            target_compiled = self._registry.get(target)
            target_def = target_compiled.definition
            scope = scope_for(target_def, ctx, "read")
            if not scope.granted:
                found, statuses = set(), {}
            elif self._source(target_compiled) is not None:
                # Un DocType virtuel n'a pas d'état que le moteur pourrait juger : l'existence suffit (la source porte sa
                # vérité). Ses documents sont des brouillons pour l'état : `not_cancelled` les accepte, `submitted` non.
                found = await self._existing(ctx, target_compiled, q, list(values), scope)
                statuses = {name: DRAFT for name in found}
            elif any(allowed is not None for paths in values.values() for _, allowed in paths):
                statuses = await q.existing_docstatus(target, list(values), scope=scope, lock=True)
                found = set(statuses)
            else:
                found, statuses = await self._existing(ctx, target_compiled, q, list(values), scope), {}
            for value, paths in values.items():
                if value not in found:
                    errors.extend(
                        {"field": path, "msg": f"{target_def.label or target} introuvable : {value!r}", "type": "link_not_found"}
                        for path, _ in paths
                    )
                    continue
                state = statuses.get(value)
                errors.extend(
                    {"field": path, "msg": f"{target_def.label or target} {value!r} est {STATUS_WORDS[state]} : ce lien n'accepte pas cet état", "type": "link_status"}
                    for path, allowed in paths
                    if allowed is not None and state not in allowed
                )
        if errors:
            raise ValidationFailed(details=errors)

    async def _check_files(
        self, q: Query, compiled: CompiledDocType, clean: Mapping[str, Any], old: Mapping[str, Any] | None
    ) -> None:
        """Chaque champ Image ou Attach MODIFIÉ doit citer un fichier téléversé, dans ce tenant, POUR ce champ de ce type (jamais le fichier
        d'un autre champ, d'un autre type ou d'un autre tenant : « introuvable » dans tous les cas)."""
        wanted = {
            f.fieldname: clean[f.fieldname]
            for f in compiled.definition.fields
            if f.fieldtype in FILE_TYPES and clean.get(f.fieldname) is not None and not (old is not None and old.get(f.fieldname) == clean[f.fieldname])
        }
        if not wanted:
            return
        found = await q.get_files(set(wanted.values()))
        errors = []
        for fieldname, file_id in wanted.items():
            row = found.get(file_id)
            if row is None or row["doctype"] != compiled.definition.name or row["fieldname"] != fieldname:
                errors.append({"field": fieldname, "msg": "Fichier introuvable : téléversez-le d'abord", "type": "file_not_found"})
        if errors:
            raise ValidationFailed(details=errors)

    async def _release_files(self, ctx: RequestContext, compiled: CompiledDocType, before: Mapping[str, Any], after: Mapping[str, Any] | None) -> None:
        """Après une modification ou une suppression : les fichiers que le document ne cite plus. Au mieux (voir `FileService.release`)."""
        if self.files is None:
            return
        gone: dict[str, tuple[str, str]] = {}
        for f in compiled.definition.fields:
            if f.fieldtype in FILE_TYPES and before.get(f.fieldname) and before.get(f.fieldname) != (after or {}).get(f.fieldname):
                gone[before[f.fieldname]] = (compiled.definition.name, f.fieldname)
        if not gone:
            return
        try:
            await self.files.release(ctx, gone)
        except Exception as e:  # noqa: BLE001 - un fichier orphelin vaut mieux qu'une suppression de document qui échoue après coup
            self._log.error("file release failed", doctype=compiled.definition.name, error=repr(e))

    async def _check_not_referenced(self, q: Query, doctype: str, name: str, data: Mapping[str, Any]) -> None:
        """Refuse de supprimer un document que d'autres documents du tenant citent encore (champs Link).

        Pas de clé étrangère dans la table générique : c'est ici que l'intégrité se tient. La ligne est d'abord verrouillée
        (`FOR UPDATE`) : une écriture concurrente qui créerait une référence a pris son `FOR KEY SHARE` avant (elle attend la
        fin de cette suppression, ou on attend la sienne puis on voit sa référence). Sur SQLite, qui n'a pas de verrou de
        ligne, une fenêtre très étroite subsiste entre ce contrôle et la suppression.
        La réponse nomme les types et champs, jamais les documents : l'appelant n'a peut-être pas le droit de les lire.
        """
        used = await self._citations(q, doctype, name)
        if not used:
            return
        target = self._registry.get(doctype).definition
        raise DocumentInUse(
            f"Suppression impossible : {target.label or doctype} {self._shown(target, name, data)} est utilisé par {', '.join(self._citation_labels(used))}",
            details=[{"doctype": d, "field": f, **({"table": t} if t else {})} for d, f, t in used],
        )

    async def _check_not_cited(self, q: Query, compiled: CompiledDocType, name: str, data: Mapping[str, Any]) -> None:
        """Refuse d'ANNULER un document qu'un document SOUMIS du tenant cite encore : une facture payée ne s'annule pas tant que son
        paiement tient (on annule d'abord le paiement). Les brouillons et les annulés ne comptent pas ; les types de `cancel_ignores`
        non plus — les propres écritures du document (grand livre, stock), qui le citent et que ses hooks `on_cancel` extournent ; ni
        les liens `blocks_cancel: false`, de simples références (« remplacé par ») qui restent valides vers une cible annulée.

        Appelé APRÈS l'écriture de l'état et AVANT les hooks. La pièce a été verrouillée comme pour une suppression (`FOR UPDATE`) AVANT
        cette écriture (voir `_transition`) : sous PostgreSQL l'UPDATE de l'état ne gêne pas le `FOR KEY SHARE` qu'une soumission concurrente
        pose sur ce qu'elle cite, ce verrou-ci si — l'une des deux attend l'autre et voit son résultat (la citante refusée par son
        `target_status`, ou celle-ci par la citante). `test_cancel_cited.py` le prouve par une course.
        Les références se cherchent sans le périmètre de l'appelant (comme pour la suppression) ; la réponse nomme les types, jamais
        les documents.
        """
        d = compiled.definition
        used = await self._citations(q, d.name, name, docstatus=SUBMITTED, ignore=frozenset(d.cancel_ignores), cancelling=True)
        if not used:
            return
        raise DocumentCited(
            f"Annulation impossible : {d.label or d.name} {self._shown(d, name, data)} est cité par des documents soumis "
            f"({', '.join(self._citation_labels(used))}) — annulez-les d'abord",
            details=[{"doctype": dt, "field": f, **({"table": t} if t else {})} for dt, f, t in used],
        )

    async def _citations(
        self, q: Query, doctype: str, name: str, *, docstatus: int | None = None, ignore: frozenset[str] = frozenset(), cancelling: bool = False,
    ) -> list[tuple[str, str, str | None]]:
        """Les références `(DocType, champ, table)` qui pointent encore vers ce document, après l'avoir verrouillé (`FOR UPDATE`).

        `cancelling` : seules comptent les références qui bloquent une annulation (pas les liens `blocks_cancel: false`)."""
        referrers = [r for r in self._registry.referrers(doctype) if r.doctype not in ignore and (r.blocks_cancel or not cancelling)]
        if not referrers:
            return []
        await q.lock_for_delete(doctype, name)
        return [(dt, f, t) for dt, f, t, *_ in await q.references_to(doctype, name, [r.key() for r in referrers], docstatus=docstatus)]

    @staticmethod
    def _shown(target: DocTypeDef, name: str, data: Mapping[str, Any]) -> str:
        # L'utilisateur reconnaît « Vis à bois », pas « 2a120aa438f9 » : le titre quand le DocType en a un, sinon le nom.
        title = data.get(target.title_field) if target.title_field else None
        return f"« {title} »" if isinstance(title, str) and title else repr(name)

    def _citation_labels(self, used: Sequence[tuple[str, str, str | None]]) -> list[str]:
        labels = []
        for ref_doctype, fieldname, table in used:
            d = self._registry.get(ref_doctype).definition
            if table is None:
                labels.append(f"{d.label or d.name} ({d.field_map[fieldname].label or fieldname})")
            else:  # un Link dans les lignes : « Facture (Lignes › Article) »
                child = self._registry.get(ref_doctype).children[str(d.field_map[table].options)]
                labels.append(f"{d.label or d.name} ({d.field_map[table].label or table} › {child.field_map[fieldname].label or fieldname})")
        return labels

    async def _check_tree(
        self, ctx: RequestContext, q: Query, compiled: CompiledDocType, clean: Mapping[str, Any], name: str | None,
        old: Mapping[str, Any] | None,
    ) -> None:
        """Un `views.tree` : un parent qui créerait une boucle, ou un arbre plus profond que `MAX_TREE_DEPTH`, est refusé.

        Seul un CHANGEMENT de parent se juge (comme les liens) : la valeur déjà en place n'est pas recontrôlée. La marche suit les
        ancêtres du NOUVEAU parent ; un ancêtre illisible ou absent termine la marche — la forêt le rend racine à la lecture, on ne
        refuse pas sur ce qu'on ne peut pas voir. `name` est `None` à la création (série non encore tirée) : un document qui n'existe
        pas ne peut pas être son propre ancêtre, et un parent déjà profond est jugé pareil."""
        views = compiled.definition.views
        if views is None or views.tree is None:
            return
        parent_field = views.tree.parent
        new_parent = clean.get(parent_field)
        if not isinstance(new_parent, str) or not new_parent:
            return
        if old is not None and old.get(parent_field) == new_parent:
            return
        limit = _tree_depth_limit()
        scope = scope_for(compiled.definition, ctx, "read")
        cursor: str | None = new_parent
        depth = 0
        while cursor is not None:
            if cursor == name:
                raise ValidationFailed(details=[{"field": parent_field, "msg": "Ce parent créerait une boucle dans l'arborescence", "type": "tree_cycle"}])
            depth += 1
            if depth > limit:
                raise ValidationFailed(details=[{"field": parent_field, "msg": f"Arbre trop profond : plus de {limit} niveaux", "type": "tree_too_deep"}])
            node = await q.get(compiled.definition.name, cursor, scope=scope)
            if node is None:
                return
            cursor = node.data.get(parent_field)
            if not isinstance(cursor, str) or not cursor:
                return


def _tree_depth_limit() -> int:
    """La borne, lue sur le paquet `document` à l'appel : les tests la remplacent (`monkeypatch`) sur l'ancien chemin plat."""
    import xcore_doctype.document as _package

    return int(getattr(_package, "MAX_TREE_DEPTH", MAX_TREE_DEPTH))
