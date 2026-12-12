"""Les lectures et écritures dans la transaction d'un hook : `_Readings`, `_Transaction`, `SystemReader(s)`."""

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

@dataclass
class _TxWrites:
    """Ce que les hooks ont écrit dans une transaction, pour l'après-commit (`DocumentService._settle`) : les événements des règles de notification,
    et les documents dont les hooks `after_insert` / `after_save` restent à appeler."""

    events: list[DocEvent] = field(default_factory=list)
    saved: list[tuple[CompiledDocType, StoredDoc, Mapping[str, Any] | None]] = field(default_factory=list)
    jobs: bool = False  # une tâche de fond a été déposée (`tx.enqueue`) : l'exécuteur est réveillé au commit

    def extend(self, other: _TxWrites) -> None:
        self.events += other.events
        self.saved += other.saved
        self.jobs = self.jobs or other.jobs


# Les champs qui REGROUPENT une somme (`tx.sum(…, by=)`) : une clé lue de la même façon sur les deux bases, c'est-à-dire une chaîne
# JSON — un texte, un choix, un lien, une date (forme canonique `AAAA-MM-JJ`). Ni un nombre (un nombre JSON revient en texte d'un
# côté, en nombre de l'autre), ni une case (absente, nulle et fausse sont un seul état pour `same_value`, trois clés pour un groupe),
# ni un lien DYNAMIQUE : sa valeur n'est qu'un nom, que deux types visés peuvent porter (le client et le fournisseur « ACME ») — leurs
# montants iraient sous une seule clé. Ajouter un type ici élargit un contrat publié ; en retirer un le casserait.
SUM_BY_TYPES = ("Text", "Select", "Link", "Date")

def _summable(compiled: CompiledDocType, field: Any, by: Any) -> FieldDef:
    """Le champ à sommer (un Decimal ou Currency du type) et, s'il y en a une, la clé qui regroupe (`SUM_BY_TYPES`) : la même règle pour
    `tx.sum` et pour `DocumentService.sum`. Rend le champ sommé, dont l'échelle fait celle du total."""
    target = compiled.definition.field_map.get(field) if isinstance(field, str) else None
    if target is None or target.fieldtype not in DECIMAL_TYPES:
        raise ValidationFailed(f"{compiled.definition.name}.{field} n'est pas un champ Decimal ou Currency : il ne se somme pas", code="not_summable")
    if by is not None:
        key = compiled.definition.field_map.get(by) if isinstance(by, str) else None
        if key is None or key.fieldtype not in SUM_BY_TYPES:
            raise ValidationFailed(
                f"{compiled.definition.name}.{by} ne regroupe pas une somme : il faut un champ {', '.join(SUM_BY_TYPES)}",
                code="not_groupable",
            )
    return target

def _exact_sum(values: Any, field: FieldDef) -> Decimal:
    """La somme EXACTE de valeurs brutes d'un champ Decimal ou Currency, à l'échelle que le champ déclare.

    En `Decimal`, valeur par valeur : le SUM du SQL passe par un double sous SQLite. Chaque valeur stockée se lit exactement (chaîne
    canonique) ; le total sort à l'échelle que le champ déclare AUJOURD'HUI (`quantize`, pas `canonical`, qui lèverait pour une valeur
    écrite quand le champ avait plus de décimales). Dans un contexte LARGE : le contexte par défaut arrondit à 28 chiffres significatifs,
    et une valeur fait déjà 18 chiffres (`decimals.MAX_DIGITS`) — additionner beaucoup de grands montants y perdrait des unités en
    silence, alors que `sum` promet un total EXACT. `MAX_DIGITS` de valeur + 20 chiffres de marge couvrent 10^20 lignes."""
    with localcontext() as ctx:
        ctx.prec = MAX_DIGITS + 20
        total = sum((Decimal(v) for v in values if v is not None), Decimal(0))
        return total.quantize(Decimal(1).scaleb(-int(field.decimals or 0)))

def _exact_sums(pairs: Any, field: FieldDef) -> dict[Any, Decimal]:
    """La même somme exacte, une par clé, en un seul passage sur les paires (clé, valeur brute) de `Query.grouped_values`.

    Un total COURANT par clé, jamais la liste de ses valeurs : la lecture tient déjà toutes les paires en mémoire (comme `sum` tient
    toutes ses valeurs), une seconde copie par clé la doublerait. Même contexte large et même échelle que `_exact_sum` ; une clé dont
    aucun document ne porte de montant vaut 0 à l'échelle du champ."""
    unit = Decimal(1).scaleb(-int(field.decimals or 0))
    with localcontext() as ctx:
        ctx.prec = MAX_DIGITS + 20
        totals: dict[Any, Decimal] = {}
        for key, value in pairs:
            totals[key] = totals.get(key, Decimal(0)) + (Decimal(value) if value is not None else Decimal(0))
        return {key: total.quantize(unit) for key, total in totals.items()}

class _Readings:
    """`HookReadings` : ce qu'un hook LIT dans la transaction ouverte par le service, sans le droit d'y écrire.

    C'est la moitié lecture de `_Transaction`, dont elle est la base : `validate`, `before_save` et `before_insert` la reçoivent
    (`HookEvent.find` / `.sum`), les hooks transactionnels l'ont à travers leur `tx`. Une seule implémentation, donc les mêmes
    filtres typés, la même limite et le même périmètre système partout.
    """

    def __init__(self, service: DocumentService, ctx: RequestContext, q: Query, event: str) -> None:
        self._svc, self._ctx, self._q, self._event = service, ctx, q, event

    @cached_property
    def _system(self) -> RequestContext:
        """Les liens se vérifient comme le ferait le système : la cible doit exister, pas être lisible par celui qui soumet (un
        magasinier soumet une sortie sans avoir le droit de lire les articles). Construit à la première lecture : toute écriture
        passe par `_Readings`, même sans hook qui cherche quoi que ce soit."""
        return RequestContext.system(self._ctx.tenant_id, f"hook:{self._event}")

    @property
    def today(self) -> date:
        return self._svc._clock().astimezone(self._svc._timezone).date()

    async def get(self, doctype: str, name: str, *, lock: bool = False) -> dict[str, Any] | None:
        compiled = self._svc._doctype(doctype)
        if (source := self._svc._source(compiled)) is not None:
            found = await self._svc._peek(self._system, compiled, None, name, Scope.everything("read"), source)
            return self._svc._present(found) if found else None
        doc = await self._q.get(doctype, name, scope=Scope.everything("read"), lock=lock)
        return self._svc._present(doc) if doc else None

    def _searchable(self, doctype: str) -> CompiledDocType:
        compiled = self._svc._doctype(doctype)
        if self._svc._source(compiled) is not None:
            # Un type virtuel vit chez son plugin, pas dans cette transaction : ce qu'on y lirait ne serait pas « dans » la transaction.
            raise ValidationFailed(f"{compiled.definition.name} est un DocType virtuel : il ne se cherche pas dans une transaction", code="not_in_transaction")
        return compiled

    async def find(
        self, doctype: str, filters: Mapping[str, Any] | None = None, *, order_by: str = "name", descending: bool = False,
        limit: int = MAX_FIND, lock: bool = False,
    ) -> list[dict[str, Any]]:
        compiled = self._searchable(doctype)
        if not isinstance(limit, int) or isinstance(limit, bool) or not 1 <= limit <= MAX_FIND:
            raise ValidationFailed(f"limit doit être entre 1 et {MAX_FIND}")
        if order_by not in SYSTEM_SORTABLE and order_by not in compiled.definition.field_map:
            raise ValidationFailed(f"tri impossible sur {order_by!r}")
        if compiled.definition.field_map.get(order_by) is not None and compiled.definition.field_map[order_by].fieldtype == "Table":
            raise ValidationFailed(f"tri impossible sur {order_by!r} : un champ Table n'a pas d'ordre")
        # Les MÊMES filtres typés que la liste et les agrégats : un seul interprète, pas un second qui divergerait.
        coerced = aggregation.validate_filters(compiled, filters)
        docs = await self._q.find(
            compiled.definition, filters=coerced, order_by=order_by, descending=descending, limit=limit, scope=Scope.everything("read"), lock=lock,
        )
        return [self._svc._present(d) for d in docs]

    @overload
    async def sum(self, doctype: str, field: str, filters: Mapping[str, Any] | None = None, *, by: None = None) -> Decimal: ...
    @overload
    async def sum(self, doctype: str, field: str, filters: Mapping[str, Any] | None = None, *, by: str) -> dict[Any, Decimal]: ...
    async def sum(
        self, doctype: str, field: str, filters: Mapping[str, Any] | None = None, *, by: str | None = None,
    ) -> Decimal | dict[Any, Decimal]:
        compiled = self._searchable(doctype)
        target = _summable(compiled, field, by)
        coerced = aggregation.validate_filters(compiled, filters)
        if by is None:
            return _exact_sum(await self._q.field_values(compiled.definition, field, filters=coerced, scope=Scope.everything("read")), target)
        # UNE lecture pour toutes les clés : une somme par clé relirait tout le type autant de fois (le JSON n'est pas indexé) —
        # 440 lectures d'un grand livre de 40 000 écritures pour les comptes de gestion d'un plan SYSCOHADA, 20 s sous SQLite.
        return _exact_sums(await self._q.grouped_values(compiled.definition, field, by, filters=coerced, scope=Scope.everything("read")), target)

class _Transaction(_Readings):
    """`HookTransaction` : les écritures d'un hook transactionnel (`on_submit`, `on_cancel`…), dans la transaction ouverte par le service.

    Le service les a toutes sous la main (validation, liens, historique) : cette classe ne fait que les enchaîner dans l'ordre de
    `DocumentService._create` / `update`, sans permission (code de confiance). Le DocType écrit garde ses règles : ses hooks de confiance
    `validate`, `before_save` (et `before_insert` à la création) passent dans la transaction, `after_insert` / `after_save` après le commit,
    et `on_update_after_submit` quand on change un champ `allow_on_submit` d'un document soumis. Ses hooks `action:` (plugins sandboxés,
    hors transaction par construction) ne le peuvent pas : un tel type se refuse (`hook_not_supported`), plutôt que de s'écrire sans eux.

    Elle LIT par `_Readings`, dont elle hérite : `get`, `find` et `sum` sont les mêmes pour un hook qui écrit et pour un `before_save`.
    """

    def __init__(self, service: DocumentService, ctx: RequestContext, q: Query, event: str, *, depth: int = 0) -> None:
        super().__init__(service, ctx, q, event)
        self._depth = depth
        self.writes = _TxWrites()  # ce que le hook a écrit : les règles de notification et les hooks `after_*` le voient APRÈS le commit, jamais avant

    @property
    def written(self) -> list[DocEvent]:
        return self.writes.events

    async def create(self, doctype: str, data: Mapping[str, Any], *, name: str | None = None) -> dict[str, Any]:
        compiled = self._writable(doctype)
        series = compiled.definition.series
        owner_named = compiled.definition.naming == "owner"
        # Le nom que les hooks du type voient : celui qu'on impose, sinon aucun pour une série (il n'existe qu'à l'insertion), comme pour un client.
        naming = compiled.definition.naming
        templated = naming if isinstance(naming, NamingTemplate) and not name else None
        known = name or (self._ctx.owner_id if owner_named else None if (series or templated) else secrets.token_hex(6))
        clean = await self._prepare(compiled, self._svc._with_today(compiled, data), None, known)
        if templated is not None:  # composé une fois les hooks du type passés, comme pour un client
            known = await self._svc._templated_name(self._q, compiled, templated, clean, None)
        if known is None and series:
            now = self._svc._clock().astimezone(self._svc._timezone)
            known = series.render(now, await self._q.next_number(doctype, series.key(now)))
        doc = await self._q.insert(doctype, known or secrets.token_hex(6), clean)
        await self._done(compiled, doc, None, "create")
        return self._svc._present(doc)

    async def enqueue(self, job: str, payload: Mapping[str, Any] | None = None, *, key: str | None = None, delay: float = 0.0) -> dict[str, Any]:
        """Dépose une tâche de fond DANS cette transaction (traoreera/doctype#71) : elle existe si et seulement si le document est
        validé. Un courriel « après soumission » ne part donc jamais pour un document resté brouillon, et n'est jamais perdu si le
        processus meurt juste après le commit — c'est l'exécuteur, plus tard, qui le prend dans la base."""
        if self._svc.jobs is None:
            raise DoctypeError("jobs_unavailable", "Les tâches de fond ne sont pas disponibles sur cette installation", status=503)
        made = await self._svc.jobs.enqueue_in(self._q._session, self._ctx.tenant_id, job, payload, key=key, owner=self._ctx.owner_id, delay=delay)
        self.writes.jobs = True  # au commit : réveiller l'exécuteur plutôt que d'attendre son prochain tour
        return made

    async def ensure(self, doctype: str, name: str, data: Mapping[str, Any]) -> bool:
        compiled = self._writable(doctype)
        clean = await self._prepare(compiled, self._svc._with_today(compiled, data), None, name)
        if not await self._q.insert_if_absent(doctype, name, clean):
            return False
        doc = await self._q.get(doctype, name, scope=Scope.everything("read"))
        assert doc is not None  # insérée à l'instant, dans cette transaction
        await self._done(compiled, doc, None, "create")
        return True

    async def update(self, doctype: str, name: str, data: Mapping[str, Any], version: int) -> dict[str, Any]:
        compiled = self._writable(doctype)
        if not isinstance(version, int) or isinstance(version, bool) or version < 1:
            raise ValidationFailed("`version` (entier >= 1) est obligatoire pour une mise à jour", code="version_required")
        current = await self._q.get(doctype, name, scope=Scope.everything("read"))
        if current is None:
            raise NotFound("document_not_found", f"{doctype} {name!r} introuvable")
        # Soumis, un document ne laisse changer que ses champs `allow_on_submit` (le reste d'une facture est figé, son reste dû non) ; annulé, rien.
        after_submit = current.docstatus == SUBMITTED and bool(compiled.definition.editable_after_submit)
        if current.docstatus != DRAFT and not after_submit:
            raise DocumentLocked(f"{doctype} {name!r} est {STATUS_WORDS[current.docstatus]} : il n'est plus modifiable")
        clean = await self._prepare(compiled, data, current.data, name, frozen=after_submit)
        doc = await self._q.update(doctype, name, clean, version, scope=Scope.everything("write"), docstatus=current.docstatus)
        await self._done(compiled, doc, current.data, "update")
        if after_submit:
            self.writes.extend(
                await self._svc._tx_hooks(self._ctx, compiled, self._q, doc, "on_update_after_submit", old=current.data, depth=self._depth + 1)
            )
        return self._svc._present(doc)

    async def _done(self, compiled: CompiledDocType, doc: StoredDoc, old: Mapping[str, Any] | None, action: str) -> None:
        """Ce qui suit toute écriture : valeurs uniques, historique, et l'après-commit (règles de notification, hooks `after_*` du type)."""
        await self._unique(compiled, doc)
        await self._svc._record(self._q, self._ctx, compiled, doc, action, old, doc.data)
        self.writes.events.append(self._svc._doc_event(self._ctx, compiled, doc, action, old))
        self.writes.saved.append((compiled, doc, old))

    async def _unique(self, compiled: CompiledDocType, doc: StoredDoc) -> None:
        """Les valeurs `unique` d'un document écrit par un hook : une valeur déjà prise est un défaut du hook (500), comme tout document invalide écrit d'ici."""
        try:
            await self._svc._sync_unique(self._q, compiled, doc)
        except ValidationFailed as e:
            self._svc._log.error("hook wrote a duplicate", doctype=compiled.definition.name, errors=e.details)
            raise DoctypeError("hook_invalid_write", f"un hook a écrit un {compiled.definition.name} en double", status=500, details=e.details) from None

    async def _prepare(
        self, compiled: CompiledDocType, data: Mapping[str, Any], old: Mapping[str, Any] | None, name: str | None, *, frozen: bool = False,
    ) -> dict[str, Any]:
        """Schéma strict, hooks de confiance du type écrit, puis liens et fichiers ; le secret scellé à la fin. Un document invalide ici est un
        défaut du HOOK qui écrit, pas une saisie de l'utilisateur : 500, pas 422. Un REFUS d'un hook du type écrit (`DocumentValidationError`)
        reste ce qu'il est : il défait toute la transaction, comme ailleurs. `frozen` : un document soumis, dont seuls les champs `allow_on_submit`
        changent et qui ne relit plus ses liens (`fetch_from`), comme `DocumentService.update`."""
        def schema(d: Any, **_: Any) -> dict[str, Any]:
            return compiled.validate_data(dict(d))

        try:
            clean = schema(data)
            clean = await self._svc._trusted_phase(self._ctx, compiled, self._q, name, clean, old, schema)
            if frozen:
                self._svc._check_frozen(compiled, clean, old or {})  # après ses hooks : ni l'appelant ni un hook du type ne dégèle rien
            else:
                clean = await self._svc._fetched(self._system, self._q, compiled, clean, old)
            await self._svc._check_links(self._system, self._q, compiled, clean, old)
            await self._svc._check_files(self._q, compiled, clean, old)
        except DocumentValidationError:
            raise
        except ValidationFailed as e:
            self._svc._log.error("hook wrote an invalid document", doctype=compiled.definition.name, errors=e.details)
            raise DoctypeError(
                "hook_invalid_write", f"un hook a écrit un {compiled.definition.name} invalide", status=500, details=e.details
            ) from None
        return self._svc._seal(compiled, clean, old)

    def _writable(self, doctype: str) -> CompiledDocType:
        compiled = self._svc._doctype(doctype)
        if compiled.definition.source:
            raise DoctypeError(
                "hook_not_supported",
                f"{doctype} est un DocType virtuel (source externe) : un hook n'y écrit pas dans sa transaction, écrivez-le par l'API",
                status=500,
            )
        if any(ref.startswith("action:") for ref in compiled.definition.hooks.all_refs()):
            raise DoctypeError(
                "hook_not_supported",
                f"{doctype} déclare des hooks `action:` (plugins sandboxés, hors transaction) : un hook ne l'écrit pas dans sa transaction, écrivez-le par l'API",
                status=500,
            )
        self._svc._require_hooks(compiled)  # un hook du type écrit indisponible refuse l'écriture (503), jamais ne la laisse passer sans lui
        return compiled

class SystemReader:
    """Lecture SEULE des documents d'un tenant, en contexte système : ce que voit un plugin de confiance qui vérifie ou rapporte.

    Un contrôle (recalculer des soldes depuis le journal, comparer deux totaux) doit lire TOUS les documents du tenant, pas ceux
    qu'un utilisateur a le droit de voir. Le contexte système (D20) est fait pour cela : explicite, nommé par sa raison, et journalisé
    à chaque appel. Aucune écriture n'est exposée ici : un plugin qui doit écrire passe par un hook de transition (`HookTransaction`)
    ou par l'API avec l'identité d'un utilisateur.
    """

    def __init__(self, service: DocumentService, ctx: RequestContext) -> None:
        self._svc, self._ctx = service, ctx

    async def get(self, doctype: str, name: str) -> dict[str, Any]:
        return await self._svc.get(self._ctx, doctype, name)

    async def list(self, doctype: str, **kw: Any) -> dict[str, Any]:
        return await self._svc.list(self._ctx, doctype, **kw)

    async def find(self, doctype: str, filters: Mapping[str, Any] | None = None, **kw: Any) -> list[dict[str, Any]]:
        """Tout ce qui répond, en une passe (`DocumentService.find`)."""
        return await self._svc.find(self._ctx, doctype, filters, **kw)

    async def sum(self, doctype: str, field: str, filters: Mapping[str, Any] | None = None, *, by: str | None = None) -> Any:
        """La somme exacte, regroupée par `by` (`DocumentService.sum`)."""
        return await self._svc.sum(self._ctx, doctype, field, filters, by=by)

    async def history(self, doctype: str, name: str, **kw: Any) -> dict[str, Any]:
        return await self._svc.history(self._ctx, doctype, name, **kw)

    async def secret(self, doctype: str, name: str, field: str) -> str | None:
        """Le secret d'un champ `Password`, EN CLAIR (`None` s'il n'est pas posé) : la seule porte vers un secret, réservée au code de confiance, journalisée."""
        compiled = self._svc._doctype(doctype)
        async with self._svc._query(self._ctx) as q:
            stored = await q.get(doctype, name, scope=Scope.everything("read"))
        if stored is None:
            raise NotFound("document_not_found", f"{doctype} {name!r} introuvable")
        return self._svc.reveal_secret(self._ctx, compiled, stored.data, field)

class SystemReaders:
    """Le service exporté `doctype_documents` : `self.get_service("doctype_documents").system(tenant, "ma raison")`.

    Même confiance que `doctype_hooks` ou `doctype_registry` : n'importe quel plugin de confiance chargé dans le processus peut l'appeler
    (il pourrait de toute façon ouvrir la base lui-même). Le tenant est validé comme partout (`RequestContext.system`).
    """

    def __init__(self, service: DocumentService) -> None:
        self._svc = service

    def system(self, tenant_id: str, reason: str) -> SystemReader:
        return SystemReader(self._svc, RequestContext.system(tenant_id, reason))
