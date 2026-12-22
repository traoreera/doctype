"""Constantes et utilitaires partagés des habillages (extrait de `features/overrides.py`)."""

from __future__ import annotations

import hashlib
import json

from xcore_doctype.core.errors import ValidationFailed
from xcore_doctype.store.tables import TENANT_DOCTYPE

KIND_WORKSPACE = "workspace"
KIND_FORM = "form"
KIND_DASHBOARD = "dashboard"
# L'automate d'un type, resserré par l'organisation (jamais personnel : une approbation est partagée). Voir `validate_workflow_override`.
KIND_WORKFLOW = "workflow"
# Une DÉFINITION de DocType propre à une organisation, et un catalogue de traduction propre à une organisation : comme les champs
# ajoutés (§3.5), ils vivent en base par tenant et jamais dans un fichier — le registre est global au processus, un YAML déposé
# par une organisation créerait le type pour toutes.
KIND_TENANT_DOCTYPE = TENANT_DOCTYPE
KIND_TRANSLATION = "translation"
# Gabarit d'impression de l'ORGANISATION (process/impression.md §2) : cible `<DocType>` ou `<DocType>:<nom>`.
# Pas de couche PERSONNELLE : imprimer est institutionnel, pas personnel.
KIND_PRINT = "print"
# Les mêmes, PERSONNELS : la disposition d'UN utilisateur, par-dessus celle de l'organisation (la sienne seulement ; voir `user_target`).
KIND_WORKSPACE_USER = "workspace_user"
KIND_DASHBOARD_USER = "dashboard_user"
# Bornes d'un habillage : il se relit à chaque `/meta` et à chaque écriture d'un client (`form_rules`), il ne grossit pas sans fin. Un formulaire
# retouche au plus MAX_FORM_TWEAKS champs ; tout habillage tient en MAX_OVERRIDE_BYTES de JSON (libellés, descriptions et défauts compris).
MAX_FORM_TWEAKS = 500
MAX_OVERRIDE_BYTES = 256 * 1024
def check_size(config: object, what: str) -> None:
    """Refuse (422 `override_too_large`) un habillage trop volumineux, AVANT de le valider : on ne parcourt pas un million de clés pour les refuser une à une."""
    size = len(json.dumps(config, ensure_ascii=False, separators=(",", ":"), default=str).encode())
    if size > MAX_OVERRIDE_BYTES:
        raise ValidationFailed(f"{what} trop volumineux : {size} octets, au plus {MAX_OVERRIDE_BYTES}", code="override_too_large")


def user_target(name: str, owner: str) -> str:
    """La clé d'un habillage PERSONNEL : `<espace ou type>@<empreinte de l'utilisateur>`. L'empreinte (et non l'identifiant) garde la clé d'une
    longueur fixe, quel que soit l'identifiant que fournit l'authentification ; `@` ne figure ni dans un nom de module ni de DocType."""
    return f"{name}@{hashlib.blake2b(owner.encode(), digest_size=16).hexdigest()}"


