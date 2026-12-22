"""Le DocTypeDef et son analyse (process/architecture.md)."""


from __future__ import annotations

from typing import Annotated, Any, Literal

from pydantic import (
    BaseModel,
    ConfigDict,
    StrictBool,
    StringConstraints,
    ValidationError,
    ValidationInfo,
    model_validator,
)
from pydantic import Field as PydanticField

from xcore_doctype.features.dashboards import VIEW_NAMES, ViewsDef, check_views, default_dashboard
from xcore_doctype.core.errors import InvalidDefinition, said
from xcore_doctype.core.naming import SeriesPattern

from xcore_doctype.core.schema.blocks import (
    CreatedFrom,
    HooksDef,
    LayoutSection,
    NamingField,
    NamingSeries,
    NamingTemplate,
    check_layout,
    check_naming,
    check_rename,
    complete_layout,
)
from xcore_doctype.core.schema.field_rules import check_field_conditions, check_field_properties
from xcore_doctype.core.schema.fields import (
    AFTER_TRANSITION_HOOKS,
    AUTHENTICATED,
    CONVENTION,
    DEFAULT_MAX_VERSIONS,
    FILE_TYPES,
    FieldDef,
    MATCHABLE_TYPES,
    MAX_MAPPINGS,
    PARENT_PREFIX,
    RESERVED_GRANT_NAMESPACES,
    SUBMIT_ACTIONS,
    TODAY,
    TRANSITION_HOOKS,
)
from xcore_doctype.core.schema.index_def import MAX_INDEXES, IndexFields, check_indexes
from xcore_doctype.core.schema.permissions_def import GrantSpec, PermissionEntry, PermissionsDef, check_field_permissions, conventional_grant, slugify
from xcore_doctype.core.schema.workflow_def import WorkflowDef, WorkflowTransition, check_workflow, check_workflow_conditions
from .fields import _ACTIONS, _CONVENTION_LABEL, _DocTypeName, _FieldGrant, _Fieldname, _FIELDNAME_RE, _Grant, _Module, _PrincipalAttr  # noqa: F401
from .automations import AutomationSet, AutomationAssign, AutomationNotify, AutomationDef, check_automations, _automation_template_fields  # noqa: F401


# `match` est GELÉ. Il lit `principal["user"][attr]`, or xauth ne met que `email` et `tenant_id` dans `user`. Le bon
# mécanisme chez nous est le scope d'auth (`scope_type`/`scope_id`), qui exige une action listant les scope_id d'un
# utilisateur pour un grant (voir process/phase1.md §7). Le code reste en place et testé ; ce drapeau empêche seulement
# une définition de s'en servir tant qu'aucun backend ne peut l'alimenter. Les tests le lèvent explicitement.
MATCH_ENABLED = False


class DocTypeDef(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    schema_version: Literal[1]
    name: _DocTypeName
    label: str | None = None
    module: _Module | None = None
    # `hash` : identifiant aléatoire. `prompt` : l'utilisateur le choisit à la création. `{field: x}` : la valeur du champ `x`. `owner` : l'identifiant de celui qui crée (un document PAR utilisateur : son profil ; une seconde création est refusée,
    # 409). `{series: ...}` : numéro séquentiel par tenant, sans doublon ni trou (naming.py).
    # `{template: "{numero} - {societe.abbr}"}` : composé par le serveur depuis des champs (`NamingTemplate`).
    naming: Literal["hash", "owner", "prompt"] | NamingField | NamingSeries | NamingTemplate = "hash"
    # Renommer un document (`POST …/rename`) : son nom change et tous les Link qui le citent le suivent. Pas pour un nom qui n'est pas libre (`owner`, `field`, série).
    allow_rename: StrictBool = False
    # L'automate métier du document (process/programme.md §3.2) : des états, des transitions, et qui a le droit de les faire.
    # Il PILOTE `docstatus` au lieu de s'y ajouter : un document a un seul état. `/submit` et `/cancel` lui cèdent la place.
    workflow: WorkflowDef | None = None
    # Automatisations du dépôt (`automations:`) : règles post-commit dans un vocabulaire fermé (`set`, `assign`, `notify`), jamais du code.
    automations: Annotated[list[AutomationDef], PydanticField(max_length=100)] = PydanticField(default_factory=list)
    # DocType « enfant » : ses documents sont les LIGNES d'un champ Table d'un autre DocType (tableau JSON dans le parent).
    # Il n'a ni route, ni droits, ni hooks, ni nom propre : voir `_child_rules`.
    istable: StrictBool = False
    # Historique des créations, modifications et suppressions (versions.py). Désactivable pour un DocType très bavard.
    track_changes: StrictBool = True
    # Rétention d'historique : les N entrées les plus récentes survivent au document (au moins 1, au plus 1000), les plus vieilles sont
    # purgées dans la même transaction que l'écriture (pas d'entretien de nuit).
    max_versions: Annotated[int, PydanticField(ge=1, le=1000, strict=True)] = DEFAULT_MAX_VERSIONS
    # Document « soumettable » : brouillon (0) -> soumis (1) -> annulé (2). Un document soumis est figé : plus de modification
    # ni de suppression, on l'annule (et on l'amende : une copie en brouillon). Voir document.py (submit, cancel, amend).
    submittable: StrictBool = False
    # Annuler un document que cite encore un document SOUMIS est refusé (409 `document_cited`) : une facture payée ne s'annule pas tant que
    # son paiement tient. Sauf les types nommés ici — ses PROPRES écritures (grand livre, stock), que ses hooks `on_cancel` extournent et
    # qui, soumises elles aussi, la citent : sans cette liste, toute pièce comptabilisée serait inannulable. Vérifié au chargement.
    cancel_ignores: Annotated[list[Annotated[str, StringConstraints(min_length=1, max_length=140)]], PydanticField(max_length=50)] = PydanticField(default_factory=list)
    # Document UNIQUE (« Paramètres ») : un seul enregistrement par organisation, nommé comme son type. Il n'a ni liste, ni création, ni suppression :
    # le Desk l'ouvre directement, vide de valeurs tant qu'on ne l'a pas enregistré (ses défauts). Exemple : les réglages d'un module.
    single: StrictBool = False
    # Un réglage GLOBAL de l'application (pas celui d'un module) : il s'édite dans la rubrique « Général » des Paramètres, à côté des réglages de
    # base (`System Settings`, plugin `system`), au lieu d'avoir sa propre rubrique. C'est par là qu'un plugin ajoute un réglage global.
    settings_group: Literal["general"] | None = None
    # DocType VIRTUEL : ses documents ne sont pas dans la table générique mais chez une SOURCE enregistrée sous ce nom (`doctype_sources`, voir sources.py) :
    # les comptes, rôles et permissions d'xauth, par exemple. Il a liste, filtres, tri, recherche, liens, rapports et droits comme n'importe quel DocType ;
    # la source reste l'unique vérité (rien n'est copié). Voir `_source_rules` pour ce qu'il ne peut pas avoir.
    source: Annotated[str, StringConstraints(pattern=r"^[a-z][a-z0-9_.-]{0,62}$")] | None = None
    fields: list[FieldDef] = PydanticField(min_length=1)
    # Les lectures fréquentes de ce type, une liste ordonnée de champs par index : `[[compte, date], [piece]]` (index_def.py). Le moteur les
    # pose en base de lui-même ; ils changent le temps d'une réponse, jamais la réponse.
    indexes: Annotated[list[IndexFields], PydanticField(max_length=MAX_INDEXES)] = PydanticField(default_factory=list)
    layout: list[LayoutSection] | None = None  # absent : un seul bloc, les champs dans l'ordre
    title_field: _Fieldname | None = None  # champ qui désigne un document (liste, lien) ; défaut : son nom
    # Le champ Image qui sert de photo au document (profil, article) : l'avatar de la liste, de la fiche et des cartes.
    image_field: _Fieldname | None = None
    # Icône du type dans la barre latérale et les raccourcis : un nom PrimeIcons sans préfixe (`receipt` pour `pi pi-receipt`).
    icon: Annotated[str, StringConstraints(pattern=r"^[a-z0-9-]{1,40}$")] | None = None
    # Absent : convention `<module>:<doctype>:<action>` (voir `rules_for`). Sans `module` ni règle : personne, hors contexte système.
    permissions: PermissionsDef = PydanticField(default_factory=PermissionsDef)
    hooks: HooksDef = PydanticField(default_factory=HooksDef)
    # Les vues du type dans le Desk : la liste et le rapport existent toujours, le tableau de bord est généré ; on déclare ici le Kanban,
    # le Calendrier, le Gantt (ils exigent des champs précis) ou un tableau de bord à soi. Voir `dashboards.py`.
    views: ViewsDef | None = None
    # « Créer depuis » (process/mapper.md) : les types depuis lesquels CE type se préremplit. Le bouton s'affiche sur la source,
    # mais la déclaration vit ici. Une seule par source. Vérifié au CHARGEMENT (`registry._check_mappings`).
    created_from: Annotated[list[CreatedFrom], PydanticField(max_length=MAX_MAPPINGS)] | None = None

    @model_validator(mode="after")
    def _one_mapping_per_source(self) -> "DocTypeDef":
        sources = [m.source for m in self.created_from or []]
        if len(set(sources)) != len(sources):
            raise ValueError("created_from: deux déclarations pour la même source")
        if self.created_from and self.istable:
            raise ValueError("created_from: un DocType enfant ne se crée pas, il est une ligne de son parent")
        if self.created_from and self.single:
            raise ValueError("created_from: un document unique ne se crée pas depuis un autre")
        if self.created_from and self.source is not None:
            raise ValueError("created_from: un DocType virtuel n'est pas écrit par le moteur")
        return self

    @model_validator(mode="after")
    def _module_is_declarable(self) -> "DocTypeDef":
        if self.module in RESERVED_GRANT_NAMESPACES:
            raise ValueError(
                f"module {self.module!r} est un namespace réservé d'auth : les grants déduits ne pourraient pas être déclarés"
            )
        return self

    @model_validator(mode="after")
    def _unique_fieldnames(self) -> "DocTypeDef":
        seen: set[str] = set()
        for f in self.fields:
            if f.fieldname in seen:
                raise ValueError(f"fieldname dupliqué : {f.fieldname!r}")
            seen.add(f.fieldname)
        return self

    @model_validator(mode="after")
    def _child_rules(self) -> "DocTypeDef":
        """Un DocType enfant ne garde que des champs : tout ce qu'il ne pourrait pas appliquer est refusé, pas ignoré."""
        if not self.istable:
            return self
        refused = {
            "module": self.module is not None,
            "permissions": any(self.permissions.for_action(a) is not None for a in _ACTIONS),
            "hooks": bool(self.hooks.all_refs()),
            "automations": bool(self.automations),
            "layout": self.layout is not None,
            "title_field": self.title_field is not None,
            "image_field": self.image_field is not None,
            "icon": self.icon is not None,
            "naming": self.naming != "hash",
            "views": self.views is not None,
            "single": self.single,
        }
        refused["submittable"] = self.submittable
        bad = [k for k, v in refused.items() if v]
        if bad:
            raise ValueError(
                f"istable: {', '.join(bad)} n'a pas de sens pour un DocType enfant (ses lignes héritent des droits, "
                "des hooks et de la mise en page du parent)"
            )
        for f in self.fields:
            if f.fieldtype == "Table":
                raise ValueError(f"istable: {f.fieldname!r} est un champ Table, les tables imbriquées ne sont pas prises en charge")
            if f.fieldtype in FILE_TYPES:
                raise ValueError(f"istable: {f.fieldname!r} est un champ {f.fieldtype} : les fichiers ne sont pas pris en charge dans les lignes d'une table")
            if f.fieldname.startswith(PARENT_PREFIX):
                raise ValueError(f"istable: {f.fieldname}: le préfixe `{PARENT_PREFIX}` est réservé aux conditions qui lisent le document parent")
            if f.default == TODAY:
                raise ValueError(f"istable: {f.fieldname}: le défaut `today` n'est pas pris en charge dans les lignes")
        return self

    @model_validator(mode="after")
    def _single_rules(self) -> "DocTypeDef":
        """Un document unique n'a ni numérotation, ni état soumis, ni liste : ce qui n'aurait aucun sens est refusé, pas ignoré."""
        if self.settings_group is not None and not self.single:
            raise ValueError("settings_group: seul un document unique (`single: true`) est un réglage")
        if not self.single:
            return self
        if self.permissions.restore is not None:
            raise ValueError("single: un document unique ne se supprime pas, `permissions.restore` n'a pas de sens")
        if self.submittable:
            raise ValueError("single: un document unique n'est pas `submittable` (il n'y en a qu'un, on le modifie)")
        if self.naming != "hash":
            raise ValueError("single: un document unique est nommé comme son type : `naming` n'a pas de sens")
        if self.views is not None and (self.views.kanban or self.views.calendar or self.views.gantt or self.views.tree):
            raise ValueError("single: un seul document, pas de Kanban, de calendrier, de Gantt ni d'arbre")
        return self

    @model_validator(mode="after")
    def _property_rules(self, info: ValidationInfo) -> "DocTypeDef":
        """Les propriétés de champ et de DocType ajoutées au palier 70 % : ce qu'elles exigent de leur voisinage, vérifié au chargement (jamais découvert à la première saisie).

        Une famille de règles par module ; l'ORDRE des appels compte, la première règle violée est le message que lit l'auteur du YAML."""
        check_field_properties(self)
        check_workflow(self)
        check_automations(self, stored=bool((info.context or {}).get("stored")))
        if "max_versions" in self.model_fields_set and not self.track_changes:
            raise ValueError("max_versions: exige `track_changes: true` (sans historique, rien à purger)")
        check_naming(self)
        check_rename(self)
        check_indexes(self)
        return self

    @model_validator(mode="after")
    def _source_rules(self) -> "DocTypeDef":
        """Un DocType virtuel n'a ni numérotation, ni état soumis, ni hook, ni historique, ni fichier : ce que le moteur ne saurait pas appliquer à un
        document qu'il ne stocke pas est refusé, pas ignoré. (Les noms viennent de la source, ses tables de lignes restent dans le document.)"""
        if self.source is None:
            return self
        refused = {
            "single": self.single,
            "permissions.restore": self.permissions.restore is not None,
            "istable": self.istable,
            "submittable": self.submittable,
            "naming": self.naming != "hash",
            "hooks": bool(self.hooks.all_refs()),
            "automations": bool(self.automations),
            "settings_group": self.settings_group is not None,
            "track_changes": self.track_changes is True and "track_changes" in self.model_fields_set,
            "max_versions": "max_versions" in self.model_fields_set,
        }
        bad = [k for k, v in refused.items() if v]
        if bad:
            raise ValueError(f"source: {', '.join(bad)} n'a de sens pour un DocType virtuel (le moteur ne stocke pas ses documents)")
        for f in self.fields:
            if f.fieldtype in FILE_TYPES:
                raise ValueError(f"source: {f.fieldname!r} est un champ {f.fieldtype} : pas de fichier dans un DocType virtuel")
            if f.fieldtype == "Password":
                raise ValueError(f"source: {f.fieldname!r} est un Password : la source garde ses propres secrets")
            if f.default == TODAY:
                raise ValueError(f"source: {f.fieldname}: le défaut `today` n'est pas pris en charge dans un DocType virtuel")
            if f.target_status is not None:
                raise ValueError(f"source: {f.fieldname}.target_status : un DocType virtuel n'a pas d'état que le moteur pourrait juger")
        return self

    @model_validator(mode="after")
    def _submittable_rules(self) -> "DocTypeDef":
        """Ce qui n'a de sens que pour un DocType soumettable est refusé ailleurs, et inversement ce que l'état figé exige."""
        if self.submittable:
            if not self.track_changes:
                # Qui a soumis, qui a annulé : la trace est ce qui rend un document figé opposable. Pas de DocType soumettable sans.
                raise ValueError("submittable: exige `track_changes: true` (l'historique garde qui a soumis et annulé)")
            return self
        stray = [a for a in SUBMIT_ACTIONS if self.permissions.for_action(a) is not None]
        stray += [e for e in TRANSITION_HOOKS + AFTER_TRANSITION_HOOKS if self.hooks.for_event(e)]
        stray += ["cancel_ignores"] if self.cancel_ignores else []
        if stray:
            raise ValueError(f"{', '.join(stray)} n'a de sens que pour un DocType `submittable: true`")
        return self

    @model_validator(mode="after")
    def _check_conditions_and_layout(self) -> "DocTypeDef":
        check_field_conditions(self)
        check_workflow_conditions(self)
        if self.title_field is not None:
            target = next((f for f in self.fields if f.fieldname == self.title_field), None)
            if target is None:
                raise ValueError(f"title_field: champ inconnu {self.title_field!r}")
            if target.fieldtype not in MATCHABLE_TYPES:
                raise ValueError(f"title_field: {target.fieldname!r} ({target.fieldtype}) doit être textuel")
        if self.image_field is not None:
            image = next((f for f in self.fields if f.fieldname == self.image_field), None)
            if image is None:
                raise ValueError(f"image_field: champ inconnu {self.image_field!r}")
            if image.fieldtype != "Image":
                raise ValueError(f"image_field: {image.fieldname!r} est un {image.fieldtype}, il faut une Image")
        check_layout(self)
        return self

    @model_validator(mode="after")
    def _field_permission_rules(self) -> "DocTypeDef":
        check_field_permissions(self)
        return self

    @model_validator(mode="after")
    def _check_views(self) -> "DocTypeDef":
        check_views(self)
        return self

    def available_views(self) -> list[str]:
        """Les vues que le Desk propose pour ce type, dans l'ordre du sélecteur."""
        v = self.views
        declared = {
            "kanban": v.kanban if v else None,
            "calendar": v.calendar if v else None,
            "gantt": v.gantt if v else None,
            "tree": v.tree if v else None,
            "matrix": v.matrix if v else None,
            "gallery": self.image_field if not self.single else None,
        }
        return [name for name in VIEW_NAMES if name in ("list", "report", "dashboard") or declared.get(name) is not None]

    def effective_views(self) -> dict[str, Any]:
        """Ce que `/meta` envoie : les vues disponibles, celle qui s'ouvre d'abord, la configuration de chacune et le tableau de bord
        (celui du type, ou le généré). Les blocs du tableau de bord citent toujours leur `doctype`, comme ceux d'un espace."""
        v = self.views or ViewsDef()
        out: dict[str, Any] = {"available": self.available_views(), "default": v.default}
        if v.kanban is not None:
            cards = v.kanban.card_fields or [n for n in self.list_columns() if n != v.kanban.field][:3]
            out["kanban"] = {"field": v.kanban.field, "card_fields": cards}
        if v.calendar is not None:
            out["calendar"] = v.calendar.model_dump(mode="json", exclude_none=True)
        if v.gantt is not None:
            out["gantt"] = v.gantt.model_dump(mode="json", exclude_none=True)
        if v.tree is not None:
            out["tree"] = {"parent": v.tree.parent}
        if v.matrix is not None:
            out["matrix"] = v.matrix.model_dump(mode="json", exclude_none=True)
        blocks = [b.model_dump(mode="json", exclude_none=True) for b in v.dashboard] if v.dashboard else default_dashboard(self)
        out["dashboard"] = [{**b, "doctype": self.name} if b["type"] in ("number_card", "chart") else b for b in blocks]
        return out

    @model_validator(mode="after")
    def _check_permissions(self) -> "DocTypeDef":
        by_name = {f.fieldname: f for f in self.fields}
        for action in _ACTIONS:
            for entry in self.permissions.for_action(action) or []:
                if entry.match is None:
                    continue
                if entry.match.provider is None and not MATCH_ENABLED:
                    raise ValueError(
                        "permissions: `match` est gelé (aucun backend d'auth ne fournit d'attribut ou de scope par "
                        "utilisateur) ; utilisez `if_owner`, voir process/phase1.md §7"
                    )
                target = by_name.get(entry.match.field)
                if target is None:
                    raise ValueError(f"permissions: match sur un champ inconnu {entry.match.field!r}")
                if target.fieldtype not in MATCHABLE_TYPES:
                    raise ValueError(
                        f"permissions: match sur {target.fieldname!r} ({target.fieldtype}) impossible, "
                        f"types acceptés : {', '.join(MATCHABLE_TYPES)}"
                    )
        self.grant_specs()  # métadonnées contradictoires pour un même grant : refusées dès le chargement
        return self

    def effective_layout(self) -> list[dict[str, Any]]:
        """Le formulaire tel que le Desk l'affiche : les sections déclarées, puis les champs non placés dans un dernier bloc
        (ajouter un champ ne le cache donc jamais en silence ; pour le cacher, `hidden: true`). Sur une fiche à onglets, ce bloc ferme le
        PREMIER onglet, celui qui s'ouvre : un champ oublié par la disposition reste sous les yeux, pas au fond d'un onglet."""
        sections = [
            {**({"tab": s.tab} if s.tab is not None else {}),
             "section": s.section, "collapsible": s.collapsible, "collapsed": s.collapsed, "columns": [list(c) for c in s.columns]}
            for s in (self.layout or [])
        ]
        return complete_layout(sections, [f.fieldname for f in self.fields if not f.hidden])

    def list_columns(self) -> list[str]:
        """Colonnes de la liste : les champs `in_list_view`, sinon les quatre premiers champs visibles (jamais une table)."""
        visible = [f for f in self.fields if not f.hidden and f.fieldtype != "Table"]
        flagged = [f.fieldname for f in visible if f.in_list_view]
        return flagged or [f.fieldname for f in visible[:4]]

    def rules_for(self, action: str) -> tuple[PermissionEntry, ...]:
        """Les entrées qui ouvrent `action` : celles de `permissions`, sinon la convention (si `module`), sinon aucune."""
        if action in SUBMIT_ACTIONS and not self.submittable:
            return ()  # pas de grant `submit`/`cancel` pour un DocType qui ne se soumet pas : rien à déclarer à auth
        explicit = self.permissions.for_action(action)
        if explicit is not None:
            return tuple(explicit)
        if action == "restore":
            if self.single or self.istable or self.source is not None:
                return ()  # ni corbeille ni restauration : `/meta` ne doit pas l'annoncer
            return self.rules_for("create")  # restaurer est une création, tant qu'un droit à part n'est pas déclaré (#95)
        if self.module is None:
            return ()
        return (PermissionEntry(grant=conventional_grant(self.module, self.name, action)),)

    def grant_specs(self) -> dict[str, GrantSpec]:
        """Tous les grants cités par ce DocType (déduits ou explicites), prêts pour `rbac.declare`."""
        label, slug = self.label or self.name, slugify(self.name)
        explicit: dict[str, dict[str, Any]] = {}
        defaults: dict[str, str] = {}
        for action in _ACTIONS:
            for e in self.rules_for(action):
                if e.grant == AUTHENTICATED:
                    continue  # pas un grant d'auth : rien à déclarer
                mine = explicit.setdefault(e.grant, {})
                for key, value in (("description", e.description), ("tenant_grantable", e.tenant_grantable)):
                    if value is None:
                        continue
                    if key in mine and mine[key] != value:
                        raise ValueError(f"permissions: {e.grant!r} a un {key} contradictoire ({mine[key]!r} / {value!r})")
                    mine[key] = value
                if e.grant not in defaults:
                    conventional = self.module is not None and e.grant == conventional_grant(self.module, self.name, action)
                    defaults[e.grant] = (
                        _CONVENTION_LABEL[CONVENTION[action]].format(label=label) if conventional else f"{label} : {e.grant}"
                    )
        # Les transitions du workflow ouvrent leurs propres grants : sans eux, auth ne les connaît pas et personne ne peut
        # jamais faire passer un document d'un état à l'autre. Un grant par transition dit exactement qui fait quoi.
        for t in self.workflow.transitions if self.workflow is not None else ():
            grant = self.transition_grant(t)
            if grant is None:
                continue
            defaults.setdefault(grant, f"{t.action} {label}")
            mine = explicit.setdefault(grant, {})  # tout nom de `defaults` doit aussi exister ici (voir la construction ci-dessous)
            if t.description is not None:
                mine.setdefault("description", t.description)
        # Les droits PAR CHAMP ouvrent aussi leurs grants : sans déclaration, auth ne les connaît pas et le champ resterait fermé à tous.
        for f in self.fields:
            for action, verb in (("read", "lire"), ("write", "modifier")):
                for e in (getattr(f.permissions, action) or []) if f.permissions is not None else []:
                    defaults.setdefault(e.grant, f"{label} : {verb} « {f.label or f.fieldname} »")
                    mine = explicit.setdefault(e.grant, {})
                    for key, value in (("description", e.description), ("tenant_grantable", e.tenant_grantable)):
                        if value is None:
                            continue
                        if key in mine and mine[key] != value:
                            raise ValueError(f"permissions: {e.grant!r} a un {key} contradictoire ({mine[key]!r} / {value!r})")
                        mine[key] = value
        return {
            name: GrantSpec(
                name=name,
                description=explicit[name].get("description", defaults[name]),
                group=f"{name.split(':', 1)[0]}-{slug}",
                tenant_grantable=explicit[name].get("tenant_grantable", True),
            )
            for name in sorted(defaults)
        }

    def transition_grant(self, t: "WorkflowTransition") -> str | None:
        """Le grant qui ouvre cette transition : celui que le YAML nomme, sinon la convention `<module>:<doctype>:workflow_<action>`."""
        if t.grant is not None:
            return t.grant
        if self.module is None:
            return None
        return f"{self.module}:{slugify(self.name)}:workflow_{slugify(t.action)}"

    @property
    def unique_fields(self) -> tuple[str, ...]:
        """Les champs `unique: true` : une valeur ne se retrouve jamais sur deux documents de l'organisation (voir `Query.sync_unique`)."""
        return tuple(f.fieldname for f in self.fields if f.unique)

    @property
    def editable_after_submit(self) -> tuple[str, ...]:
        """Les champs `allow_on_submit` : ce qu'un document soumis laisse modifier."""
        return tuple(f.fieldname for f in self.fields if f.allow_on_submit)

    @property
    def secret_fields(self) -> tuple[str, ...]:
        """Les champs `Password` : chiffrés au repos, jamais renvoyés (voir sealing.py)."""
        return tuple(f.fieldname for f in self.fields if f.fieldtype == "Password")

    @property
    def series(self) -> SeriesPattern | None:
        return SeriesPattern.parse(self.naming.series) if isinstance(self.naming, NamingSeries) else None

    @property
    def naming_fields(self) -> frozenset[str]:
        """Les champs du document dont son NOM est tiré (`naming: {field}` ou `{template}`) : figés une fois le document créé."""
        if isinstance(self.naming, NamingField):
            return frozenset({self.naming.field})
        if isinstance(self.naming, NamingTemplate):
            return frozenset(first for first, _ in self.naming.tokens)
        return frozenset()

    @property
    def guarded_fields(self) -> tuple[FieldDef, ...]:
        """Les champs qui portent des droits propres (`permissions`) : vide pour un DocType d'avant, qui ne paie donc rien."""
        return tuple(f for f in self.fields if f.permissions is not None)

    @property
    def field_map(self) -> dict[str, FieldDef]:
        return {f.fieldname: f for f in self.fields}


def parse_definition(raw: Any, *, source: str = "<définition>", stored: bool = False) -> DocTypeDef:
    """Valide une définition brute (dict issu de YAML/JSON) ou lève `InvalidDefinition`.

    `stored` : elle a déjà été acceptée et vit dans la base d'une organisation (voir `check_automations`)."""
    if not isinstance(raw, dict):
        raise InvalidDefinition(f"{source}: la définition doit être un objet")
    try:
        return DocTypeDef.model_validate(raw, context={"stored": stored})
    except ValidationError as e:
        lines = []
        for err in e.errors(include_url=False, include_input=False):
            where = ".".join(str(p) for p in err["loc"]) or "(racine)"
            lines.append(f"  - {where}: {said(err)}")
        raise InvalidDefinition(f"{source}: définition invalide\n" + "\n".join(lines)) from e
