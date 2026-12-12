"""Valeurs et droits de champ : défauts, scellement des Password, unicité, historique."""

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
from .common import _sealed  # noqa: F401


class _Values:

    # ── Interne ───────────────────────────────────────────────
    def _with_today(self, compiled: CompiledDocType, data: Any) -> Any:
        """Pose la date du jour dans les champs Date dont le défaut est `today` ET que le payload n'a pas renseignés.

        Côté serveur (et non dans le modèle) : la date dépend du jour de la création et du fuseau de l'organisation, pas de la définition.
        Un payload qui n'est pas un objet est laissé tel quel : la validation le refusera avec son message.
        """
        if not isinstance(data, dict):
            return data
        # Un champ OBLIGATOIRE qui a un défaut le reçoit ici, à la création, quand le payload ne dit rien (traoreera/doctype#69) : le
        # modèle ne le pose pas lui-même, pour qu'une mise à jour qui l'oublie soit refusée au lieu de le remettre à son défaut.
        fixed = {k: v for k, v in required_defaults(compiled.definition).items() if k not in data}
        dates = [f.fieldname for f in compiled.definition.fields if f.fieldtype == "Date" and f.default == TODAY]
        instants = [f.fieldname for f in compiled.definition.fields if f.fieldtype == "Datetime" and f.default == fieldtypes.NOW]
        if not (dates or instants):
            return {**fixed, **data} if fixed else data
        today = self._clock().astimezone(self._timezone).date().isoformat()
        now = fieldtypes.format_instant(self._clock())  # un Datetime est TOUJOURS en UTC
        return {**fixed, **{k: today for k in dates if k not in data}, **{k: now for k in instants if k not in data}, **data}

    def _with_defaults(self, compiled: CompiledDocType, data: Any, rules: FormRules, *, prefill: bool = False) -> Any:
        """Pose les défauts de l'habillage de l'organisation (`rules.defaults`) dans les champs que le payload ne renseigne pas : à la CRÉATION
        seulement, AVANT ceux du YAML (que le modèle ou `_with_today` posent ensuite, sur ce qui reste absent). `today` / `now` se résolvent ici,
        dans le fuseau de l'organisation pour une date, comme ceux du YAML.

        Jamais sur un champ obligatoire du YAML : celui de l'organisation le rendrait facultatif pour elle, ce qu'un habillage ne peut pas
        faire (il ne fait que resserrer). Il n'y est qu'un PRÉ-REMPLISSAGE du Desk (`/meta`), et du document unique pas encore enregistré
        (`prefill`), que le Desk renvoie tel quel. Le défaut du YAML, lui, est posé par le serveur à la création (`_with_today`)."""
        if not rules.defaults or not isinstance(data, dict):
            return data
        fields = compiled.definition.field_map
        out: dict[str, Any] = {}
        for name, value in rules.defaults.items():
            if name in data or name not in fields:
                continue
            if not prefill and fields[name].required and fields[name].depends_on is None:
                continue
            kind = fields[name].fieldtype
            if kind == "Date" and value == TODAY:
                value = self._clock().astimezone(self._timezone).date().isoformat()
            elif kind == "Datetime" and value == fieldtypes.NOW:
                value = fieldtypes.format_instant(self._clock())
            out[name] = value
        return {**out, **data}

    async def _tenant_view(self, ctx: RequestContext, compiled: CompiledDocType) -> tuple[CompiledDocType, FormRules]:
        """Le type tel que CETTE organisation le voit — ses champs ajoutés compris (§3.5) — et ce que son habillage resserre.

        Une seule lecture pour les deux : l'habillage porte les retouches d'écriture ET les champs ajoutés. Le type fusionné
        repasse par le schéma (`registry.with_custom_fields`), donc tout ce qui suit — validation stricte, conditions, historique,
        hooks — travaille sur une définition ordinaire et ignore qu'un champ vient d'une organisation.
        """
        async with self._query(ctx) as q:
            found = await q.get_override(KIND_FORM, compiled.definition.name)
        config = (found or {}).get("config")
        merged = self._registry.with_custom_fields(compiled.definition.name, (config or {}).get("added") or [], (config or {}).get("options") or {})
        return merged, form_rules(merged, config)

    async def _form_rules(self, ctx: RequestContext, compiled: CompiledDocType) -> FormRules:
        """Ce que l'habillage de formulaire de l'ORGANISATION resserre à l'écriture (`overrides.form_rules`) : lu à chaque écriture d'un client,
        jamais gardé en mémoire (un autre processus peut l'avoir changé). Un DocType sans habillage n'a pas de règle."""
        async with self._query(ctx) as q:
            found = await q.get_override(KIND_FORM, compiled.definition.name)
        return form_rules(compiled, (found or {}).get("config"))

    def _submittable(self, name: str) -> CompiledDocType:
        compiled = self._doctype(name)
        if not compiled.definition.submittable:
            raise ValidationFailed(f"{name} n'est pas un DocType soumettable", code="not_submittable")
        return compiled

    def _doctype(self, name: str) -> CompiledDocType:
        """Un DocType atteignable depuis l'API. Un DocType enfant (`istable`) n'existe que dans son parent : il répond
        exactement comme un DocType inconnu, sans révéler qu'il existe."""
        compiled = self._registry.get(name)
        if compiled.definition.istable:
            raise NotFound("doctype_not_found", f"DocType inconnu : {name!r}")
        return compiled

    def _enter(self, ctx: RequestContext, op: str, doctype: str | None = None, name: str | None = None) -> None:
        ctx.require_identity()
        if ctx.is_system:
            # D20 : un contexte système est explicite et journalisé.
            self._log.info(
                "system context operation",
                op=op,
                tenant=ctx.tenant_id,
                reason=ctx.reason,
                doctype=doctype,
                name=name,
            )


    # ── Propriétés de champ (palier 70 %, phase H2) ───────────────────────
    @staticmethod
    def _check_frozen(compiled: CompiledDocType, clean: Mapping[str, Any], old: Mapping[str, Any]) -> None:
        """Un document SOUMIS ne laisse changer que ses champs `allow_on_submit` : tout autre champ doit être resté tel qu'il était. Un secret renvoyé
        masqué est resté tel qu'il était (`sealing.kept` : `_seal`, plus loin, remet le secret enregistré)."""
        allowed, secrets = set(compiled.definition.editable_after_submit), set(compiled.definition.secret_fields)
        errors = [
            {"field": f.fieldname, "msg": "Champ figé : le document est soumis", "type": "locked_after_submit"}
            for f in compiled.definition.fields
            if f.fieldname not in allowed
            and not same_value(f, clean.get(f.fieldname), old.get(f.fieldname), secret=f.fieldname in secrets)
        ]
        if errors:
            raise ValidationFailed(details=errors)

    async def _sync_unique(self, q: Query, compiled: CompiledDocType, doc: StoredDoc) -> None:
        """Réserve les valeurs `unique` du document (et libère celles qu'il a quittées). La base est juge : une valeur déjà prise ailleurs refuse l'écriture entière."""
        fields = compiled.definition.unique_fields
        if not fields:
            return
        wanted: dict[str, str] = {}
        errors = []
        for field in fields:
            value = doc.data.get(field)
            if value is None:
                continue
            text = str(value)
            if len(text) > MAX_UNIQUE_VALUE:
                errors.append({"field": field, "msg": f"Valeur trop longue pour être unique ({MAX_UNIQUE_VALUE} caractères au plus)", "type": "unique"})
            wanted[field] = text
        if errors:
            raise ValidationFailed(details=errors)
        try:
            await q.sync_unique(compiled.definition.name, doc.name, wanted)
        except UniqueViolation as e:
            raise ValidationFailed(
                details=[{"field": e.field, "msg": f"Cette valeur est déjà utilisée : {wanted[e.field]!r}", "type": "unique"}]
            ) from None

    async def _fetched(
        self, ctx: RequestContext, q: Query, compiled: CompiledDocType, clean: dict[str, Any], old: Mapping[str, Any] | None, finalize: Finalize | None = None,
    ) -> dict[str, Any]:
        """Remplit les champs `fetch_from` (`lien.champ`) depuis le document que le Link désigne, à CHAQUE écriture : la valeur envoyée par le client est écrasée.

        Le document visé se lit avec les droits de l'appelant. Introuvable ou illisible : la valeur déjà enregistrée reste si le lien n'a pas bougé (la
        copie existait avant), sinon le champ reste vide. Un lien changé vers un document illisible est refusé plus loin, par le contrôle des liens.
        """
        d = compiled.definition
        has_rows = any(f.fieldtype == "Table" and any(cf.fetch_from for cf in compiled.children[str(f.options)].fields) for f in d.fields)
        # Les champs CALCULÉS (`compute:`) sont écrits ici aussi, et après les copies : un calcul peut lire une
        # valeur que `fetch_from` vient de poser (`amount = qty * rate` où `rate` est copié de l'article). Les
        # deux mécanismes partagent donc leurs points d'appel — c'est structurel, pas à retenir.
        computes = compute.has_computes(d, compiled.children_by_field.get)
        if not has_rows and not computes and not any(f.fetch_from for f in d.fields):
            return clean
        cache: dict[tuple[str, str], StoredDoc | None] = {}

        async def target(link: FieldDef, value: str) -> StoredDoc | None:
            key = (str(link.options), value)
            if key not in cache:
                tcompiled = self._registry.get(str(link.options))
                tscope = scope_for(tcompiled.definition, ctx, "read")
                cache[key] = await self._peek(ctx, tcompiled, q, value, tscope) if tscope.granted else None
            return cache[key]

        async def fill(container: dict[str, Any], fields: Sequence[FieldDef], before: Mapping[str, Any] | None) -> None:
            by_name = {f.fieldname: f for f in fields}
            for f in fields:
                if f.fetch_from is None:
                    continue
                link_name, _, source = f.fetch_from.partition(".")
                link_value = container.get(link_name)
                found = await target(by_name[link_name], link_value) if link_value is not None else None
                if found is not None:
                    value = found.data.get(source)
                elif before is not None and link_value is not None and before.get(link_name) == link_value:
                    value = before.get(f.fieldname)  # le document visé n'est plus lisible, la copie d'avant demeure
                else:
                    value = None
                if value is None:
                    container.pop(f.fieldname, None)
                else:
                    container[f.fieldname] = value

        out = dict(clean)
        await fill(out, d.fields, old)
        for f in d.fields:
            if f.fieldtype != "Table" or not out.get(f.fieldname):
                continue
            child = compiled.children[str(f.options)]
            if not any(cf.fetch_from for cf in child.fields):
                continue
            previous = (old or {}).get(f.fieldname) or []
            rows = []
            for i, row in enumerate(out[f.fieldname]):
                row = dict(row)
                await fill(row, child.fields, previous[i] if i < len(previous) else None)
                rows.append(row)
            out[f.fieldname] = rows
        if computes:
            out = compute.apply_computes(d, compiled.children_by_field.get, out)
        if out == clean:
            return clean
        if finalize is not None:
            try:
                return finalize(out)
            except ValidationFailed as e:  # une copie refusée par le champ qui la reçoit : défaut de la définition, pas une saisie
                self._log.error("server-written field is invalid", doctype=d.name, errors=e.details)
                raise DoctypeError(
                    "computed_field_invalid", f"un champ rempli par le serveur (fetch_from ou compute) de {d.name} est invalide", status=500, details=e.details
                ) from None
        return out


    # ── Secrets (champs Password : sealing.py) ────────────────
    def _present(self, doc: StoredDoc, ctx: RequestContext | None = None) -> dict[str, Any]:
        """Un document tel que l'API le rend : un secret posé s'y lit `********`, jamais en clair ni chiffré.

        `ctx` : celui à qui on RÉPOND. Les champs qu'il ne lit pas (droits par champ, `permissions.field_access`) quittent `data` ici,
        à la seule sortie des documents : fiche, liste, résultat d'une écriture, et tout ce qui passe par `get`/`list` (impression,
        import, lot, titres de liens). Sans `ctx` : un hook de confiance relit le document, il voit tout.

        Une valeur CHIFFRÉE est masquée même si son champ n'est plus dans la définition (le champ Password d'une extension dont le plugin
        est parti, D26) : la lecture est tolérante aux clés inconnues, elle ne doit pas l'être pour un secret.
        """
        out = doc.as_dict()
        definition = self._registry.get(doc.doctype).definition
        out["data"] = self._masked(definition.secret_fields, doc.data)
        if ctx is not None and (access := field_access(definition, ctx)).hidden:
            out["data"] = access.readable(out["data"])
        return out

    def _access(self, ctx: RequestContext, compiled: CompiledDocType) -> FieldAccess:
        """Ce que les droits par champ ferment à cet appelant sur ce type (rien pour un type sans champ réservé, ni en contexte système)."""
        return field_access(compiled.definition, ctx)

    def _guard_fields(self, access: FieldAccess, compiled: CompiledDocType, data: Any, old: Mapping[str, Any] | None) -> Any:
        """L'entrée d'un CLIENT, avant validation : un champ qu'il ne LIT pas ne s'envoie pas — même avec la bonne valeur, sinon le
        refus ou l'acceptation dirait laquelle c'est —, et le serveur y remet ce qui est enregistré (une mise à jour REMPLACE `data` :
        sans cela, enregistrer la fiche effacerait ce qu'il ne voit pas). `old` : le document avant (rien à la création)."""
        if not access.hidden or not isinstance(data, dict):
            return data
        if sent := sorted(access.hidden & set(data)):
            raise FieldNotWritable(sent)
        secrets_ = compiled.definition.secret_fields
        kept = {k: (MASK if k in secrets_ else v) for k, v in (old or {}).items() if k in access.hidden}  # un secret repart MASQUÉ : « inchangé » (`_seal`)
        return {**data, **kept}

    def _check_field_writes(
        self, access: FieldAccess, compiled: CompiledDocType, clean: Mapping[str, Any], base: Mapping[str, Any], *, sent: Any = None,
    ) -> None:
        """Après validation : un champ qu'il lit sans pouvoir l'écrire doit valoir ce qu'il valait (`base` : le document enregistré). La
        comparaison canonique de `read_only` (`builder.same_value`), et le même sort pour un champ que le serveur écrit (`compute`,
        `fetch_from`) : il n'est pas comparé. Une mise à jour remplace `data` : l'OMETTRE, c'est le vider, donc le changer.

        `sent` (la création) : seuls les champs que le client a ENVOYÉS se jugent, contre ce que le serveur aurait posé de lui-même
        (`base` : les défauts du YAML et de l'organisation) — ce qu'il n'envoie pas reçoit ces défauts, et ce n'est pas lui qui écrit."""
        if not access.read_only:
            return
        secrets_ = compiled.definition.secret_fields
        changed = [
            f.fieldname for f in compiled.definition.fields
            if f.fieldname in access.read_only and f.compute is None and f.fetch_from is None
            and (sent is None or (isinstance(sent, dict) and f.fieldname in sent))
            and not same_value(f, clean.get(f.fieldname), base.get(f.fieldname), secret=f.fieldname in secrets_)
        ]
        if changed:
            raise FieldNotWritable(changed)

    def _server_defaults(self, access: FieldAccess, compiled: CompiledDocType, data: Any, rules: FormRules) -> dict[str, Any]:
        """Ce que cette création contiendrait si l'appelant n'avait RIEN envoyé dans les champs qu'il ne peut pas écrire : les défauts
        de l'organisation puis du YAML. La base à laquelle `_check_field_writes` compare ce qu'il a envoyé."""
        without = {k: v for k, v in data.items() if k not in access.read_only} if isinstance(data, dict) else {}
        try:
            return compiled.model.model_validate(self._with_today(compiled, self._with_defaults(compiled, without, rules))).model_dump(mode="json", exclude_none=True)
        except ValueError:  # sans ces champs le modèle ne valide pas (l'un d'eux est exigé) : le serveur n'y pose rien de lui-même
            return {}

    @staticmethod
    def _masked(secret_fields: Sequence[str], data: Mapping[str, Any]) -> dict[str, Any]:
        return {k: (MASK if (k in secret_fields and v) or _sealed(v) else v) for k, v in data.items()}

    def _mask_data(self, compiled: CompiledDocType, data: Mapping[str, Any] | None) -> dict[str, Any] | None:
        """Ce qu'on montre à un code qui n'a pas à lire un secret (hook sandboxé, `old` d'un hook) : le document, secrets masqués."""
        if data is None:
            return None
        return self._masked(compiled.definition.secret_fields, data)

    @staticmethod
    def _check_sealed_lookalikes(compiled: CompiledDocType, data: Any, old: Mapping[str, Any] | None) -> None:
        """Un client n'écrit pas, dans un champ qui n'est pas un secret, une valeur qui commence par `enc:v1:` : c'est la forme d'un secret chiffré, que
        toute lecture masque (`_present`), et le formulaire ou « Détacher » renverrait `********` à sa place, qui l'écraserait sans bruit. Une valeur
        déjà enregistrée telle quelle (écrite avant ce contrôle) reste permise : renvoyer le document n'est pas l'écrire de nouveau."""
        if not isinstance(data, dict):
            return  # le schéma dira ce qui ne va pas
        known, secrets = compiled.definition.field_map, set(compiled.definition.secret_fields)
        errors = [
            {"field": k, "msg": f"Une valeur ne peut pas commencer par « {SEALED_PREFIX} » : c'est la forme d'un secret chiffré", "type": "sealed_prefix"}
            for k, v in data.items()
            if k in known and k not in secrets and _sealed(v) and (old is None or old.get(k) != v)
        ]
        if errors:
            raise ValidationFailed(details=errors)

    def _seal(self, compiled: CompiledDocType, clean: dict[str, Any], old: Mapping[str, Any] | None) -> dict[str, Any]:
        """Avant l'écriture : `********` garde le secret enregistré, toute autre valeur est un NOUVEAU secret, chiffré. Sans clé, jamais de secret en clair."""
        fields = compiled.definition.secret_fields
        if not fields:
            return clean
        out = dict(clean)
        for field in fields:
            value = out.get(field)
            if value is None:
                continue
            if value == MASK:
                kept = (old or {}).get(field)
                if kept is None:
                    raise ValidationFailed(details=[{"field": field, "msg": "Aucun secret enregistré : saisissez-le", "type": "secret_placeholder"}])
                out[field] = kept
            elif not self._sealer.available:
                self._log.error("secret refused: no doctype.secret_key", doctype=compiled.definition.name, field=field)
                raise DoctypeError("secret_key_missing", "le chiffrement des secrets n'est pas configuré (doctype.secret_key)", status=503)
            else:
                out[field] = self._sealer.seal(value)
        return out

    def reveal_secret(self, ctx: RequestContext, compiled: CompiledDocType, stored: Mapping[str, Any], field: str) -> str | None:
        """Le secret EN CLAIR : réservé au contexte système (un plugin de confiance), journalisé à chaque lecture."""
        if not ctx.is_system:
            raise PermissionDenied()
        if field not in compiled.definition.secret_fields:
            raise ValidationFailed(f"{field!r} n'est pas un champ Password de {compiled.definition.name}")
        value = stored.get(field)
        if value is None:
            return None
        self._log.info("secret revealed", doctype=compiled.definition.name, field=field, reason=ctx.reason, tenant=ctx.tenant_id)
        try:
            return self._sealer.unseal(value)
        except ValueError as e:
            raise DoctypeError("secret_unreadable", str(e), status=500) from None


    # ── Contrôle rétroactif de l'unicité (D25) ────────────────
    async def check_unique(self, *, doctypes: Sequence[str] | None = None, tenant: str | None = None) -> list[dict[str, Any]]:
        """Les valeurs `unique` déjà en double : `[{doctype, tenant, field, value, names}]` (voir `integrity.py`).

        L'installation entière, ou les seuls types nommés. Rien n'est écrit ni corrigé : c'est un contrôle, pas un
        nettoyage. Sous RLS, le scan doit nommer l'organisation (la politique ne laisserait voir qu'elle sans cela).
        """
        targets: list[tuple[str, tuple[str, ...]]] = []
        for name in self._registry.names() if doctypes is None else doctypes:
            compiled = self._registry.get(name)
            fields = compiled.definition.unique_fields
            if fields and not compiled.definition.istable and compiled.definition.source is None:
                targets.append((compiled.definition.name, fields))
        out: list[dict[str, Any]] = []
        async with self._db.session() as session:
            if self._rls:
                if tenant is None:
                    raise DoctypeError("tenant_required", "RLS actif : nommez l'organisation (tenant) à contrôler", status=400)
                await bind_tenant(session, tenant)  # AVANT toute autre instruction, comme partout sous RLS
            for name, fields in sorted(targets):
                out.extend(await integrity.unique_conflicts(session, self._tables.documents, name, fields, tenant=tenant))
        return out

    async def ensure_unique_clean(self, compiled: CompiledDocType) -> None:
        """Avant d'ACTIVER un champ `unique` sur un type qui a déjà des documents : un double existant refuse le chargement.

        Rien n'est écrit ni corrigé : le message dit le champ et le nombre de documents, jamais les noms ni l'organisation
        (un chargement n'a pas d'appelant à qui les nommer). Sous RLS, le scan ne verrait qu'un tenant : prévenir faux
        serait pire que ne pas prévenir, on préfère ne pas prévenir du tout.
        """
        fields = compiled.definition.unique_fields
        if not fields or compiled.definition.source is not None:
            return
        if self._rls:
            self._log.warning("retroactive unique check skipped (RLS would hide other organisations)", doctype=compiled.definition.name)
            return
        async with self._db.session() as session:
            conflicts = await integrity.unique_conflicts(session, self._tables.documents, compiled.definition.name, fields)
        if conflicts:
            summary = ", ".join(f"{c['field']} ({len(c['names'])} documents)" for c in conflicts[:5])
            more = f" et {len(conflicts) - 5} autres" if len(conflicts) > 5 else ""
            raise InvalidDefinition(
                f"{compiled.definition.name}: `unique: true` rétroactif rencontre des valeurs déjà prises — "
                f"{summary}{more} : corrigez les données avant d'activer le champ"
            )

    async def purge_history(self, tenant: str, before: datetime, doctype: str | None = None) -> int:
        """L'historique du tenant plus vieux que `before` disparaît (action opérateur `ops.history.purge`, D24).

        La rétention par document (`max_versions`) ne purge qu'à l'écriture du document ; celle-ci atteint ce qu'aucune écriture ne
        revoit (un document qu'on n'écrit plus après une baisse de `max_versions`, un document supprimé), entrées de soumission et
        d'annulation comprises : c'est la décision de l'opérateur. `before` est un instant (naïf = UTC). Renvoie le nombre d'entrées supprimées.
        """
        ctx = RequestContext.system(tenant, "history purge")
        async with self._query(ctx) as q:
            return await q.purge_versions_before(before, doctype=doctype)

    def _finalizer(self, compiled: CompiledDocType, scope: Scope, owner: str, facts: Facts | None = None, name: str | None = None) -> Finalize:
        # `rules` : l'habillage de l'organisation (`_form_rules`), passé pour l'entrée d'un CLIENT seulement ; le résultat d'un hook en est exempt.
        # `facts` : restrictions et partage de l'appelant (`_facts`), chargés une fois avant l'écriture.
        def finalize(data: Any, *, old: Mapping[str, Any] | None = None, rules: FormRules | None = None) -> dict[str, Any]:
            clean = compiled.validate_data(data, old=old, rules=rules)
            self._check_written(scope, owner, clean, facts, name)
            return clean

        return finalize

    async def _record(
        self, q: Query, ctx: RequestContext, compiled: CompiledDocType, doc: StoredDoc, action: str,
        old: Mapping[str, Any] | None, new: Mapping[str, Any] | None,
    ) -> None:
        """Une entrée d'historique, dans la transaction du document : écrite et annulée avec lui.

        Une modification qui ne change rien (mêmes valeurs) n'en produit pas : l'historique ne garde que ce qui a bougé.
        """
        if not compiled.definition.track_changes:
            return
        changes = diff(old, new)
        for field_name, change in changes.items():
            # L'historique dit QU'un secret a changé, jamais sa valeur (ni claire ni chiffrée) : un champ Password de la définition, ou une
            # valeur chiffrée d'un champ qu'elle ne connaît plus (extension retirée).
            if field_name in compiled.definition.secret_fields or _sealed(change.get("old")) or _sealed(change.get("new")):
                changes[field_name] = {"old": MASK if change.get("old") else None, "new": MASK if change.get("new") else None}
        if not changes and action == "update":
            return
        who = ctx.user_id or f"system:{ctx.reason}"
        await q.add_version(
            compiled.definition.name, doc.name, version=doc.version, action=action, user=who, doc_owner=doc.owner, changes=changes
        )
        # Rétention (D24) : les `max_versions` entrées les plus récentes de la génération du document survivent, dans la MÊME transaction.
        await q.purge_versions(compiled.definition.name, doc.name, keep=compiled.definition.max_versions, ended=action == "delete")
