"""Le cycle de vie : submit, cancel, amend, transitions de workflow, mappings."""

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
from .common import _TRANSITIONS, _amended_name  # noqa: F401
from .tx import _TxWrites, _Transaction  # noqa: F401


class _Lifecycle:

    # ── Soumission (documents soumettables) ───────────────────
    async def submit(self, ctx: RequestContext, doctype: str, name: str, version: Any) -> dict[str, Any]:
        """Brouillon -> soumis. Le document est figé ; ses hooks `on_submit` (le stock, la comptabilité…) tournent dans la même transaction."""
        return await self._transition(ctx, doctype, name, version, "submit")

    async def cancel(self, ctx: RequestContext, doctype: str, name: str, version: Any) -> dict[str, Any]:
        """Soumis -> annulé. On n'efface rien : ses hooks `on_cancel` écrivent l'inverse de ce que `on_submit` a écrit."""
        return await self._transition(ctx, doctype, name, version, "cancel")

    async def amend(self, ctx: RequestContext, doctype: str, name: str) -> dict[str, Any]:
        """Copie en brouillon d'un document ANNULÉ (`amended_from` le désigne), pour le corriger et le soumettre à nouveau.

        Un document annulé ne s'amende qu'une fois : le nom de l'amendement se déduit de celui du document (`FA-1` -> `FA-1-1`),
        un second amendement du même document trouverait ce nom pris. Il faut le droit de créer (c'est une création) et de lire.
        """
        self._enter(ctx, "doc.amend", doctype, name)
        compiled = self._submittable(doctype)
        create, read = self._scope(ctx, compiled, "create"), self._scope(ctx, compiled, "read")
        async with self._query(ctx) as q:
            source = await q.get(doctype, name, scope=read)
        if source is None:
            raise NotFound("document_not_found", f"{doctype} {name!r} introuvable")
        if source.docstatus != CANCELLED:
            raise InvalidDocStatus(f"{doctype} {name!r} est {STATUS_WORDS[source.docstatus]} : seul un document annulé s'amende")
        self._require_hooks(compiled)
        new_name = _amended_name(source)
        if len(new_name) > MAX_NAME:
            raise ValidationFailed(f"le nom de l'amendement dépasse {MAX_NAME} caractères", code="name_too_long")
        skipped = set(compiled.definition.secret_fields) | {f.fieldname for f in compiled.definition.fields if f.no_copy}
        carried = {k: v for k, v in source.data.items() if k not in skipped}  # un secret ne se recopie jamais (on le saisit à nouveau), ni un champ `no_copy`
        # Ses liens recopiés ne se jugent pas sur l'ÉTAT de leur cible (annulée depuis, peut-être : c'est souvent la raison de l'amendement) ;
        # la soumission de l'amendement, elle, les rejugera.
        return await self._create(ctx, compiled, create, carried, name=new_name, amended_from=source.name, copied=carried)

    @staticmethod
    def _transition_open(compiled: CompiledDocType, action: str, data: Mapping[str, Any], org: WorkflowRules = NO_WORKFLOW_RULES) -> bool:
        """Cette transition est-elle ouverte sur le document STOCKÉ ? La condition du YAML ET ce que l'organisation resserre (§3.6) :
        une transition fermée par l'organisation ne passe jamais, et sa condition s'ajoute à celle du YAML (jamais à la place)."""
        tree = compiled.transition_conditions.get(action)
        if tree is not None and not evaluate(tree, data):
            return False
        return org.allows(action, data)

    async def _workflow(self, q: Query, doctype: str, compiled: CompiledDocType) -> tuple[Any, WorkflowRules]:
        """L'automate de ce type tel que CETTE organisation le vit (ses ajouts compris) et ce qu'elle resserre : lu à chaque porte."""
        if compiled.definition.workflow is None:
            return None, NO_WORKFLOW_RULES
        found = await q.get_override(KIND_WORKFLOW, doctype)
        return effective_workflow(compiled, (found or {}).get("config"))

    def _mappings_from(self, source: str) -> list[tuple[Any, Any]]:
        """`(type cible compilé, déclaration)` pour tout type qui dit se créer depuis `source`.

        La déclaration vit sur la CIBLE (process/mapper.md §1) : on parcourt donc le registre. Il n'y a pas d'index, mais
        l'appel est rare (ouverture d'une fiche) et le registre tient en mémoire.
        """
        out = []
        for name in self._registry.names():
            compiled = self._registry.get(name)
            for m in compiled.definition.created_from or []:
                if m.source == source:
                    out.append((compiled, m))
        return out

    @staticmethod
    def _status_allows(m: Any, docstatus: int) -> bool:
        return m.source_status == "any" or docstatus == (SUBMITTED if m.source_status == "submitted" else DRAFT)

    async def _mapping_done(self, q: Any, target: Any, m: Any, source_name: str) -> dict[str, dict[int, Decimal]]:
        """Ce qui a déjà été fait pour chaque ligne de la source, par table de la cible.

        La lecture ignore DÉLIBÉRÉMENT le périmètre de l'appelant (`Query.cited_rows`) : un document cible qu'il ne peut
        pas voir a tout de même consommé la quantité, et l'ignorer ferait préremplir — donc livrer — deux fois. Rien de ce
        qui est lu ne ressort : il n'obtient qu'une quantité.
        """
        done: dict[str, dict[int, Decimal]] = {}
        for table, lines in m.lines.items():
            if lines.quantity is None or lines.document is None:
                continue
            rows = await q.cited_rows(target.definition.name, table, lines.document, source_name, limit=MAX_MAPPING_SOURCES)
            if len(rows) > MAX_MAPPING_SOURCES:
                raise ValidationFailed(
                    f"plus de {MAX_MAPPING_SOURCES} {target.definition.name} citent déjà {source_name!r} : le reste à faire n'est plus calculable",
                    code="mapping_too_many_sources",
                )
            done[table] = already_done(rows, lines, source_name)
        return done

    def _mapping_children(self, target: Any, source: Any, m: Any) -> dict[str, tuple[Any, Any]]:
        """Par champ Table de la cible : (DocType de ses lignes, DocType des lignes de la source). Validé au chargement."""
        out = {}
        for table, lines in m.lines.items():
            tf, sf = target.definition.field_map.get(table), source.definition.field_map.get(lines.from_)
            if tf is None or sf is None:
                continue
            out[table] = (self._registry.get(str(tf.options)).definition, self._registry.get(str(sf.options)).definition)
        return out

    async def available_mappings(self, ctx: RequestContext, doctype: str, name: str) -> dict[str, Any]:
        """Ce que CET appelant peut créer depuis CE document, maintenant (le menu « Créer > » de la fiche).

        Comme `/transitions`, le Desk ne peut pas en juger seul : le jeton ne porte pas les grants, l'état de la source
        compte, et une source entièrement servie n'offre plus rien. Une cible soldée est donc ABSENTE de la réponse —
        c'est ce qui évite le double transfert, que la seule recopie ne peut pas empêcher.
        """
        self._enter(ctx, "doc.mappings", doctype, name)
        source = self._doctype(doctype)
        candidates = self._mappings_from(doctype)
        if not candidates:
            return {"mappings": []}
        async with self._query(ctx) as q:
            doc = await q.get(doctype, name, scope=self._scope(ctx, source, "read", single=True))
            if doc is None:
                raise NotFound("document_not_found", f"{doctype} {name!r} introuvable")
            out = []
            for target, m in candidates:
                # `scope_for` et non `self._scope` : ici un droit absent ÉCARTE l'entrée, il ne refuse pas la requête.
                if not self._status_allows(m, doc.docstatus) or not scope_for(target.definition, ctx, "create").granted:
                    continue
                entry = {"doctype": target.definition.name, "label": m.label or target.definition.label or target.definition.name}
                if any(lines.quantity is not None for lines in m.lines.values()):
                    values = map_document(
                        target.definition, source.definition, m, self._access(ctx, source).readable(doc.data), source_name=name,
                        children=self._mapping_children(target, source, m),
                        done=await self._mapping_done(q, target, m, name),
                    )
                    if nothing_left(values, m):
                        continue  # tout est servi : le bouton n'a plus lieu d'être
                out.append(entry)
        return {"mappings": out}

    async def mapped_values(self, ctx: RequestContext, target_doctype: str, source_doctype: str, name: str) -> dict[str, Any]:
        """Les valeurs d'un brouillon prérempli depuis `source_doctype`/`name`. N'ÉCRIT RIEN.

        L'utilisateur doit pouvoir ajuster les quantités avant d'enregistrer, et la validation ordinaire s'applique
        ensuite : pas de chemin d'écriture parallèle (la leçon de `csv_import.py`). Il faut lire la source avec son
        propre périmètre et pouvoir créer la cible.
        """
        self._enter(ctx, "doc.map", target_doctype, name)
        target, source = self._doctype(target_doctype), self._doctype(source_doctype)
        m = next((d for d in target.definition.created_from or [] if d.source == source_doctype), None)
        if m is None:
            raise NotFound("mapping_not_found", f"{target_doctype} ne se crée pas depuis {source_doctype!r}")
        self._scope(ctx, target, "create")  # lève 403 si l'appelant ne peut pas créer la cible
        async with self._query(ctx) as q:
            doc = await q.get(source_doctype, name, scope=self._scope(ctx, source, "read", single=True))
            if doc is None:
                raise NotFound("document_not_found", f"{source_doctype} {name!r} introuvable")
            if not self._status_allows(m, doc.docstatus):
                raise InvalidDocStatus(
                    f"{source_doctype} {name!r} est {STATUS_WORDS[doc.docstatus]} : il faut qu'il soit "
                    f"{'soumis' if m.source_status == 'submitted' else 'brouillon'} pour en créer un {target_doctype}"
                )
            # Recopier, c'est MONTRER : un champ de la source que l'appelant ne lit pas ne passe pas dans le brouillon qu'on lui rend.
            values = map_document(
                target.definition, source.definition, m, self._access(ctx, source).readable(doc.data), source_name=name,
                children=self._mapping_children(target, source, m),
                done=await self._mapping_done(q, target, m, name),
            )
        return {"doctype": target_doctype, "from": {"doctype": source_doctype, "name": name}, "values": values}

    async def available_transitions(self, ctx: RequestContext, doctype: str, name: str) -> dict[str, Any]:
        """Les transitions que CET appelant peut faire sur CE document, maintenant (pour les boutons de la fiche).

        Le Desk ne peut pas en décider seul : le jeton d'xauth ne porte pas les grants, et `not_owner` dépend du document. Le
        serveur répond donc avec l'état courant et la liste des actions ouvertes — il revérifie tout à l'écriture de toute façon.
        """
        self._enter(ctx, "doc.transitions", doctype, name)
        compiled = self._doctype(doctype)
        if compiled.definition.workflow is None:
            return {"state": None, "transitions": []}
        async with self._query(ctx) as q:
            doc = await q.get(doctype, name, scope=self._scope(ctx, compiled, "read"))
            wf, org = await self._workflow(q, doctype, compiled)
        if doc is None:
            raise NotFound("document_not_found", f"{doctype} {name!r} introuvable")
        state = doc.workflow_state or wf.initial
        out = []
        for t in wf.transitions:
            if t.from_ != state:
                continue
            grant = compiled.definition.transition_grant(t)
            if grant is None or grant not in ctx.permissions:
                continue
            if (t.not_owner or t.action in org.not_owner) and doc.owner == ctx.owner_id:
                continue
            if not self._transition_open(compiled, t.action, doc.data, org):
                continue
            out.append({"action": t.action, "to": t.to, "docstatus": wf.docstatus_of(t.to),
                        **({"description": t.description} if t.description else {})})
        return {"state": state, "docstatus": doc.docstatus, "version": doc.version, "transitions": out}

    async def workflow_transition(self, ctx: RequestContext, doctype: str, name: str, action: Any, version: Any) -> dict[str, Any]:
        """Fait passer un document d'un état de workflow à l'autre (process/programme.md §3.2).

        Ce qui est vérifié, dans cet ordre : le document est LISIBLE (hors périmètre = introuvable, comme partout), la
        transition existe et part de l'état où le document se trouve, l'appelant détient le GRANT de cette transition (jamais un
        rôle), et `not_owner` écarte celui qui a créé le document — on n'approuve pas sa propre demande.

        Puis UNE écriture conditionnelle sur (version, état) : c'est elle qui rend la transition unique sous concurrence. Si
        l'état d'arrivée change le `docstatus`, le document est soumis ou annulé PAR LA MÊME écriture — un seul automate — et
        les hooks `on_submit` / `before_cancel` / `on_cancel` tournent dans la transaction, exactement comme pour `/submit`.
        """
        self._enter(ctx, "doc.transition", doctype, name)
        compiled = self._doctype(doctype)
        if compiled.definition.workflow is None:
            raise ValidationFailed(f"{doctype} n'a pas de workflow", code="no_workflow")
        if not isinstance(action, str) or not action.strip():
            raise ValidationFailed("`action` est obligatoire", code="missing_field")
        if not isinstance(version, int) or isinstance(version, bool) or version < 1:
            raise ValidationFailed("`version` (entier >= 1) est obligatoire", code="version_required")

        read = self._scope(ctx, compiled, "read")
        async with self._query(ctx) as q:
            current = await q.get(doctype, name, scope=read)
            # L'automate de l'ORGANISATION : une transition qu'elle a ajoutée n'existe que pour elle (§3.6).
            wf, org = await self._workflow(q, doctype, compiled)
        transition = wf.transition(action.strip())
        if transition is None:
            raise ValidationFailed(f"{action!r} n'est pas une transition de {doctype}", code="unknown_transition")
        if current is None:
            raise NotFound("document_not_found", f"{doctype} {name!r} introuvable")
        state = current.workflow_state or wf.initial
        if state != transition.from_:
            raise InvalidDocStatus(f"{doctype} {name!r} est dans l'état {state!r}, pas {transition.from_!r}")
        grant = compiled.definition.transition_grant(transition)
        if grant is None or grant not in ctx.permissions:
            raise PermissionDenied()
        if (transition.not_owner or transition.action in org.not_owner) and current.owner == ctx.owner_id:
            # Séparation des pouvoirs. Le dire n'apprend rien de secret (l'appelant détient le grant, il voit le document) et
            # évite de laisser croire à un droit manquant : c'est la règle du workflow, pas une permission à demander.
            raise DoctypeError("not_owner", "Vous ne pouvez pas faire cette transition sur un document dont vous êtes l'auteur", status=403)
        if transition.action in org.closed:
            # Fermée par l'organisation (§3.6) : ce n'est pas un droit qui manque, c'est une transition qui n'existe pas ici.
            raise ValidationFailed(
                f"{transition.action!r} n'est pas une transition de {doctype} dans cette organisation", code="transition_closed",
            )
        # La condition se juge sur le document LU ; l'écriture conditionnelle plus bas porte sur (version, état), donc une donnée
        # modifiée entre-temps rend un conflit de version — jamais une transition passée sur un contenu qu'on n'a pas évalué.
        if not self._transition_open(compiled, transition.action, current.data, org):
            raise ValidationFailed(
                f"{doctype} {name!r} ne remplit pas la condition de {transition.action!r}", code="transition_condition",
            )
        if current.version != version:
            raise VersionConflict(f"{doctype} {name!r} a été modifié (version attendue {version})")

        before, after = wf.docstatus_of(state), wf.docstatus_of(transition.to)
        self._require_hooks(compiled)
        if after == SUBMITTED and before != SUBMITTED:
            try:  # figer, c'est écrire : la définition a pu changer depuis la saisie
                compiled.validate_data(current.data, rules=await self._form_rules(ctx, compiled))
            except ValidationFailed as e:
                raise ValidationFailed("Ce document ne respecte plus la définition : corrigez-le avant cette transition", details=e.details) from None

        async with self._query(ctx) as q:
            if after == CANCELLED and before == SUBMITTED and self._registry.referrers(doctype):
                await q.lock_for_delete(doctype, name)  # avant l'état, pour la raison dite dans `_transition`
            doc = await q.workflow_transition(
                doctype, name,
                source_state=current.workflow_state, target_state=transition.to,
                target_status=after, expected_version=version, scope=read,
            )
            # L'historique parle le vocabulaire fermé des versions : une transition qui soumet ou annule s'y inscrit comme
            # telle (ces entrées-là ne se purgent jamais), les autres sont des modifications de l'état.
            if after == CANCELLED and before == SUBMITTED:
                await self._check_not_cited(q, compiled, name, doc.data)  # la même règle qu'à `/cancel` : un circuit ne la contourne pas
            recorded = "submit" if after == SUBMITTED and before != SUBMITTED else "cancel" if after == CANCELLED and before != CANCELLED else "update"
            await self._record(q, ctx, compiled, doc, recorded, {"workflow_state": state}, {"workflow_state": transition.to})
            written = _TxWrites()
            if after == CANCELLED and before != CANCELLED:
                await q.drop_unique(doctype, name)
                written.extend(await self._tx_hooks(ctx, compiled, q, doc, "before_cancel"))
                written.extend(await self._tx_hooks(ctx, compiled, q, doc, "on_cancel"))
            elif after == SUBMITTED and before != SUBMITTED:
                written.extend(await self._tx_hooks(ctx, compiled, q, doc, "on_submit"))
        await self._emit(
            f"doctype.{doctype}.after_transition",
            {"doctype": doctype, "name": doc.name, "tenant_id": ctx.tenant_id, "version": doc.version, "user": ctx.user_id,
             "action": transition.action, "from": state, "to": transition.to, "docstatus": doc.docstatus},
        )
        self._rules(ctx, compiled, doc, recorded, None)
        await self._settle(ctx, written)
        # Une transition qui SOUMET ou ANNULE porte les mêmes hooks d'après-commit qu'un `/submit` direct : un circuit
        # d'approbation ne doit pas faire disparaître l'envoi du courriel (`recorded` vaut déjà « submit » ou « cancel »).
        if recorded in ("submit", "cancel"):
            await self._after_transition(ctx, compiled, doc, recorded)
        # L'automatisation qui suit : celle de la transition (YAML, ou ajoutée par l'organisation), sinon celle que l'organisation a
        # posée sur une transition de l'application (§3.6).
        flow = transition.flow or org.flows.get(transition.action)
        if flow:  # après le commit, en tâche de fond, au nom de l'acteur (flows.py) ; son sort ne change rien ici
            self.flows.start(ctx, flow, {
                "doctype": doctype, "name": doc.name, "version": doc.version, "docstatus": doc.docstatus,
                "action": transition.action, "from": state, "to": transition.to, "user": ctx.user_id,
            })
        return self._present(doc, ctx)

    async def _transition(self, ctx: RequestContext, doctype: str, name: str, version: Any, action: str) -> dict[str, Any]:
        self._enter(ctx, f"doc.{action}", doctype, name)
        compiled = self._submittable(doctype)
        if (wf := compiled.definition.workflow) is not None:
            # Un seul automate : sur un type à workflow, c'est une TRANSITION qui soumet ou annule. Laisser `/submit` passer
            # ici reviendrait à contourner l'étape d'approbation — et à poser un `docstatus` qu'aucun état ne porte.
            wanted = [t.action for t in wf.transitions if wf.docstatus_of(t.to) == (SUBMITTED if action == "submit" else CANCELLED)]
            raise DoctypeError(
                "workflow_transition_required",
                f"{doctype} suit un workflow : employez une transition" + (f" ({', '.join(wanted)})" if wanted else ""),
                status=409,
            )
        if not isinstance(version, int) or isinstance(version, bool) or version < 1:
            raise ValidationFailed("`version` (entier >= 1) est obligatoire", code="version_required")
        current, scope = await self._load_for_change(ctx, compiled, name, action)  # type: ignore[arg-type]
        source, target, hook = _TRANSITIONS[action]
        if current.docstatus != source:
            raise InvalidDocStatus(f"{doctype} {name!r} est {STATUS_WORDS[current.docstatus]}")
        if current.version != version:
            raise VersionConflict(f"{doctype} {name!r} a été modifié (version attendue {version})")
        self._require_hooks(compiled)
        if action == "submit":
            try:  # la définition (ou l'habillage de l'organisation) a pu changer depuis la saisie du brouillon : on ne fige pas ce qu'elle n'accepterait plus
                compiled.validate_data(current.data, rules=await self._form_rules(ctx, compiled))
            except ValidationFailed as e:
                raise ValidationFailed("Ce brouillon ne respecte plus la définition : corrigez-le avant de le soumettre", details=e.details) from None
        async with self._query(ctx) as q:
            if action == "cancel" and self._registry.referrers(doctype):
                # Le verrou de la ligne AVANT l'état : sous PostgreSQL un verrou porte sur une VERSION de ligne ; posé après l'UPDATE,
                # il viserait la version neuve et ne rencontrerait pas le `FOR KEY SHARE` qu'un paiement soumis à l'instant tient sur
                # l'ancienne — mesuré, les deux passaient. Sous SQLite ce SELECT ne verrouille rien : l'UPDATE qui suit reste la première
                # écriture, celle qui prend la base avant que les hooks ne lisent.
                await q.lock_for_delete(doctype, name)
            # L'état D'ABORD : cet UPDATE conditionnel est ce qui rend la transition unique (idempotence), et sur SQLite
            # c'est l'écriture qui prend le verrou de la base avant que les hooks ne lisent quoi que ce soit.
            doc = await q.transition(doctype, name, source=source, target=target, expected_version=version, scope=scope)
            if action == "submit":
                # Figer, c'est écrire : un lien qui exige un état de sa cible (`target_status`) se rejuge ici, tous (lignes et DynamicLink
                # compris), avec le périmètre de celui qui soumet. La cible a pu être annulée depuis la saisie du brouillon.
                try:
                    await self._check_links(ctx, q, compiled, doc.data, None, constrained_only=True)
                except ValidationFailed as e:
                    raise ValidationFailed("Ce brouillon cite un document dans un état que son lien refuse : corrigez-le avant de le soumettre", details=e.details) from None
            if action == "cancel":
                await self._check_not_cited(q, compiled, name, doc.data)
            await self._record(q, ctx, compiled, doc, action, {"docstatus": source}, {"docstatus": target})
            written = _TxWrites()
            if action == "cancel":
                await q.drop_unique(doctype, name)  # un document annulé ne retient plus ses valeurs : son amendement peut les reprendre
                written.extend(await self._tx_hooks(ctx, compiled, q, doc, "before_cancel"))
            written.extend(await self._tx_hooks(ctx, compiled, q, doc, hook))
        await self._emit(
            f"doctype.{doctype}.after_{action}",
            {"doctype": doctype, "name": doc.name, "tenant_id": ctx.tenant_id, "version": doc.version, "user": ctx.user_id, "docstatus": doc.docstatus},
        )
        self._rules(ctx, compiled, doc, action, None)
        await self._settle(ctx, written)
        await self._after_transition(ctx, compiled, doc, action)
        return self._present(doc, ctx)

    async def _after_transition(self, ctx: RequestContext, compiled: CompiledDocType, doc: StoredDoc, action: str) -> None:
        """`after_submit` / `after_cancel`, APRÈS le commit de la transition. Les erreurs sont journalisées, jamais levées (D2).

        C'est le seul endroit où un effet EXTÉRIEUR a sa place : envoyer un courriel, appeler une API, publier un webhook. Dans
        `on_submit`, le même effet ne pourrait plus être défait si une écriture suivante échouait — le courriel serait parti et le
        document resterait brouillon (traoreera/doctype#59). Ici, l'état est déjà durable : un échec n'enlève rien, il se voit au
        journal, et le hook est responsable de sa propre reprise.

        Pas de `tx` : la transaction est fermée. Pas de refus non plus — lever ici ne défairait rien et mentirait à l'appelant,
        dont le document EST soumis.
        """
        event = f"after_{action}"
        refs = compiled.definition.hooks.for_event(event)
        if not refs:
            return
        doctype = compiled.definition.name

        async def get(dt: str, nm: str) -> dict[str, Any] | None:
            async with self._query(ctx) as q:
                found = await q.get(dt, nm, scope=Scope.everything("read"))
            return self._present(found) if found else None

        async def record(**changes: Any) -> dict[str, Any]:
            """Ce que le hook a FAIT, posé sur son propre document : l'état d'un envoi, sa date, sa raison d'échec.

            Un effet extérieur doit pouvoir dire s'il a réussi, sinon rien ne distingue « envoyé » de « jamais tenté ». Après le
            commit il n'y a plus de transaction, et `doctype_writer` écrit avec les droits d'un CLIENT : un champ `read_only`
            comme `status` lui est refusé. Cette porte-là écrit comme un hook, dans sa propre petite transaction, et reste
            bornée aux champs `allow_on_submit` du document — tout le reste est figé par la soumission, ici comme ailleurs.
            """
            async with self._query(ctx) as q:
                tx = _Transaction(self, ctx, q, event)
                fresh = await tx.get(doctype, doc.name, lock=True)
                if fresh is None:  # supprimé entre le commit et ici
                    raise NotFound("document_not_found", f"{doctype} {doc.name!r} introuvable")
                return await tx.update(doctype, doc.name, {**fresh["data"], **changes}, fresh["version"])

        view = MappingProxyType(self._mask_data(compiled, doc.data) or {})
        for ref in refs:
            fn = self._hooks.get(ref)
            if fn is None:
                self._log.error(f"{event} hook unavailable", hook=ref, doctype=doctype)
                continue
            try:
                hook_event = HookEvent(event, ctx, doctype, doc.name, view, None, get, None, None, record)
                await asyncio.wait_for(fn(hook_event), timeout=self._hook_settings.timeout_seconds)
            except Exception as e:  # noqa: BLE001 - y compris TimeoutError
                self._log.error(f"{event} hook failed", hook=ref, doctype=doctype, name=doc.name, error=repr(e))

    async def _tx_hooks(
        self, ctx: RequestContext, compiled: CompiledDocType, q: Query, doc: StoredDoc, event: str, *,
        old: Mapping[str, Any] | None = None, depth: int = 0,
    ) -> _TxWrites:
        """`on_submit`, `on_cancel`, `before_cancel`, `on_update_after_submit`, `on_trash` : dans la transaction, avec le droit d'écrire d'autres documents. Un refus défait tout.

        Rend ce que les hooks ont écrit : l'appelant le donne aux règles de notification APRÈS le commit (`_dispatch`), jamais si la transaction échoue."""
        refs = compiled.definition.hooks.for_event(event)
        if not refs:
            return _TxWrites()
        if depth > MAX_TX_DEPTH:
            # Un hook écrit un document dont le hook en écrit un autre… : au-delà, c'est une boucle (A met à jour B qui met à jour A).
            self._log.error("hook recursion", doctype=compiled.definition.name, hook_event=event, depth=depth)
            raise DoctypeError("hook_recursion", f"des hooks s'appellent en chaîne au-delà de {MAX_TX_DEPTH} niveaux", status=500)
        doctype = compiled.definition.name

        async def get(dt: str, nm: str) -> dict[str, Any] | None:
            found = await q.get(dt, nm, scope=Scope.everything("read"))
            return self._present(found) if found else None

        tx = _Transaction(self, ctx, q, event, depth=depth)
        view = MappingProxyType(self._mask_data(compiled, doc.data) or {})
        old_view = MappingProxyType(self._mask_data(compiled, old) or {}) if old is not None else None
        for ref in refs:
            fn = self._hooks.get(ref)
            if fn is None:  # désenregistré entre le contrôle initial et maintenant
                raise DoctypeError("hook_unavailable", "des hooks de ce DocType sont indisponibles", status=503)
            await self._call_trusted(ref, fn(HookEvent(event, ctx, doctype, doc.name, view, old_view, get, tx)))  # type: ignore[arg-type]
        return tx.writes

    async def _settle(self, ctx: RequestContext, writes: _TxWrites) -> None:
        """Après le commit, ce que les hooks ont écrit dans la transaction : les règles de notification le voient, et les hooks `after_insert` /
        `after_save` des documents écrits s'exécutent (journalisés en cas d'échec, comme ceux d'une écriture ordinaire). Jamais si la transaction échoue."""
        self._dispatch(writes.events)
        if writes.jobs and self.jobs is not None:
            self.jobs.wake()  # les tâches déposées dans la transaction sont maintenant visibles de l'exécuteur
        await self.realtime.doc_changed(ctx.tenant_id, {e.doctype for e in writes.events})  # ce que les hooks ont écrit change aussi à l'écran
        for compiled, doc, old in writes.saved:
            await self._after_hooks(ctx, compiled, doc, old)

