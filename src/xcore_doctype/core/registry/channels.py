"""Le canal d'un plugin : façade du registre côté plugin (process/architecture.md)."""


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

from .catalog import DocTypeRegistry  # noqa: F401
from .base import *  # noqa: F401,F403


class DocTypeChannel:
    """Ce que voient les AUTRES plugins du registre : le service exporté `doctype_registry`.

    Un plugin métier qui déclare `requires: [xcore-doctype]` y apporte son dossier de DocTypes, puis le retire à son départ :

        # dans on_load (AVANT de demander ses grants à `doctype_grants`, pour qu'ils les incluent)
        self.get_service("doctype_registry").load_dir(self.ctx.name, Path(__file__).parent.parent / "doctypes")
        # dans on_unload
        self.get_service("doctype_registry").unregister_owner(self.ctx.name)

    Le plugin passe SON nom (comme pour `doctype_hooks.register(owner=…)`) : tout DocType du dossier doit avoir `module: <ce nom>`.
    Les cibles de ses champs Link doivent déjà être chargées (les siennes, ou celles d'un plugin dont il dépend par `requires`) :
    xcore charge un plugin après ceux qu'il requiert, c'est ce qui donne l'ordre.
    Le registre n'est pas exposé : ni lecture des définitions compilées, ni retrait d'un DocType qu'on n'a pas apporté.
    """

    def __init__(
        self, registry: DocTypeRegistry, logger: Any = None, *, unique_check: Callable[[CompiledDocType], Awaitable[None]] | None = None,
        desk: DeskExtensions | None = None, translations: Translations | None = None, flows: "FlowCatalog | None" = None,
    ) -> None:
        self._registry, self._log, self._unique_check = registry, logger, unique_check
        from xcore_doctype.features.workflows.flownodes import FlowCatalog

        self._flows = flows if flows is not None else FlowCatalog()
        self._desk = desk if desk is not None else DeskExtensions()
        self._translations = translations if translations is not None else Translations()
        self._checks: set[asyncio.Task[None]] = set()  # les contrôles `unique` rétroactifs en cours (gardés : une tâche orpheline serait ramassée)

    def load_dir(self, owner: str, directory: str | Path, *, peers: bool = False) -> list[str]:
        """`peers=True` : les DocTypes de ce plugin citent ceux de modules FRÈRES qui peuvent se charger APRÈS lui (les modules d'un ERP se
        citent en cycle : accounts ↔ stock ↔ selling…, aucun ordre de `requires` n'existe). Une cible pas encore chargée n'est alors pas une
        faute : le type reste INCOMPLET — lisible, mais toute écriture refusée (503 `doctype_incomplete`) — jusqu'à l'arrivée du frère, où les
        contrôles qui dépendent de la cible se refont ; un parent dont la table enfant vient d'un frère attend, invisible, de pouvoir compiler.
        Sans `peers`, une cible inconnue échoue ici comme avant (les fautes de frappe se voient au chargement)."""
        names = self._registry.load_dir(Path(directory), owner=owner, peers=peers)
        # Tout ce que le dossier apporte doit pouvoir être lié : une cible de Link inconnue échoue ici, pas à la première saisie.
        try:
            self._registry.validate_links(names, allow_missing=peers)
        except InvalidDefinition:
            self._registry.unregister_owner(owner)
            raise
        names += self._welcome(names)
        if peers and (waiting := {n: m for n, m in self._registry.waiting().items() if self._registry.owner_waiting(n) == owner}):
            if self._log is not None:
                self._log.warning("doctypes waiting for a peer module", plugin=owner, waiting=waiting)
        if peers and (incomplete := {n: why for n in names if (why := self._registry.incomplete(n))}):
            if self._log is not None:
                self._log.warning("doctypes incomplete until their peer modules load", plugin=owner, incomplete=incomplete)
        if self._unique_check is not None:
            # Un champ rendu `unique` après coup ne s'active pas sur des documents déjà en double (D25). Le contrôle lit la base (asynchrone)
            # alors que `load_dir` est appelé sans `await` par les plugins : il part en tâche, et un double RETIRE les DocTypes du plugin
            # (fermé en cas de doute), avec une erreur au journal. Hors boucle (outil, test synchrone), il s'exécute sur place.
            pending = [c for c in (self._registry.get(n) for n in names) if c.definition.unique_fields and not c.definition.istable]
            if pending:
                check = self._check_unique(owner, pending)
                try:
                    task = asyncio.get_running_loop().create_task(check)
                except RuntimeError:
                    asyncio.run(check)
                else:
                    self._checks.add(task)
                    task.add_done_callback(self._checks.discard)
        if self._log is not None:
            self._log.info("doctypes registered by plugin", plugin=owner, doctypes=names)
        return names

    def _welcome(self, arrived: list[str]) -> list[str]:
        """Ce que l'arrivée de ces DocTypes débloque chez les autres : les parents qui attendaient l'une de ces tables s'enregistrent, et les
        types qui les citent refont leurs contrôles dépendant de la cible. Une faute révélée ainsi BRISE le type qui cite (écritures refusées,
        journalisé) au lieu de faire échouer le plugin qui arrive : il n'en répond pas. Rend les noms des parents enregistrés."""
        registered, failed = self._registry.settle()
        for name, why in failed.items():
            if self._log is not None:
                self._log.error("waiting doctype failed to compile when its peer arrived", doctype=name, reason=why)
        for name in sorted(set(registered) | set(self._registry.citing(arrived + registered))):
            problems = self._registry.link_problems(name)
            self._registry.mark_broken(name, problems)
            if problems and self._log is not None:
                self._log.error("doctype broken by a peer module's definition", doctype=name, problems=problems)
        return registered

    async def _check_unique(self, owner: str, compiled: list[CompiledDocType]) -> None:
        try:
            for c in compiled:
                await self._unique_check(c)  # type: ignore[misc]  # présent : seul appelant, sous `if self._unique_check`
        except InvalidDefinition as e:
            self._registry.unregister_owner(owner)
            if self._log is not None:
                self._log.error("doctypes withdrawn: retroactive unique check failed", plugin=owner, reason=str(e))

    async def settled(self) -> None:
        """Attendre la fin des contrôles `unique` rétroactifs lancés par `load_dir` (tests, outils)."""
        while self._checks:
            await asyncio.gather(*list(self._checks), return_exceptions=True)

    def load_workspaces(self, owner: str, directory: str | Path) -> list[str]:
        """À appeler APRÈS `load_dir` (les raccourcis visent des DocTypes chargés) : `…load_workspaces(self.ctx.name, dossier / "workspaces")`."""
        names = self._registry.load_workspaces(Path(directory), owner=owner)
        if self._log is not None:
            self._log.info("workspaces registered by plugin", plugin=owner, workspaces=names)
        return names

    def load_reports(self, owner: str, directory: str | Path) -> list[str]:
        """Les rapports de données fournis par un plugin (`reports/*.yaml`) ; à charger après ses DocTypes."""
        names = self._registry.load_reports(Path(directory), owner=owner)
        if self._log is not None:
            self._log.info("reports registered by plugin", plugin=owner, reports=names)
        return names

    def load_translations(self, owner: str, directory: str | Path) -> list[str]:
        """Les catalogues de traduction de ce plugin (`<dossier>/fr.yaml`, `en.yaml`… : translations.py), retirés avec lui. Tout ou rien ;
        un dossier absent n'est pas une faute (un plugin peut n'avoir rien à traduire). Rend les langues chargées."""
        languages = self._translations.load_dir(owner, Path(directory))
        if self._log is not None:
            self._log.info("translations registered by plugin", plugin=owner, languages=languages)
        return languages

    def translate(self, value: Any, *, lang: str, context: str | None = None) -> Any:
        """La traduction de `value` dans `lang` par le catalogue CHARGÉ (celui du Desk, pas une copie) : un plugin qui écrit un
        libellé côté serveur — un état imprimé, un message, un PDF — n'a plus à relire les `translations/*.yaml` lui-même.

        `context` est la clé de contexte du catalogue (le nom du DocType pour un mot à deux sens, `Vehicle Service|Service`), la
        même que celle qu'emploie `/meta`. Un texte sans traduction est rendu TEL QUEL : un libellé manquant n'est jamais vide.
        Autre chose qu'un texte non vide (un nombre, `None`) est rendu inchangé.
        """
        return self._translations.text(lang, value, context)

    def doctype_label(self, doctype: str, *, lang: str) -> str:
        """Le libellé d'un DocType dans `lang` (« Facture de vente » pour `Sales Invoice`) : son `label` traduit, sinon son nom.
        C'est ce qu'un état imprime pour dire la NATURE d'une pièce.

        Un type INCONNU rend son nom au lieu de lever : un état parcourt le grand livre, où une écriture peut citer un type dont le
        module n'est plus chargé — une ligne d'état ne doit pas faire échouer l'impression entière."""
        try:
            label = self._registry.get(doctype).definition.label if doctype else None
        except NotFound:
            label = None
        return str(self._translations.text(lang, label or doctype, doctype))

    def languages(self) -> list[str]:
        """Les langues dont un catalogue est chargé (l'organisation choisit la sienne parmi elles)."""
        return self._translations.languages()

    def load_print_templates(self, owner: str, directory: str | Path) -> list[str]:
        """Les gabarits d'impression que ce plugin livre (process/impression.md §2) : à appeler APRÈS `load_dir`,
        `…load_print_templates(self.ctx.name, dossier / "print")`. Un gabarit vise un DocType chargé."""
        names = self._registry.load_print_templates(Path(directory), owner=owner)
        if self._log is not None:
            self._log.info("print templates registered by plugin", plugin=owner, templates=names)
        return names

    def load_print_sources(self, owner: str, directory: str | Path) -> list[str]:
        """Les ÉTATS imprimables de ce plugin (process/impression.md §15) : `…load_print_sources(self.ctx.name, dossier / "print-sources")`,
        AVANT `load_print_templates`. Un état est un schéma léger (`print_data.DataSchema`), nommé `<plugin>.<état>` ; il s'imprime par
        le service `doctype_print`."""
        names = self._registry.load_print_sources(Path(directory), owner=owner)
        if self._log is not None:
            self._log.info("print sources registered by plugin", plugin=owner, sources=names)
        return names

    def register_print_source(self, owner: str, schema: Mapping[str, Any]) -> str:
        """Le même état, déclaré en code : `…register_print_source(self.ctx.name, {"schema_version": 1, "name": "accounts.balance", …})`."""
        made = self._registry.register_print_source(schema, owner=owner)
        if self._log is not None:
            self._log.info("print sources registered by plugin", plugin=owner, sources=[made.name])
        return made.name

    def load_extensions(self, owner: str, directory: str | Path) -> list[str]:
        """Des champs et des hooks ajoutés aux DocTypes d'AUTRES plugins (D26) : `…load_extensions(self.ctx.name, dossier / "extends")`, APRÈS
        `load_dir`. Les hooks qu'elles citent doivent être enregistrés (`doctype_hooks`) : sinon les sauvegardes du DocType étendu sont refusées."""
        names = self._registry.load_extensions(Path(directory), owner=owner)
        if self._log is not None:
            self._log.info("doctype extensions registered by plugin", plugin=owner, doctypes=names)
        return names

    def load_desk(self, owner: str, directory: str | Path) -> bool:
        """L'extension JavaScript du Desk que ce plugin livre (D28) : un dossier avec `index.js`. Vrai si l'opérateur la laisse servir
        (`doctype.desk.extensions`) ; sinon elle est journalisée et le plugin reste utilisable sans elle."""
        return self._desk.register(owner, directory)

    def has(self, doctype: str) -> bool:
        """Ce DocType est-il chargé ? Pour un plugin qui SERT d'autres plugins (des gabarits d'impression pour leurs types, `xprint`) et
        ne doit charger que ce qui vise un type présent : un module absent n'est pas une faute."""
        return self._registry.has(doctype)

    def declare_xflow(self, owner: str, section: Any) -> dict[str, int]:
        """Les nœuds et les événements que ce plugin ouvre à l'éditeur d'automatisations (la section `xflow:` de son manifeste, voir
        `flownodes.py`) : `declare_xflow(self.ctx.name, self.ctx.config.get("xflow"))` dans `on_load`. Une section fautive fait échouer
        le chargement (`InvalidDefinition`) ; retirée par `unregister_owner`."""
        declared = self._flows.declare(owner, section)
        return {"nodes": len(declared.nodes), "events": len(declared.events)}

    def unregister_owner(self, owner: str) -> list[str]:
        self._desk.unregister(owner)
        self._translations.unload(owner)
        self._flows.unregister(owner)
        return self._registry.unregister_owner(owner)
