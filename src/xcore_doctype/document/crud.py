"""La création, la modification en lot et le renommage des documents."""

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
from .common import _relabel  # noqa: F401
from .tx import _TxWrites  # noqa: F401


class _Crud:

    # ── Écriture ──────────────────────────────────────────────
    async def create(self, ctx: RequestContext, doctype: str, data: Any, *, name: Any = None) -> dict[str, Any]:
        """`name` : le nom choisi, seulement pour un DocType `naming: prompt` (et alors obligatoire) ; tout autre nommage le refuse (il vient du système)."""
        self._enter(ctx, "doc.create", doctype)
        compiled = self._doctype(doctype)
        if compiled.definition.single:
            raise ValidationFailed(f"{doctype} est un document unique : on l'enregistre, on ne le crée pas", code="single_document")
        scope = self._scope(ctx, compiled, "create")
        self._check_sealed_lookalikes(compiled, data, None)
        if (source := self._source(compiled)) is not None:
            if name is not None:
                raise ValidationFailed(f"{doctype} est un DocType virtuel : sa source nomme les documents", code="name_not_allowed")
            return await self._create_virtual(ctx, compiled, scope, data, source)
        self._require_hooks(compiled)
        return await self._create(ctx, compiled, scope, data, requested=name)

    @staticmethod
    def _requested_name(compiled: CompiledDocType, requested: Any) -> str | None:
        """Le nom que le client impose : obligatoire pour `naming: prompt`, refusé pour tout autre nommage."""
        if compiled.definition.naming == "prompt":
            if requested is None:
                raise ValidationFailed(details=[{"field": "name", "msg": "Donnez un nom au document", "type": "missing"}])
            return valid_name(requested)
        if requested is not None:
            raise ValidationFailed(f"{compiled.definition.name} nomme ses documents lui-même : `name` n'est pas permis", code="name_not_allowed")
        return None

    async def _create(
        self, ctx: RequestContext, compiled: CompiledDocType, scope: Scope, data: Any,
        *, name: str | None = None, amended_from: str | None = None, requested: Any = None, copied: Mapping[str, Any] | None = None,
        restoring: Mapping[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Création d'un brouillon. `name` : un nom imposé (un amendement), qui remplace la numérotation du DocType. `requested` : le nom que le client demande (`naming: prompt`).
        `copied` : les valeurs recopiées d'un document annulé (un amendement), dont les liens ne se jugent pas sur l'état de leur cible (`_check_links`)."""
        doctype = compiled.definition.name
        compiled, rules = await self._tenant_view(ctx, compiled)  # les champs ajoutés par l'organisation font partie du type ici
        naming = compiled.definition.naming
        if name is None:
            name = self._requested_name(compiled, requested)
        facts = await self._facts(ctx, scope, None)
        finalize = self._finalizer(compiled, scope, ctx.owner_id, facts)
        # Droits par champ : la SAISIE d'un client. Un amendement et une restauration recopient ce qui était enregistré (le serveur
        # copie, personne ne saisit) : les champs réservés y reviennent tels quels, sans que l'appelant les ait vus.
        access = EVERY_FIELD if amended_from is not None or restoring is not None else self._access(ctx, compiled)
        data = self._guard_fields(access, compiled, data, None)
        chosen = name is not None and amended_from is None  # un nom que le CLIENT choisit (`naming: prompt`) ; un nom tiré d'un champ l'est aussi
        if restoring is not None:
            # Une restauration recopie ce qui était enregistré : ses liens ne se rejugent pas sur l'état de leur cible (comme un
            # amendement), et ce que l'organisation exige depuis ne la bloque pas (la prochaine modification l'exigera).
            copied = restoring["data"]
            rules = replace(rules, mandatory=frozenset())
        if amended_from is not None:
            # Un amendement est la copie qu'on va CORRIGER : ce que l'organisation exige depuis s'y saisira (la mise à jour et la soumission
            # l'exigent). L'exiger ici rendrait l'amendement impossible, la copie se faisant sans saisie. Ses défauts, eux, s'appliquent.
            rules = replace(rules, mandatory=frozenset())
        clean = finalize(self._with_today(compiled, self._with_defaults(compiled, data, rules)), rules=rules)
        if access.read_only:
            self._check_field_writes(access, compiled, clean, self._server_defaults(access, compiled, data, rules), sent=data)
        series = None if name else compiled.definition.series
        by_field = naming if isinstance(naming, NamingField) and not name else None
        by_template = naming if isinstance(naming, NamingTemplate) and not name else None
        # `hash` : le nom existe d'emblée. `owner` : l'identifiant de celui qui crée (un document par utilisateur ; le second est refusé, 409).
        # Série : il n'existe qu'à l'insertion (voir plus bas), les hooks reçoivent `None` ; un nom tiré d'un champ n'existe qu'une fois les hooks passés (ils peuvent le changer).
        name = name or (ctx.owner_id if naming == "owner" else None if (series or by_field or by_template) else secrets.token_hex(6))
        clean = await self._action_phase(ctx, compiled, name, clean, None, finalize)
        async with self._query(ctx) as q:
            clean = await self._fetched(ctx, q, compiled, clean, None, finalize)
            clean = await self._trusted_phase(ctx, compiled, q, name, clean, None, finalize)
            clean = await self._fetched(ctx, q, compiled, clean, None, finalize)  # un hook a pu changer un lien
            if by_field is not None:
                name = valid_name(str(clean[by_field.field]), by_field.field)
                chosen = True
            if by_template is not None:
                name = await self._templated_name(q, compiled, by_template, clean, ctx)
                chosen = True  # composé de valeurs que le client envoie : il se juge comme un nom choisi
            # Une permission utilisateur sur CE type vaut aussi pour le nom qu'on choisit : ni créer hors de ce qu'on voit, ni sonder par le
            # 409 d'un nom déjà pris quels documents cachés existent. Avant l'insertion, donc avant toute réponse « existe déjà ». Un nom
            # engendré (aléatoire, série, propriétaire) ne se choisit pas : il ne sonde rien.
            if chosen and scope.restrict and not within_restrictions(scope.restrict, facts.restrictions, clean, name):
                raise PermissionDenied()
            clean = self._seal(compiled, clean, None)
            if restoring is not None:
                clean.update(restoring["secrets"])  # les secrets reviennent CHIFFRÉS tels qu'ils étaient : jamais re-scellés ni lus
            await self._check_links(ctx, q, compiled, clean, None, copied=copied)
            await self._check_tree(ctx, q, compiled, clean, name, None)
            await self._check_mapping_rows(ctx, q, compiled, clean, None)
            # D29 : à la création comme à la modification ; un amendement recopie ses liens, qui ne se rejugent pas (comme leur état).
            await self._check_link_filters(ctx, q, compiled, clean, copied)
            await self._check_files(q, compiled, clean, None)
            if series:
                # En DERNIER dans la transaction : le verrou du compteur n'est tenu que le temps du reste de l'écriture, et
                # une erreur plus haut ne consomme aucun numéro. Le compteur et le document se valident ensemble : pas de trou.
                now = self._clock().astimezone(self._timezone)
                name = series.render(now, await q.next_number(doctype, series.key(now)))
            try:
                # Un document naît dans le PREMIER état de son workflow : sans état initial, aucune transition ne partirait.
                wf = compiled.definition.workflow
                state = wf.initial if wf else None
                if restoring is not None and wf and restoring["workflow_state"] in {st.name for st in wf.states}:
                    state = restoring["workflow_state"]  # un brouillon « À approuver » le redevient ; un état disparu du YAML : le premier
                doc = await q.insert(
                    doctype, name, clean, amended_from=amended_from, workflow_state=state,
                    owner=restoring["owner"] if restoring is not None else None,
                )
            except AlreadyExists:
                if restoring is not None:
                    raise AlreadyExists(f"{doctype} {name!r} : ce nom est repris par un autre document, renommez-le avant de restaurer") from None
                if amended_from is None:
                    raise
                raise DoctypeError("already_amended", f"{doctype} {amended_from!r} a déjà été amendé", status=409) from None
            if restoring is not None and not await q.trash_remove(doctype, restoring["id"]):
                raise VersionConflict(f"{doctype} {name!r} a déjà été restauré ou purgé")
            await self._sync_unique(q, compiled, doc)
            await self._record(q, ctx, compiled, doc, "restore" if restoring is not None else "create", None, doc.data)
        await self._after_save(ctx, compiled, doc, None)
        return self._present(doc, ctx)

    async def _templated_name(
        self, q: Query, compiled: CompiledDocType, naming: NamingTemplate, clean: Mapping[str, Any], ctx: RequestContext | None,
    ) -> str:
        """Le nom d'un DocType `naming: {template}` : ses jetons remplacés par les valeurs du document, ou du document qu'un Link désigne.

        Un jeton vide refuse la création en nommant le champ (`naming_incomplete`) : un nom « 411 -  » ne nommerait rien. La cible
        d'un saut se lit avec le périmètre de LECTURE de l'appelant (`ctx`), comme `fetch_from` : une cible qu'il ne lit pas est
        « introuvable », exactement comme le contrôle des liens le dira. `ctx` absent : un hook (`tx.create`), périmètre système.
        """
        fields = compiled.definition.field_map
        targets: dict[str, StoredDoc | None] = {}

        def missing(field: str, msg: str) -> ValidationFailed:
            return ValidationFailed(details=[{"field": field, "msg": msg, "type": "naming_incomplete"}])

        parts: dict[tuple[str, str | None], str] = {}
        for first, rest in naming.tokens:
            value = clean.get(first)
            if value is None or value == "":
                raise missing(first, "Ce champ compose le nom du document : il est obligatoire")
            if rest is None:
                parts[(first, None)] = str(value)
                continue
            target_type = str(fields[first].options)
            if first not in targets:
                tscope = Scope.everything("read") if ctx is None else scope_for(self._registry.get(target_type).definition, ctx, "read")
                targets[first] = await q.get(target_type, str(value), scope=tscope) if tscope.granted else None
            target = targets[first]
            if target is None:
                raise ValidationFailed(details=[{"field": first, "msg": f"{self._registry.get(target_type).definition.label or target_type} introuvable : {value!r}", "type": "link_not_found"}])
            cited = target.data.get(rest)
            if cited is None or cited == "":
                label = self._registry.get(target_type).definition.field_map[rest].label or rest
                raise missing(first, f"Le nom du document reprend « {label} » de ce {self._registry.get(target_type).definition.label or target_type}, qui est vide")
            parts[(first, rest)] = str(cited)
        return valid_name(naming.render(lambda first, rest: parts[(first, rest)]), next(iter(naming.tokens))[0])

    async def update(
        self, ctx: RequestContext, doctype: str, name: str, data: Any, version: Any
    ) -> dict[str, Any]:
        self._enter(ctx, "doc.update", doctype, name)
        compiled = self._doctype(doctype)
        if compiled.definition.single:
            if name != doctype:
                raise NotFound("document_not_found", f"{doctype} {name!r} introuvable")
            if version == 0 and not isinstance(version, bool):
                # Le premier enregistrement d'un document unique : il n'existe pas encore, on le crée sous le nom de son type.
                self._require_hooks(compiled)
                scope = self._scope(ctx, compiled, "create")
                self._check_sealed_lookalikes(compiled, data, None)
                try:
                    return await self._create(ctx, compiled, scope, data, name=doctype)
                except AlreadyExists:
                    raise VersionConflict(f"{doctype} a été enregistré entre-temps (rechargez-le)") from None
        if not isinstance(version, int) or isinstance(version, bool) or version < 1:
            raise ValidationFailed("`version` (entier >= 1) est obligatoire pour une mise à jour", code="version_required")
        current, write = await self._load_for_change(ctx, compiled, name, "write")
        # Un document soumis ne laisse modifier que ses champs `allow_on_submit` ; annulé, il est figé tout à fait.
        after_submit = current.docstatus == SUBMITTED and bool(compiled.definition.editable_after_submit)
        if current.docstatus != DRAFT and not after_submit:
            raise DocumentLocked(f"{doctype} {name!r} est {STATUS_WORDS[current.docstatus]} : il n'est plus modifiable")
        if current.version != version:
            raise VersionConflict(f"{doctype} {name!r} a été modifié (version attendue {version})")
        self._check_sealed_lookalikes(compiled, data, current.data)
        if (source := self._source(compiled)) is not None:
            return await self._update_virtual(ctx, compiled, write, current, data, version, source)
        self._require_hooks(compiled)
        compiled, rules = await self._tenant_view(ctx, compiled)
        finalize = self._finalizer(compiled, write, current.owner, await self._facts(ctx, write, name), name)
        if after_submit:
            # Soumis, seuls ses champs `allow_on_submit` se changent encore : l'obligation de l'habillage ne vaut que pour eux. Un champ figé
            # qu'on a rendu obligatoire après la soumission ne se remplira plus, le document resterait sinon immodifiable.
            rules = replace(rules, mandatory=rules.mandatory & frozenset(compiled.definition.editable_after_submit))
        access = self._access(ctx, compiled)
        clean = finalize(self._guard_fields(access, compiled, data, current.data), old=current.data, rules=rules)
        self._check_field_writes(access, compiled, clean, current.data)
        if after_submit:
            self._check_frozen(compiled, clean, current.data)
        clean = await self._action_phase(ctx, compiled, name, clean, current.data, finalize)
        async with self._query(ctx) as q:
            if not after_submit:  # un document soumis ne relit plus ses liens : ce qu'il a copié reste ce qu'il était à la soumission
                clean = await self._fetched(ctx, q, compiled, clean, current.data, finalize)
            clean = await self._trusted_phase(ctx, compiled, q, name, clean, current.data, finalize)
            if after_submit:
                self._check_frozen(compiled, clean, current.data)  # un hook ne dégèle rien non plus
            else:
                clean = await self._fetched(ctx, q, compiled, clean, current.data, finalize)
            clean = self._seal(compiled, clean, current.data)
            await self._check_links(ctx, q, compiled, clean, current.data)
            await self._check_tree(ctx, q, compiled, clean, name, current.data)
            await self._check_mapping_rows(ctx, q, compiled, clean, current.data)
            await self._check_link_filters(ctx, q, compiled, clean, current.data)
            await self._check_files(q, compiled, clean, current.data)
            # Le périmètre et la version sont dans le WHERE : une modification concurrente échoue en 409.
            doc = await q.update(doctype, name, clean, version, scope=write, docstatus=current.docstatus)
            await self._sync_unique(q, compiled, doc)
            await self._record(q, ctx, compiled, doc, "update", current.data, doc.data)
            written = await self._tx_hooks(ctx, compiled, q, doc, "on_update_after_submit", old=current.data) if after_submit else _TxWrites()
        await self._after_save(ctx, compiled, doc, current.data)
        await self._settle(ctx, written)
        await self._release_files(ctx, compiled, current.data, doc.data)  # un fichier remplacé ou retiré n'a plus de raison d'exister
        return self._present(doc, ctx)

    async def delete(self, ctx: RequestContext, doctype: str, name: str) -> None:
        self._enter(ctx, "doc.delete", doctype, name)
        compiled = self._doctype(doctype)
        if compiled.definition.single:
            raise ValidationFailed(f"{doctype} est un document unique : il ne se supprime pas", code="single_document")
        current, scope = await self._load_for_change(ctx, compiled, name, "delete")
        if current.docstatus != DRAFT:
            raise DocumentLocked(f"Suppression impossible : {doctype} {name!r} est {STATUS_WORDS[current.docstatus]} (seul un brouillon se supprime)")
        if (source := self._source(compiled)) is not None:
            async with self._query(ctx) as q:
                await self._check_not_referenced(q, doctype, name, current.data)
            await self._call_source(compiled, source.remove(ctx, compiled.definition, name))
            async with self._query(ctx) as q:
                attached = await q.remove_collaboration(doctype, name)  # commentaires, assignations et pièces jointes ne lui survivent pas
            if attached and self.files is not None:
                try:
                    await self.files.release(ctx, {fid: (doctype, ATTACHMENT_FIELD) for fid in attached})
                except Exception as e:  # noqa: BLE001 - un fichier orphelin vaut mieux qu'une suppression qui échoue après coup
                    self._log.error("attachment release failed", doctype=doctype, error=repr(e))
            return
        async with self._query(ctx) as q:
            await self._check_not_referenced(q, doctype, name, current.data)
            written = await self._tx_hooks(ctx, compiled, q, current, "on_trash")  # peut refuser la suppression, ou écrire ce qui doit suivre
            removed = await q.delete(doctype, name, scope=scope)
            if not removed:
                # Le document existait et était supprimable à la lecture : il a changé entre-temps.
                raise VersionConflict(f"{doctype} {name!r} a été modifié pendant la suppression")
            await self._record(q, ctx, compiled, current, "delete", current.data, None)
            # À la corbeille, tel qu'il était, dans la MÊME transaction : une suppression défaite ne laisse rien dans la corbeille. Les
            # fichiers de ses champs restent en place (une restauration les retrouve) ; ils partent à la purge.
            await q.put_trash(current, deleted_by=ctx.user_id or f"system:{ctx.reason}", files=self._field_files(compiled, current.data))
            await q.drop_unique(doctype, name)  # ses valeurs uniques redeviennent libres
            # Les assignés ouverts, lus AVANT de disparaître avec le document : une règle « Suppression » qui les prévient les trouve.
            assignees = tuple(a["assignee"] for a in await q.assignments(doctype, name) if a.get("status") == "open") if self.notifications else None
            attached = await q.remove_collaboration(doctype, name)  # commentaires, assignations et pièces jointes disparaissent avec lui
        await self._after_delete(ctx, compiled, current, assignees=assignees)
        await self._settle(ctx, written)
        if attached and self.files is not None:
            try:
                await self.files.release(ctx, {fid: (doctype, ATTACHMENT_FIELD) for fid in attached})
            except Exception as e:  # noqa: BLE001 - un fichier orphelin vaut mieux qu'une suppression qui échoue après coup
                self._log.error("attachment release failed", doctype=doctype, error=repr(e))


    async def bulk(self, ctx: RequestContext, doctype: str, action: Any, names: Any, *, data: Any = None) -> dict[str, Any]:
        """Une même action sur plusieurs documents (la liste, « Actions ») : `update` (poser les valeurs de `data` sur chacun), `delete`, `submit`, `cancel`.

        Chaque document est traité SEUL, par la même porte que d'habitude (droits, validation, hooks, liens, version) : un refus sur l'un
        (introuvable, hook, version périmée…) ne retient pas les autres, il est rendu avec son code. La réponse dit pour chacun s'il est passé.
        Le droit d'effectuer l'action est exigé UNE fois d'abord (un lecteur seul n'obtient pas cent refus). 100 documents au plus.
        """
        self._enter(ctx, f"doc.bulk.{action}", doctype)
        compiled = self._doctype(doctype)
        if action not in BULK_ACTIONS:
            raise ValidationFailed(f"action en lot inconnue : {action!r} (permises : {', '.join(BULK_ACTIONS)})", code="bulk_action")
        if not isinstance(names, list) or not names or len(names) > MAX_BULK or not all(isinstance(n, str) and n for n in names):
            raise ValidationFailed(f"names : une liste de 1 à {MAX_BULK} noms", code="bulk_names")
        if action in ("submit", "cancel"):
            self._submittable(doctype)
        self._scope(ctx, compiled, {"update": "write"}.get(action, action))  # type: ignore[arg-type]
        if compiled.definition.single:
            raise ValidationFailed(f"{doctype} est un document unique : pas d'action en lot", code="single_document")
        patch: dict[str, Any] = {}
        if action == "update":
            patch = self._bulk_patch(compiled, data, await self._form_rules(ctx, compiled))
            if reserved := sorted(self._access(ctx, compiled).locked & set(patch)):
                raise FieldNotWritable(reserved)  # une fois, d'emblée : pas cent refus identiques, un par document
        results = []
        for name in dict.fromkeys(names):
            try:
                current = await self.get(ctx, doctype, name)
                if action == "update":
                    await self.update(ctx, doctype, name, {**current["data"], **patch}, current["version"])
                elif action == "delete":
                    await self.delete(ctx, doctype, name)
                elif action == "submit":
                    await self.submit(ctx, doctype, name, current["version"])
                else:
                    await self.cancel(ctx, doctype, name, current["version"])
                results.append({"name": name, "ok": True})
            except DoctypeError as e:
                results.append({"name": name, "ok": False, "code": e.code, "message": e.message, **({"details": e.details} if e.details else {})})
            except Exception as e:  # noqa: BLE001 - un document qui échoue pour une raison interne ne fait pas perdre le compte rendu des autres
                self._log.error("bulk operation failed", op=action, doctype=doctype, name=name, error=repr(e))
                results.append({"name": name, "ok": False, "code": "internal_error", "message": "Erreur interne"})
        done = sum(1 for r in results if r["ok"])
        return {"results": results, "done": done, "failed": len(results) - done}

    @staticmethod
    def _bulk_patch(compiled: CompiledDocType, data: Any, rules: FormRules = NO_RULES) -> dict[str, Any]:
        """Les valeurs à poser : des champs SIMPLES et connus (ni tableau, ni secret, ni fichier, ni champ copié d'un autre document), modifiables
        (ni en lecture seule dans le YAML, ni par l'habillage de l'organisation : `rules`)."""
        if not isinstance(data, dict) or not data:
            raise ValidationFailed("data : les champs à modifier, au moins un", code="bulk_data")
        by_name = compiled.definition.field_map
        errors = []
        for key in data:
            f = by_name.get(key)
            if f is None:
                errors.append({"field": key, "msg": "Champ inconnu", "type": "extra_forbidden"})
            elif f.fieldtype == "Table" or f.fieldtype == "Password" or f.fieldtype in FILE_TYPES or f.fetch_from or f.read_only or f.hidden or key in rules.read_only:
                errors.append({"field": key, "msg": "Ce champ ne se modifie pas en lot", "type": "bulk_field"})
        if errors:
            raise ValidationFailed(details=errors)
        return dict(data)

    async def rename(self, ctx: RequestContext, doctype: str, name: str, new_name: Any) -> dict[str, Any]:
        """Change le NOM d'un brouillon (`allow_rename: true`) : tous les documents qui le citent par un Link suivent, dans la même transaction.

        Il faut pouvoir écrire le document (pas de droit distinct). Le renommage est tout ou rien : un nom déjà pris (409), un document qui cite l'ancien
        nom et que le nouveau rendrait invalide, une panne au milieu, et rien n'a bougé. Les commentaires, assignations, pièces jointes, valeurs uniques et
        l'historique du document le suivent ; une entrée `rename` y garde l'ancien nom. Les documents qui le citent sont réécrits sans contrôle de leurs
        droits (c'est la conséquence du renommage, pas une modification de l'utilisateur), mais chacun a son entrée d'historique à son nom.
        """
        self._enter(ctx, "doc.rename", doctype, name)
        compiled = self._doctype(doctype)
        d = compiled.definition
        if not d.allow_rename:
            raise ValidationFailed(f"{doctype} ne se renomme pas (`allow_rename` n'est pas activé)", code="rename_not_allowed")
        new = valid_name(new_name, "new_name")
        current, write = await self._load_for_change(ctx, compiled, name, "write")
        if not write.granted:
            # Un partage en écriture laisse modifier CE document, pas le renommer : le renommage réécrit tous ceux qui le citent.
            raise PermissionDenied()
        if new == name:
            raise ValidationFailed("Le nouveau nom est le nom actuel", code="rename_same")
        if current.docstatus != DRAFT:
            raise DocumentLocked(f"{doctype} {name!r} est {STATUS_WORDS[current.docstatus]} : il ne se renomme plus")
        referrers = self._registry.referrers(doctype)
        relinked: list[DocEvent] = []
        async with self._query(ctx) as q:
            await q.lock_for_delete(doctype, name)  # comme une suppression : une écriture qui crée un lien vers lui attend, ou a fini avant que nous cherchions
            try:
                renamed = await q.rename(doctype, name, new, scope=write)
            except AlreadyExists:
                raise DoctypeError("already_exists", f"{doctype} {new!r} existe déjà", status=409) from None
            for ref_doc in await q.referrers_of(doctype, name, [r.key() for r in referrers]):
                ref_compiled = self._registry.get(ref_doc.doctype)
                data = _relabel(ref_compiled, [r for r in referrers if r.doctype == ref_doc.doctype], ref_doc.data, doctype, name, new)
                if data != ref_doc.data:
                    updated = await q.relink(ref_doc.doctype, ref_doc.name, data)
                    await self._record(q, ctx, ref_compiled, updated, "update", ref_doc.data, updated.data)
                    relinked.append(self._doc_event(ctx, ref_compiled, updated, "update", ref_doc.data))
            doc = await q.get(doctype, new, scope=Scope.everything("read"))  # relu : il a pu se citer lui-même
            assert doc is not None  # renommé dans cette transaction
            await self._record(q, ctx, compiled, doc, "rename", {"name": name}, {"name": new})
        await self._emit(
            f"doctype.{doctype}.after_rename",
            {"doctype": doctype, "old_name": name, "name": new, "tenant_id": ctx.tenant_id, "user": ctx.user_id},
        )
        self._dispatch(relinked)  # les documents qui le citaient ont changé de valeur (le renommé lui-même : un changement de nom, pas une modification)
        await self.realtime.doc_changed(ctx.tenant_id, {e.doctype for e in relinked})
        return self._present(doc, ctx)

