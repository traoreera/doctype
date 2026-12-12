"""Habillages (overrides) : ce qu'un opérateur peut ADAPTER dans le Desk sans toucher au YAML d'un plugin.

Le YAML reste la source de vérité : un habillage s'y ajoute, par tenant, et se range dans `xdt_layout_override` (une ligne par
`(tenant_id, kind, target)`). Trois genres (`kind`) :

- `workspace` : le corps d'un espace de travail (`workspaces.WorkspaceDef` moins `schema_version`/`name`, qui viennent de la cible) ;
- `form` : la disposition d'un formulaire (`layout`) et des retouches de champ (`fields` : `label`, `hidden`, `description`, qui ne changent que
  l'affichage, et `read_only`, `mandatory`, `default`, que le SERVEUR applique à l'écriture pour l'organisation : `form_rules` ; seul qui écrit
  TOUS les documents du type les règle, `changed_rules`) ;
- `workspace_user`, `dashboard_user` : la disposition PERSONNELLE d'un utilisateur (même corps), qui passe avant celle de l'organisation ;
- `dashboard` : le tableau de bord d'un DocType (`blocks`, comme `views.dashboard` de sa définition ; `doctype` y est implicite) ;
- `workflow` : ce que l'organisation RESSERRE sur l'automate du YAML (`transitions` : fermer une transition, lui ajouter une condition,
  imposer `not_owner`) — jamais un état ni une transition de plus (process/programme.md §3.6).

Un habillage se VALIDE à l'écriture avec les mêmes règles que le chargement d'un fichier (cibles connues, champs placés une fois,
etc.). À la LECTURE on reste tolérant : un habillage devenu invalide (un DocType a disparu) est ignoré au profit de la définition
d'origine, jamais une page cassée.
"""

from ._common import *
from .workspace import *
from .form import *
from .workflow import *
from .print import *
from .dashboard import *

__all__ = [
    "KIND_WORKSPACE",
    "KIND_FORM",
    "KIND_WORKFLOW",
    "KIND_DASHBOARD",
    "KIND_PRINT",
    "validate_print_override",
    "KIND_WORKSPACE_USER",
    "KIND_DASHBOARD_USER",
    "user_target",
    "keep_hidden",
    "validate_dashboard_override",
    "apply_dashboard_override",
    "validate_workspace_override",
    "workspace_from_override",
    "validate_form_override",
    "apply_form_override",
    "form_rules",
    "form_base",
    "changed_rules",
    "validate_workflow_override",
    "workflow_rules",
    "apply_workflow_override",
    "effective_workflow",
    "workflow_grant_choices",
    "check_size",
    "MAX_FORM_TWEAKS",
    "MAX_OVERRIDE_BYTES",
]
